from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.utils import add_days

from asn_module.asn_module.doctype.asn.test_asn import (
	_ensure_batch_item,
	_ensure_item,
	_over_receipt_allowance,
	_resolve_test_company,
	create_purchase_order,
	make_test_asn,
)
from asn_module.templates.pages.asn_new_services import (
	BULK_CSV_HEADERS,
	ParsedBulkRow,
	PortalValidationError,
	bounded_warnings,
	create_bulk_asns_for_supplier,
	create_bulk_asns_job,
	create_job_asn_for_supplier,
	enforce_bulk_limits,
	error_entry,
	fetch_purchase_order_items,
	get_supplier_open_purchase_orders,
	parse_bulk_csv_content,
	parse_non_negative_rate,
	parse_optional_non_negative_rate,
	parse_positive_qty,
	validate_bulk_group_count,
	validate_bulk_rows,
	validate_invoice_group_consistency,
	validate_invoice_group_single_order,
	validate_qty_within_remaining,
	validate_selected_purchase_orders,
)
from asn_module.tests.compat import IntegrationTestCase
from asn_module.tests.financial_year_dates import get_fiscal_year_test_dates
from asn_module.utils.test_setup import (
	apply_item_site_requirements,
	before_tests,
	build_purchase_order_with_mandatory_fields,
	disable_hsn_validation,
	reset_test_item_stock_flags,
)


def _test_dates():
	return get_fiscal_year_test_dates()


def _bulk_csv_content(row_line: str) -> bytes:
	return (
		"supplier_invoice_no,supplier_invoice_date,expected_delivery_date,lr_no,lr_date,"
		"transporter_name,vehicle_number,driver_contact,supplier_invoice_amount,purchase_order,"
		"sr_no,item_code,qty,rate\n"
		f"{row_line}\n"
	).encode()


class TestParsePositiveQty(IntegrationTestCase):
	def test_positive(self):
		self.assertEqual(parse_positive_qty("10", row_number=1, field="qty"), 10.0)

	def test_zero_raises(self):
		with self.assertRaises(PortalValidationError):
			parse_positive_qty("0", row_number=1, field="qty")

	def test_negative_raises(self):
		with self.assertRaises(PortalValidationError):
			parse_positive_qty("-5", row_number=1, field="qty")

	def test_empty_raises(self):
		with self.assertRaises(PortalValidationError):
			parse_positive_qty("", row_number=1, field="qty")


class TestParseNonNegativeRate(IntegrationTestCase):
	def test_zero_ok(self):
		self.assertEqual(parse_non_negative_rate("0", row_number=1, field="rate"), 0.0)

	def test_negative_raises(self):
		with self.assertRaises(PortalValidationError):
			parse_non_negative_rate("-1", row_number=1, field="rate")

	def test_valid_returns_float(self):
		self.assertEqual(parse_non_negative_rate("25.5", row_number=1, field="rate"), 25.5)


class TestParseOptionalNonNegativeRate(IntegrationTestCase):
	def test_none_returns_none(self):
		self.assertIsNone(parse_optional_non_negative_rate(None, row_number=1, field="rate"))

	def test_empty_returns_none(self):
		self.assertIsNone(parse_optional_non_negative_rate("", row_number=1, field="rate"))

	def test_negative_raises(self):
		with self.assertRaises(PortalValidationError):
			parse_optional_non_negative_rate("-1", row_number=1, field="rate")

	def test_valid_returns_float(self):
		self.assertEqual(parse_optional_non_negative_rate("10", row_number=1, field="rate"), 10.0)


class TestServiceUtilities(IntegrationTestCase):
	def test_parse_bulk_csv_content_accepts_portal_template_without_request_context(self):
		csv_content = _bulk_csv_content(
			"INV-1,"
			f"{_test_dates()['supplier_invoice_date']},{_test_dates()['expected_delivery_date']},"
			f"LR-1,{_test_dates()['lr_date']},TR-1,MH12AB1234,,250,PO-0001,1,ITEM-001,10,25"
		)

		rows = parse_bulk_csv_content(csv_content)

		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].supplier_invoice_no, "INV-1")
		self.assertEqual(rows[0].purchase_order, "PO-0001")
		self.assertEqual(rows[0].sr_no, "1")
		self.assertEqual(rows[0].item_code, "ITEM-001")
		self.assertEqual(rows[0].qty, 10)
		self.assertEqual(rows[0].rate, 25)
		self.assertEqual(rows[0].supplier_invoice_amount, 250)

	def test_error_entry_keeps_row_invoice_field_and_message(self):
		result = error_entry(row_number=2, invoice_no="INV-1", field="qty", message="Bad qty")

		self.assertEqual(result["row_number"], 2)
		self.assertEqual(result["invoice_no"], "INV-1")
		self.assertEqual(result["field"], "qty")
		self.assertEqual(result["message"], "Bad qty")

	def test_get_supplier_open_purchase_orders_indexes_rows_by_name(self):
		rows = [SimpleNamespace(name="PO-001"), SimpleNamespace(name="PO-002")]
		with patch(
			"asn_module.templates.pages.asn_new_services.get_open_purchase_orders_for_supplier",
			return_value=rows,
		) as open_orders:
			result = get_supplier_open_purchase_orders("Supp-001", ["PO-001", "PO-002"])

		open_orders.assert_called_once_with("Supp-001", names=["PO-001", "PO-002"])
		self.assertEqual(sorted(result), ["PO-001", "PO-002"])
		self.assertIs(result["PO-001"], rows[0])

	def test_fetch_purchase_order_items_returns_empty_without_purchase_orders(self):
		with patch("asn_module.templates.pages.asn_new_services.frappe.get_all") as get_all:
			result = fetch_purchase_order_items([])

		self.assertEqual(result, ({}, {}))
		get_all.assert_not_called()

	def test_fetch_purchase_order_items_groups_by_purchase_order_and_sr_no(self):
		rows = [
			frappe._dict({"name": "POI-1", "parent": "PO-1", "idx": 1, "item_code": "ITEM-1", "qty": 10}),
			frappe._dict({"name": "POI-2", "parent": "PO-1", "idx": 2, "item_code": "ITEM-2", "qty": 5}),
		]
		with (
			patch("asn_module.templates.pages.asn_new_services.frappe.get_all", return_value=rows),
			patch(
				"asn_module.asn_module.doctype.asn.asn._unreceived_qty_by_order_item",
				return_value={"POI-1": 3},
			),
		):
			rows_by_key, remaining = fetch_purchase_order_items(["PO-1"])

		self.assertEqual(rows_by_key[("PO-1", "1")][0].name, "POI-1")
		self.assertEqual(remaining["POI-1"], 7)
		self.assertEqual(remaining["POI-2"], 5)


class TestEnforceBulkLimits(IntegrationTestCase):
	def test_within_limit_ok(self):
		rows = [SimpleNamespace()] * 10
		enforce_bulk_limits(rows)

	def test_over_limit_raises(self):
		from asn_module.templates.pages.asn_new_services import MAX_BULK_ROWS

		rows = [SimpleNamespace()] * (MAX_BULK_ROWS + 1)
		with self.assertRaises(PortalValidationError):
			enforce_bulk_limits(rows)


class TestValidateBulkGroupCount(IntegrationTestCase):
	def test_within_limit_ok(self):
		groups = {"INV-" + str(i): [] for i in range(10)}
		validate_bulk_group_count(groups)

	def test_exceeds_raises(self):
		from asn_module.templates.pages.asn_new_services import MAX_BULK_INVOICES

		groups = {"INV-" + str(i): [] for i in range(MAX_BULK_INVOICES + 1)}
		with self.assertRaises(PortalValidationError):
			validate_bulk_group_count(groups)


class TestValidateInvoiceGroupConsistency(IntegrationTestCase):
	def _make_bulk_row(self, **overrides):
		defaults = dict(
			row_number=1,
			supplier_invoice_no="INV-1",
			supplier_invoice_date=_test_dates()["supplier_invoice_date"],
			expected_delivery_date=_test_dates()["expected_delivery_date"],
			lr_no="",
			lr_date="",
			transporter_name="",
			vehicle_number="",
			driver_contact="",
			supplier_invoice_amount=100.0,
			purchase_order="PO-001",
			sr_no="1",
			item_code="ITEM-001",
			qty=10.0,
			rate=25.0,
		)
		defaults.update(overrides)
		return ParsedBulkRow(**defaults)

	def test_matching_group_ok(self):
		rows = [
			self._make_bulk_row(row_number=1),
			self._make_bulk_row(row_number=2),
		]
		validate_invoice_group_consistency("INV-1", rows)

	def test_field_mismatch_raises(self):
		rows = [
			self._make_bulk_row(row_number=1, lr_no="LR-001"),
			self._make_bulk_row(row_number=2, lr_no="LR-002"),
		]
		with self.assertRaises(PortalValidationError):
			validate_invoice_group_consistency("INV-1", rows)

	def test_a_blank_value_does_not_disagree_whichever_row_has_it(self):
		filled = {"vehicle_number": "MH12AB1234", "supplier_invoice_amount": 100.0}
		blank = {"vehicle_number": "", "supplier_invoice_amount": 0.0}
		for first, second in ((filled, blank), (blank, filled)):
			validate_invoice_group_consistency(
				"INV-1", [self._make_bulk_row(**first), self._make_bulk_row(row_number=2, **second)]
			)


class TestValidateInvoiceGroupSingleOrder(IntegrationTestCase):
	def _make_bulk_row(self, **overrides):
		defaults = dict(
			row_number=1,
			supplier_invoice_no="INV-1",
			supplier_invoice_date=_test_dates()["supplier_invoice_date"],
			expected_delivery_date=_test_dates()["expected_delivery_date"],
			lr_no="",
			lr_date="",
			transporter_name="",
			vehicle_number="",
			driver_contact="",
			supplier_invoice_amount=100.0,
			purchase_order="PO-001",
			sr_no="1",
			item_code="ITEM-001",
			qty=10.0,
			rate=25.0,
		)
		defaults.update(overrides)
		return ParsedBulkRow(**defaults)

	def test_single_order_group_ok(self):
		rows = [
			self._make_bulk_row(row_number=1, purchase_order="PO-001"),
			self._make_bulk_row(row_number=2, purchase_order="PO-001", sr_no="2"),
		]
		validate_invoice_group_single_order("INV-1", rows)

	def test_multiple_purchase_orders_in_group_raises(self):
		rows = [
			self._make_bulk_row(row_number=1, purchase_order="PO-001"),
			self._make_bulk_row(row_number=2, purchase_order="PO-002"),
		]
		with self.assertRaises(PortalValidationError) as ctx:
			validate_invoice_group_single_order("INV-1", rows)
		messages = " ".join(error.get("message", "") for error in ctx.exception.errors)
		self.assertIn("must name a single order. Expected PO-001, found PO-002", messages)


class TestValidateQtyWithinRemaining(IntegrationTestCase):
	def test_within_limit_ok(self):
		validate_qty_within_remaining(
			purchase_order_item="POI-001",
			qty=5,
			row_number=1,
			invoice_no="INV-1",
			remaining_qty_by_name={"POI-001": 10},
		)

	def test_exactly_at_limit_ok(self):
		validate_qty_within_remaining(
			purchase_order_item="POI-001",
			qty=10,
			row_number=1,
			invoice_no="INV-1",
			remaining_qty_by_name={"POI-001": 10},
		)

	def test_over_limit_raises(self):
		with self.assertRaises(PortalValidationError):
			validate_qty_within_remaining(
				purchase_order_item="POI-001",
				qty=15,
				row_number=1,
				invoice_no="INV-1",
				remaining_qty_by_name={"POI-001": 10},
			)


class TestValidateSelectedPurchaseOrders(IntegrationTestCase):
	def test_empty_list_raises(self):
		with (
			patch(
				"asn_module.templates.pages.asn_new_services.get_supplier_open_purchase_orders",
				return_value={},
			),
			self.assertRaises(PortalValidationError),
		):
			validate_selected_purchase_orders(supplier="Supp-001", selected_purchase_orders=[])

	def test_invalid_po_raises(self):
		with (
			patch(
				"asn_module.templates.pages.asn_new_services.get_supplier_open_purchase_orders",
				return_value={"PO-0001": SimpleNamespace(name="PO-0001")},
			),
			self.assertRaises(PortalValidationError),
		):
			validate_selected_purchase_orders(
				supplier="Supp-001",
				selected_purchase_orders=["PO-0001", "PO-INVALID"],
			)

	def test_the_oldest_of_over_200_open_pos_is_accepted_and_another_suppliers_is_refused(self):
		old_po = create_purchase_order(qty=1)
		frappe.db.set_value(
			"Purchase Order", old_po.name, "transaction_date", add_days(old_po.transaction_date, -30)
		)
		_clone_open_purchase_orders(old_po.name, 201)

		accepted = validate_selected_purchase_orders(
			supplier=old_po.supplier, selected_purchase_orders=[old_po.name]
		)
		self.assertEqual(list(accepted), [old_po.name])
		with self.assertRaises(PortalValidationError):
			validate_selected_purchase_orders(supplier="someone-else", selected_purchase_orders=[old_po.name])


def _clone_open_purchase_orders(source: str, count: int) -> None:
	"""Copy a submitted PO's row ``count`` times: cheap newer open orders for the same supplier."""
	row = frappe.db.get_value("Purchase Order", source, "*", as_dict=True)
	fields = list(row)
	frappe.db.bulk_insert(
		"Purchase Order",
		fields=fields,
		values=[
			tuple(f"{source}-CLONE-{i}" if f == "name" else row[f] for f in fields) for i in range(count)
		],
	)


def _bulk_fixture():
	"""A real submitted PO plus the supplier, so bulk validation has something to resolve."""
	po = build_purchase_order_with_mandatory_fields(
		create_purchase_order,
		tax_description="_Test ASN Bulk Stock Cap Tax",
	)
	return po, po.supplier, po.items[0]


def _bulk_row(po, po_item, *, row_number, invoice_no, qty):
	return ParsedBulkRow(
		row_number=row_number,
		supplier_invoice_no=invoice_no,
		supplier_invoice_date=_test_dates()["supplier_invoice_date"],
		expected_delivery_date=_test_dates()["expected_delivery_date"],
		lr_no="",
		lr_date="",
		transporter_name="",
		vehicle_number="MH12AB1234",
		driver_contact="",
		supplier_invoice_amount=qty * float(po_item.rate or 1),
		purchase_order=po.name,
		sr_no=str(po_item.idx),
		item_code=po_item.item_code,
		qty=qty,
		rate=float(po_item.rate or 1),
	)


class TestBulkCsvColumns(IntegrationTestCase):
	def _errors(self, text: str) -> str:
		with self.assertRaises(PortalValidationError) as raised:
			parse_bulk_csv_content(text.encode())
		return " ".join(error["message"] for error in raised.exception.errors)

	def test_three_columns_in_any_order_are_enough(self):
		rows = parse_bulk_csv_content(b"item_code,supplier_invoice_no,purchase_order\nITEM-1,INV-1,PO-1\n")

		self.assertEqual(
			rows,
			[
				ParsedBulkRow(
					row_number=2,
					supplier_invoice_no="INV-1",
					supplier_invoice_date="",
					expected_delivery_date="",
					lr_no="",
					lr_date="",
					transporter_name="",
					vehicle_number="",
					driver_contact="",
					supplier_invoice_amount=0.0,
					purchase_order="PO-1",
					sr_no="",
					item_code="ITEM-1",
					qty=None,
					rate=None,
				)
			],
		)

	def test_unknown_repeated_and_missing_columns_are_named(self):
		errors = self._errors("supplier_invoice_no,supplier_invoice_no,quantity,\nA,A,1,\n")
		self.assertIn("Unknown CSV columns: quantity, (blank).", errors)
		self.assertIn("Repeated CSV columns: supplier_invoice_no", errors)
		self.assertIn("Missing CSV columns: item_code, purchase_order or subcontracting_order", errors)
		self.assertIn("Missing CSV columns", self._errors(""))

	def test_a_row_names_exactly_one_order(self):
		header = "supplier_invoice_no,item_code,purchase_order,subcontracting_order\n"
		self.assertIn(
			"Row 2: Missing required fields: purchase_order or subcontracting_order.",
			self._errors(header + "INV-1,ITEM-1,,\n"),
		)
		self.assertIn("not both", self._errors(header + "INV-1,ITEM-1,PO-1,SCO-1\n"))


class TestSparseBulkUpload(IntegrationTestCase):
	"""Rows with only an invoice, an order and an item, checked against real orders."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		before_tests()
		disable_hsn_validation()

	def _po(self, **kwargs):
		return build_purchase_order_with_mandatory_fields(
			create_purchase_order, tax_description="_Test ASN Sparse Bulk Tax", **kwargs
		)

	def _row(self, po, row_number: int, invoice_no: str, **values) -> ParsedBulkRow:
		blank = dict.fromkeys(BULK_CSV_HEADERS, "")
		blank.update(
			row_number=row_number,
			supplier_invoice_no=invoice_no,
			supplier_invoice_amount=0.0,
			purchase_order=po.name,
			item_code=po.items[0].item_code,
			qty=None,
			rate=None,
		)
		blank.update(values)
		return ParsedBulkRow(**blank)

	def _validate(self, po, rows):
		"""Each invoice's (sr_no, qty) pairs, and the warnings."""
		sr_no = {line.name: line.idx for line in po.items}
		payloads, warnings = validate_bulk_rows(po.supplier, rows)
		return {
			header["supplier_invoice_no"]: [(sr_no[i["purchase_order_item"]], i["qty"]) for i in items]
			for header, items in payloads
		}, warnings

	def _errors(self, po, rows) -> list[str]:
		with self.assertRaises(PortalValidationError) as raised:
			validate_bulk_rows(po.supplier, rows)
		return [error["message"] for error in raised.exception.errors]

	def test_invoice_order_and_item_create_a_draft_filled_from_the_order(self):
		po = self._po(qty=10, rate=500)
		invoice_no = f"SPARSE-{po.name}"
		csv = (
			f"supplier_invoice_no,purchase_order,item_code\n{invoice_no},{po.name},{po.items[0].item_code}\n"
		)

		names, warnings = create_bulk_asns_for_supplier(po.supplier, parse_bulk_csv_content(csv.encode()))

		self.assertEqual((len(names), warnings), (1, []))
		asn = frappe.get_doc("ASN", names[0])
		self.assertEqual((asn.docstatus, asn.supplier_invoice_no), (0, invoice_no))
		order_total = frappe.db.get_value("Purchase Order", po.name, "grand_total")
		self.assertEqual((asn.calculated_amount, asn.vehicle_number or ""), (1, ""))
		self.assertEqual(asn.supplier_invoice_amount, order_total)
		self.assertIsNone(asn.expected_delivery_date)
		item, line = asn.items[0], po.items[0]
		self.assertEqual(
			(item.purchase_order_item, item.qty, item.uom, item.rate), (line.name, 10, line.uom, 500)
		)

	def test_a_subcontracting_order_row_creates_a_job_asn_draft(self):
		from asn_module.handlers.tests.test_subcontracting import TestSubcontractingHandlers

		sco = TestSubcontractingHandlers()._make_integration_subcontracting_order()
		line = sco.items[0]
		csv = f"supplier_invoice_no,subcontracting_order,item_code\nJOB-{sco.name},{sco.name},{line.item_code}\n"

		names, warnings = create_bulk_asns_for_supplier(sco.supplier, parse_bulk_csv_content(csv.encode()))

		self.assertEqual(warnings, [])
		item = frappe.get_doc("ASN", names[0]).items[0]
		self.assertEqual((item.subcontracting_order, item.subcontracting_order_item), (sco.name, line.name))
		self.assertEqual((item.qty, item.uom, item.rate), (line.qty, line.stock_uom, line.rate))
		self.assertFalse(item.purchase_order)

	def test_a_subcontracted_purchase_order_error_names_its_subcontracting_order(self):
		from asn_module.handlers.tests.test_subcontracting import TestSubcontractingHandlers

		sco = TestSubcontractingHandlers()._make_integration_subcontracting_order()
		frappe.db.set_value("Purchase Order", sco.purchase_order, "is_subcontracted", 1)
		po = frappe.get_doc("Purchase Order", sco.purchase_order)

		errors = self._errors(po, [self._row(po, 2, "SUB-1")])

		self.assertIn(
			f"{po.name} is subcontracted. Enter {sco.name} in the subcontracting_order column instead.",
			errors,
		)

	def test_another_suppliers_subcontracting_order_is_refused(self):
		from asn_module.handlers.tests.test_subcontracting import TestSubcontractingHandlers

		sco = TestSubcontractingHandlers()._make_integration_subcontracting_order()
		csv = (
			f"supplier_invoice_no,subcontracting_order,item_code\nJOB-X,{sco.name},{sco.items[0].item_code}\n"
		)
		with self.assertRaises(PortalValidationError) as raised:
			validate_bulk_rows("someone-else", parse_bulk_csv_content(csv.encode()))
		self.assertIn("not open Subcontracting Orders of this supplier", str(raised.exception))

	def test_a_repeated_item_becomes_one_row_with_quantity_0_and_the_first_rate(self):
		po = self._po(qty=10)
		rows = [
			self._row(po, 2, "REP-1", qty=3.0, rate=11.0),
			self._row(po, 3, "REP-1", qty=4.0, rate=22.0),
		]

		payloads, warnings = validate_bulk_rows(po.supplier, rows)

		items = payloads[0][1]
		self.assertEqual([(item["qty"], item["rate"]) for item in items], [(0, 11)])
		self.assertEqual(len(warnings), 1)
		self.assertIn("rows 2, 3 repeat item", warnings[0])

	def _batch_po(self, **kwargs):
		return self._po(item_code=_ensure_batch_item(), **kwargs)

	def test_rows_with_different_batches_become_separate_lines_of_one_draft(self):
		po = self._batch_po(qty=10)
		item_code = po.items[0].item_code
		csv = (
			"supplier_invoice_no,purchase_order,item_code,sr_no,qty,batch_no\n"
			f"BATCH-{po.name},{po.name},{item_code},1,4, Lot-A \n"
			f"BATCH-{po.name},{po.name},{item_code},1,6,Lot-B\n"
		)

		names, warnings = create_bulk_asns_for_supplier(po.supplier, parse_bulk_csv_content(csv.encode()))

		self.assertEqual((len(names), warnings), (1, []))
		self.assertEqual(
			[(i.purchase_order_item, i.qty, i.batch_no) for i in frappe.get_doc("ASN", names[0]).items],
			[(po.items[0].name, 4, "Lot-A"), (po.items[0].name, 6, "Lot-B")],
		)

	def test_rows_with_the_same_or_no_batch_are_still_folded(self):
		po = self._batch_po(qty=10)
		for batches in (("A", " a "), ("", "")):
			with self.subTest(batches=batches):
				rows = [
					self._row(po, idx + 2, "FOLD-1", qty=2.0, batch_no=batch)
					for idx, batch in enumerate(batches)
				]
				quantities, warnings = self._validate(po, rows)
				self.assertEqual(quantities, {"FOLD-1": [(1, 0)]})
				self.assertEqual(len(warnings), 1)
				self.assertIn("rows 2, 3 repeat item", warnings[0])

	def test_a_batch_row_without_sr_no_joins_the_line_the_invoice_names(self):
		po = self._batch_po(qty=10, item_count=2)
		rows = [
			self._row(po, 2, "JOIN-1", qty=4.0, batch_no="A", sr_no="2"),
			self._row(po, 3, "JOIN-1", qty=6.0, batch_no="B"),
		]

		self.assertEqual(self._validate(po, rows), ({"JOIN-1": [(2, 4), (2, 6)]}, []))

	def test_batches_of_one_order_line_each_need_a_quantity(self):
		po = self._batch_po(qty=10, item_count=2)
		for sr_no in ("", "1"):
			with self.subTest(sr_no=sr_no):
				rows = [
					self._row(po, 2, "SPLIT-1", batch_no="A", sr_no=sr_no, qty=4.0),
					self._row(po, 3, "SPLIT-1", batch_no="B", sr_no=sr_no),
				]
				self.assertTrue(self._errors(po, rows)[0].startswith("Row 3: enter a qty for each batch"))

		# Batches of different order lines split nothing, so a blank still takes the whole line.
		rows = [self._row(po, n + 1, "SPLIT-1", batch_no=str(n), sr_no=str(n)) for n in (1, 2)]
		self.assertEqual(self._validate(po, rows), ({"SPLIT-1": [(1, 10), (2, 10)]}, []))

	def test_a_batch_error_does_not_reveal_an_item_that_is_not_on_the_order(self):
		po = self._po(qty=10)
		item_code = _ensure_item("_Test ASN Item 2")

		errors = self._errors(po, [self._row(po, 2, "ORACLE-1", item_code=item_code, batch_no="A")])

		self.assertEqual(errors[0], f"Row 2: item {item_code} is not on {po.name}.")
		self.assertEqual(len(errors), 2)

	def test_a_batch_on_an_item_not_tracked_by_batch_refuses_the_file(self):
		po = self._po(qty=10)
		item_code = po.items[0].item_code
		reset_test_item_stock_flags(item_code)

		errors = self._errors(po, [self._row(po, 2, "NOBATCH-1", batch_no="LOT-1")])

		self.assertEqual(
			errors[0], f"Row 2: item {item_code} is not tracked by batch. Remove batch_no LOT-1."
		)

	def test_a_batch_on_a_subcontracting_order_row_refuses_the_file(self):
		from asn_module.handlers.tests.test_subcontracting import TestSubcontractingHandlers

		sco = TestSubcontractingHandlers()._make_integration_subcontracting_order()
		item_code = sco.items[0].item_code
		csv = (
			"supplier_invoice_no,subcontracting_order,item_code,batch_no\n"
			f"JOB-B,{sco.name},{item_code},LOT-1\n"
		)

		with self.assertRaises(PortalValidationError) as raised:
			create_bulk_asns_for_supplier(sco.supplier, parse_bulk_csv_content(csv.encode()))

		error = raised.exception.errors[0]
		self.assertEqual((error["row_number"], error["field"]), (2, "batch_no"))
		self.assertIn(f"item {item_code} is on a Subcontracting Order", error["message"])
		self.assertIn("LOT-1", error["message"])
		self.assertFalse(frappe.db.exists("ASN", {"supplier_invoice_no": "JOB-B"}))

		# The ASN itself refuses it too, whichever form it came from.
		asn = create_job_asn_for_supplier(sco.supplier, sco.name, {"supplier_invoice_amount": 75})
		# A Job ASN has no Purchase Order taxes to calculate from.
		self.assertEqual((asn.calculated_amount, asn.supplier_invoice_amount), (0, 75))
		# Its rates are in company currency, even when the Purchase Order is not.
		frappe.db.set_value("Purchase Order", sco.purchase_order, "currency", "USD")
		asn.reload().save(ignore_permissions=True)
		self.assertEqual(asn.currency, frappe.get_cached_value("Company", sco.company, "default_currency"))
		asn.items[0].batch_no = "LOT-1"
		with self.assertRaises(frappe.ValidationError) as raised:
			asn.save(ignore_permissions=True)
		self.assertIn("which takes no batch. Remove batch LOT-1.", str(raised.exception))

	def test_an_amount_in_the_file_is_kept_and_unticks_calculated_amount(self):
		po = self._po(qty=10, rate=500)
		rows = [self._row(po, 2, f"TYPED-{po.name}", supplier_invoice_amount=123.0)]
		names, _warnings = create_bulk_asns_for_supplier(po.supplier, rows)
		asn = frappe.get_doc("ASN", names[0])
		self.assertEqual((asn.calculated_amount, asn.supplier_invoice_amount), (0, 123))

	def test_sr_no_decides_which_repeats_are_separate_lines(self):
		po = self._po(qty=10, item_count=3)
		for sr_nos, expected, warning_count in (
			(("1", "2"), [(1, 10), (2, 10)], 0),
			(("2", "2"), [(2, 0)], 1),
			(("1", ""), [(1, 0)], 1),
			(("", "3"), [(3, 0)], 1),
		):
			with self.subTest(sr_nos=sr_nos):
				rows = [self._row(po, idx + 2, "SR-1", sr_no=sr_no) for idx, sr_no in enumerate(sr_nos)]
				quantities, warnings = self._validate(po, rows)
				self.assertEqual((quantities["SR-1"], len(warnings)), (expected, warning_count))

	def test_without_sr_no_the_first_line_with_quantity_left_is_used(self):
		po = self._po(qty=10, item_count=2)
		asn = make_test_asn(purchase_order=po, qty=10)
		asn.items = asn.items[:1]
		asn.insert(ignore_permissions=True)

		self.assertEqual(self._validate(po, [self._row(po, 2, "FIRST-1")]), ({"FIRST-1": [(2, 10)]}, []))
		# A named line with nothing left is kept with 0, because the item can still ship on the other one.
		quantities, warnings = self._validate(po, [self._row(po, 2, "FIRST-1", sr_no="1")])
		self.assertEqual(quantities, {"FIRST-1": [(1, 0)]})
		self.assertIn("only 0.0 of item", warnings[0])

	def test_stated_quantities_are_taken_before_a_blank_one_wherever_it_is(self):
		po = self._po(qty=10)
		rows = [self._row(po, 2, "BLANK-1"), self._row(po, 3, "STATED-1", qty=6.0)]

		self.assertEqual(self._validate(po, rows), ({"BLANK-1": [(1, 4)], "STATED-1": [(1, 6)]}, []))

	def test_too_large_a_quantity_becomes_0_with_a_warning_and_takes_nothing(self):
		po = self._po(qty=10)
		rows = [
			self._row(po, 2, "OVER-1", qty=6.0),
			self._row(po, 3, "OVER-2", qty=9.0),
			self._row(po, 4, "OVER-3", qty=4.0),
		]

		quantities, warnings = self._validate(po, rows)

		self.assertEqual(quantities, {"OVER-1": [(1, 6)], "OVER-2": [(1, 0)], "OVER-3": [(1, 4)]})
		self.assertEqual(len(warnings), 1)
		self.assertIn("Row 3: only 4.0 of item", warnings[0])

	def test_an_item_with_nothing_left_or_not_on_the_order_refuses_the_file(self):
		po = self._po(qty=10)
		rows = [
			self._row(po, 2, "NONE-1", qty=10.0),
			self._row(po, 3, "NONE-2", qty=1.0),
			self._row(po, 4, "NONE-3", item_code="NOT-THERE"),
			self._row(po, 5, "NONE-4", sr_no="9"),
		]

		errors = self._errors(po, rows)

		self.assertEqual(
			errors,
			[
				f"Row 3: nothing is left to ship for item {po.items[0].item_code} on {po.name}.",
				f"Row 4: item NOT-THERE is not on {po.name}.",
				f"Row 5: {po.name} has no line with sr_no 9.",
				"No ASNs created due to validation failures.",
			],
		)

	def test_two_invoices_may_not_both_leave_the_same_quantity_blank(self):
		po = self._po(qty=10)

		errors = self._errors(po, [self._row(po, 2, "TWO-1"), self._row(po, 3, "TWO-2")])

		self.assertEqual(len(errors), 3)
		self.assertTrue(errors[0].startswith("Row 2: enter a qty. Another invoice also leaves it blank"))
		self.assertTrue(errors[1].startswith("Row 3: enter a qty."))

	def test_a_blank_quantity_never_uses_the_over_receipt_allowance(self):
		po = self._po(qty=10)
		with _over_receipt_allowance(item_code=po.items[0].item_code, item_allowance=20, stock_allowance=0):
			self.assertEqual(self._validate(po, [self._row(po, 2, "AL-1")]), ({"AL-1": [(1, 10)]}, []))
			self.assertEqual(
				self._validate(po, [self._row(po, 2, "AL-1", qty=12.0)]), ({"AL-1": [(1, 12)]}, [])
			)
			# The order is used up and only the allowance is left, so a blank has nothing to take.
			errors = self._errors(po, [self._row(po, 2, "AL-1", qty=10.0), self._row(po, 3, "AL-2")])
			self.assertIn("Row 3: nothing is left to ship", errors[0])

	def test_a_unit_price_line_needs_a_quantity(self):
		po = self._po(qty=10)
		frappe.db.set_value("Purchase Order", po.name, "has_unit_price_items", 1)
		frappe.db.set_value("Purchase Order Item", po.items[0].name, "qty", 0)

		errors = self._errors(po, [self._row(po, 2, "UNIT-1")])

		self.assertIn("Row 2: enter a qty.", errors[0])
		self.assertEqual(
			self._validate(po, [self._row(po, 2, "UNIT-1", qty=7.0)]), ({"UNIT-1": [(1, 7)]}, [])
		)

	def test_the_header_takes_the_first_filled_value_of_the_invoices_rows(self):
		po = self._po(qty=10, item_count=2)
		rows = [
			self._row(po, 2, "HEAD-1", sr_no="1"),
			self._row(po, 3, "HEAD-1", sr_no="2", vehicle_number="MH12", supplier_invoice_amount=50.0),
		]

		payloads, _warnings = validate_bulk_rows(po.supplier, rows)

		header = payloads[0][0]
		self.assertEqual((header["vehicle_number"], header["supplier_invoice_amount"]), ("MH12", 50))

	def test_a_long_warning_list_is_bounded(self):
		with patch("asn_module.templates.pages.asn_new_services.MAX_BULK_ERRORS", 2):
			self.assertEqual(bounded_warnings(["a", "b"]), ["a", "b"])
			self.assertEqual(bounded_warnings(list("abcde")), ["a", "b", "3 more warnings are not shown."])


def _bulk_cap_warehouse(name: str, *, company: str) -> str:
	"""A Warehouse under ``company``, the one create_purchase_order() resolves to: a Purchase Order
	refuses a warehouse of another company.
	"""
	abbr = frappe.get_cached_value("Company", company, "abbr")
	full_name = f"{name} - {abbr}"
	if not frappe.db.exists("Warehouse", full_name):
		frappe.get_doc(
			{"doctype": "Warehouse", "warehouse_name": name, "company": company, "is_group": 0}
		).insert(ignore_permissions=True)
	return full_name


class TestBulkUploadStockCapRealPipeline(IntegrationTestCase):
	"""A bulk upload against the real cap: drafts are created and the breach is reported."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		before_tests()
		disable_hsn_validation()

	def setUp(self):
		self.branch = "_Test Bulk Real Cap Branch"
		if not frappe.db.exists("Branch", self.branch):
			frappe.get_doc({"doctype": "Branch", "branch": self.branch}).insert(ignore_permissions=True)

		self.item_code = "_Test Bulk Real Cap Item"
		if not frappe.db.exists("Item", self.item_code):
			item = frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": self.item_code,
					"item_name": self.item_code,
					"item_group": frappe.db.get_value("Item Group", {}, "name"),
					"stock_uom": frappe.db.get_value("UOM", {}, "name"),
				}
			)
			apply_item_site_requirements(item)
			item.insert(ignore_permissions=True)
		frappe.db.delete("ASN Item Branch Cap", {"item": self.item_code})
		frappe.get_doc(
			{
				"doctype": "ASN Item Branch Cap",
				"branch": self.branch,
				"item": self.item_code,
				"max_qty": 100,
			}
		).insert(ignore_permissions=True)

		# FrappeTestCase only rolls back once at class teardown, not per test.
		frappe.db.delete("ASN Stock Cap Warehouse")
		frappe.db.delete("ASN Stock Cap Settings")

		company = _resolve_test_company()
		self.cap_warehouse = _bulk_cap_warehouse("_Test Bulk Real Cap WH", company=company)

		frappe.get_doc(
			{
				"doctype": "ASN Stock Cap Settings",
				"branch": self.branch,
				"enabled": 1,
				"warehouses": [{"warehouse": self.cap_warehouse}],
			}
		).insert(ignore_permissions=True)

	def _po(self, *, warehouse, qty):
		po = build_purchase_order_with_mandatory_fields(
			create_purchase_order,
			tax_description="_Test Bulk Real Cap Tax",
			item_code=self.item_code,
			warehouse=warehouse,
			qty=qty,
		)
		frappe.db.set_value("Purchase Order", po.name, "branch", self.branch)
		return po

	def test_a_stock_cap_breach_still_creates_the_draft_and_is_reported_once(self):
		po = self._po(warehouse=self.cap_warehouse, qty=1000)
		row = _bulk_row(po, po.items[0], row_number=9, invoice_no=f"REAL-CAP-{po.name}", qty=150)

		logged_before = frappe.get_message_log()
		names, warnings = create_bulk_asns_for_supplier(po.supplier, [row])

		self.assertEqual(frappe.db.get_value("ASN Item", {"parent": names[0]}, "qty"), 150)
		self.assertEqual(len(warnings), 1)
		self.assertIn(f"Invoice REAL-CAP-{po.name}: Item {self.item_code}", warnings[0])
		# The warning is in the result, so it must not also pop up once per draft.
		self.assertEqual(frappe.get_message_log(), logged_before)
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("ASN", names[0]).submit()

	def test_validation_query_count_does_not_grow_with_row_count(self):
		"""Every row after the first is over Remaining Qty and is its own invoice group.
		Neither may add queries per row (issue #137).
		"""
		po = self._po(warehouse=self.cap_warehouse, qty=10)

		def validation_queries(count: int) -> int:
			rows = [
				_bulk_row(po, po.items[0], row_number=idx + 2, invoice_no=f"QC-{count}-{idx}", qty=6)
				for idx in range(count)
			]
			with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
				_payloads, warnings = validate_bulk_rows(po.supplier, rows)
			self.assertEqual(len(warnings), count - 1)
			return sql.call_count

		validation_queries(2)  # warm metadata and permission caches
		self.assertEqual(validation_queries(40), validation_queries(2))


class TestBulkRowFieldChecks(IntegrationTestCase):
	def _line(self, *, invoice_no="INV-1", invoice_date=None) -> bytes:
		dates = _test_dates()
		invoice_date = dates["supplier_invoice_date"] if invoice_date is None else invoice_date
		return _bulk_csv_content(
			f"{invoice_no},{invoice_date},{dates['expected_delivery_date']},,,,MH12AB1234,,250,PO-0001,1,ITEM-001,10,25"
		)

	def _first_error(self, content: bytes) -> dict:
		with self.assertRaises(PortalValidationError) as ctx:
			parse_bulk_csv_content(content)
		return ctx.exception.errors[0]

	def test_unreadable_invoice_date_is_a_row_error(self):
		for bad in ("soon", "2026-13-45"):
			error = self._first_error(self._line(invoice_date=bad))
			self.assertEqual((error["row_number"], error["field"]), (2, "supplier_invoice_date"))
			self.assertEqual(error["invoice_no"], "INV-1")
			self.assertEqual(frappe.local.message_log, [])

	def test_an_unreadable_delivery_or_lr_date_is_a_row_error(self):
		for field in ("expected_delivery_date", "lr_date"):
			content = f"supplier_invoice_no,purchase_order,item_code,{field}\nINV-1,PO-1,ITEM-1,soon\n"
			error = self._first_error(content.encode())
			self.assertEqual((error["row_number"], error["field"]), (2, field))

	def test_invoice_date_is_normalised_to_iso(self):
		rows = parse_bulk_csv_content(self._line(invoice_date="31/12/2026"))
		self.assertEqual(rows[0].supplier_invoice_date, "2026-12-31")

	def test_invoice_no_over_140_characters_is_a_row_error_without_html(self):
		error = self._first_error(self._line(invoice_no="X" * 141))
		self.assertEqual((error["row_number"], error["field"]), (2, "supplier_invoice_no"))
		self.assertEqual(error["invoice_no"], "X" * 141)
		self.assertNotIn("<", error["message"])
		self.assertEqual(len(parse_bulk_csv_content(self._line(invoice_no="X" * 140))), 1)

	def test_text_over_140_characters_is_a_row_error(self):
		for field in ("batch_no", "lr_no", "transporter_name", "vehicle_number", "driver_contact"):
			with self.subTest(field=field):
				content = (
					f"supplier_invoice_no,purchase_order,item_code,{field}\nINV-1,PO-1,ITEM-1,{'X' * 141}\n"
				)
				error = self._first_error(content.encode())
				self.assertEqual((error["row_number"], error["field"]), (2, field))
				self.assertIn(f"{field} is longer than 140 characters", error["message"])


class TestBulkUploadBounds(IntegrationTestCase):
	@staticmethod
	def _invalid_rows(count: int) -> bytes:
		# qty 0 fails each row on its own, without touching the database.
		line = (
			f"INV-1,{_test_dates()['supplier_invoice_date']},{_test_dates()['expected_delivery_date']},"
			",,,,,250,PO-0001,1,ITEM-001,0,25"
		)
		return _bulk_csv_content("\n".join([line] * count))

	def test_parse_stops_at_the_row_limit_with_one_error(self):
		with (
			patch("asn_module.templates.pages.asn_new_services.MAX_BULK_ROWS", 3),
			self.assertRaises(PortalValidationError) as raised,
		):
			parse_bulk_csv_content(self._invalid_rows(10))

		self.assertEqual(len(raised.exception.errors), 1)
		self.assertIn("up to 3 rows", raised.exception.errors[0]["message"])

	def test_parse_reports_a_bounded_error_list(self):
		with (
			patch("asn_module.templates.pages.asn_new_services.MAX_BULK_ERRORS", 2),
			self.assertRaises(PortalValidationError) as raised,
		):
			parse_bulk_csv_content(self._invalid_rows(5))

		errors = raised.exception.errors
		self.assertEqual(len(errors), 3)
		self.assertIn("3 more errors", errors[-1]["message"])


class TestBulkUploadJob(IntegrationTestCase):
	PAYLOADS = (({"supplier_invoice_no": "JOB-INV-1"}, []), ({"supplier_invoice_no": "JOB-INV-2"}, []))

	def _run(self, insert_side_effect):
		with (
			patch(
				"asn_module.templates.pages.asn_new_services.save_draft_asn",
				side_effect=insert_side_effect,
			),
			patch("asn_module.templates.pages.asn_new_services.frappe.sendmail") as sendmail,
			# The job commits each ASN; a real commit would break the test's rollback.
			patch.object(frappe.db, "commit") as commit,
		):
			create_bulk_asns_job("Supp-001", self.PAYLOADS, "Administrator", ["<b>row 2</b>"])
		sendmail.assert_called_once()
		self.commits = commit.call_count
		return sendmail.call_args.kwargs

	def test_emails_the_created_asns(self):
		mail = self._run([SimpleNamespace(name="ASN-J1"), SimpleNamespace(name="ASN-J2")])

		self.assertEqual(self.commits, 2)
		self.assertEqual(mail["recipients"], [frappe.db.get_value("User", "Administrator", "email")])
		self.assertIn("Created 2 draft ASN(s): ASN-J1, ASN-J2", mail["message"])
		self.assertIn("&lt;b&gt;row 2&lt;/b&gt;", mail["message"])
		self.assertEqual(mail["subject"], "Bulk ASN upload finished")

	def test_a_refused_draft_keeps_earlier_asns_and_emails_the_escaped_reason(self):
		refusal = PortalValidationError([error_entry(field="items_csv", message="<b>Stock Cap</b>")])
		with patch.object(frappe.db, "rollback") as rollback:
			mail = self._run([SimpleNamespace(name="ASN-J1"), refusal])

		rollback.assert_not_called()
		self.assertEqual(self.commits, 1)
		self.assertIn("ASN-J1", mail["message"])
		self.assertIn("&lt;b&gt;Stock Cap&lt;/b&gt;", mail["message"])
		self.assertEqual(mail["subject"], "Bulk ASN upload stopped")

	def test_a_controller_refusal_is_undone_and_emailed_with_its_reason(self):
		refusal = frappe.ValidationError("Rows 1: Shipped qty 5 exceeds remaining PO qty 0")
		with (
			patch.object(frappe.db, "rollback") as rollback,
			patch("asn_module.templates.pages.asn_new_services.frappe.log_error") as log_error,
		):
			mail = self._run([SimpleNamespace(name="ASN-J1"), refusal])

		rollback.assert_called_once_with()
		log_error.assert_not_called()
		self.assertEqual(self.commits, 1)
		self.assertIn("Invoice JOB-INV-2: Rows 1: Shipped qty 5 exceeds", mail["message"])

	def test_an_unexpected_error_rolls_back_logs_and_emails(self):
		with (
			patch.object(frappe.db, "rollback") as rollback,
			patch("asn_module.templates.pages.asn_new_services.frappe.log_error") as log_error,
		):
			mail = self._run([SimpleNamespace(name="ASN-J1"), RuntimeError("boom")])

		# Only the failing ASN is undone; the one committed before it is kept and named.
		rollback.assert_called_once_with()
		log_error.assert_called_once()
		self.assertEqual(self.commits, 1)
		self.assertIn("Created 1 draft ASN(s): ASN-J1", mail["message"])
		self.assertIn("Invoice JOB-INV-2: ASN creation failed unexpectedly", mail["message"])
		self.assertEqual(mail["subject"], "Bulk ASN upload stopped")

	def _run_racing_job(self, asn_reads):
		real_get_value = frappe.db.get_value
		self.locked_reads = []

		def get_value(doctype, *args, **kwargs):
			if kwargs.get("for_update"):
				self.locked_reads.append(doctype)
			if doctype == "ASN":
				result = asn_reads.pop(0)
				if isinstance(result, Exception):
					raise result
				return result
			return real_get_value(doctype, *args, **kwargs)

		with (
			patch("asn_module.templates.pages.asn_new_services.frappe.sendmail") as sendmail,
			patch("asn_module.templates.pages.asn_new_services.save_draft_asn") as insert,
			patch.object(frappe.db, "get_value", side_effect=get_value),
			patch.object(frappe.db, "commit"),
		):
			create_bulk_asns_job("Supp-001", self.PAYLOADS[:1], "Administrator")
		insert.assert_not_called()
		return sendmail.call_args.kwargs

	def test_a_racing_job_does_not_create_an_invoice_another_job_already_created(self):
		mail = self._run_racing_job(["ASN-OTHER-JOB"])

		# Supplier is locked first and the ASN read is a locking read, so it sees the other job's commit.
		self.assertEqual(self.locked_reads, ["Supplier", "ASN"])
		self.assertEqual(mail["subject"], "Bulk ASN upload stopped")
		self.assertIn("Invoice JOB-INV-1: a notice with this supplier invoice number", mail["message"])

	def test_a_racing_job_that_deadlocks_retries_and_reports_the_other_jobs_asn(self):
		with patch.object(frappe.db, "rollback") as rollback:
			mail = self._run_racing_job([frappe.QueryDeadlockError("1020"), "ASN-OTHER-JOB"])

		rollback.assert_called_once_with()
		self.assertEqual(self.locked_reads, ["Supplier", "ASN", "Supplier", "ASN"])
		self.assertEqual(mail["subject"], "Bulk ASN upload stopped")
		self.assertIn("Invoice JOB-INV-1: a notice with this supplier invoice number", mail["message"])


class TestCreateJobAsnForSupplier(IntegrationTestCase):
	def test_another_suppliers_order_gets_the_same_message_whether_open_or_closed(self):
		from asn_module.handlers.tests.test_subcontracting import TestSubcontractingHandlers

		sco = TestSubcontractingHandlers()._make_integration_subcontracting_order()
		messages = []
		for status in ("To Deliver", "Closed"):
			frappe.db.set_value("Subcontracting Order", sco.name, "status", status)
			with self.assertRaises(frappe.ValidationError) as ctx:
				create_job_asn_for_supplier("someone-else", sco.name, {})
			messages.append(str(ctx.exception))

		self.assertEqual(messages[0], messages[1])
		self.assertNotIn(sco.name, messages[0])


class TestNonNumericBulkValues(IntegrationTestCase):
	def test_text_is_not_a_number(self):
		for fn, kwargs in (
			(parse_non_negative_rate, {"field": "rate"}),
			(parse_optional_non_negative_rate, {"field": "rate"}),
			(parse_positive_qty, {"field": "qty"}),
		):
			with self.assertRaises(PortalValidationError) as ctx:
				fn("x", row_number=2, **kwargs)
			self.assertIn("is not a number", ctx.exception.errors[0]["message"])

	def test_real_zero_and_thousands_still_parse(self):
		self.assertEqual(parse_non_negative_rate("0.00", row_number=1, field="rate"), 0.0)
		self.assertEqual(parse_non_negative_rate("1,000.5", row_number=1, field="rate"), 1000.5)
