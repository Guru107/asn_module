from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.utils import add_days

from asn_module.asn_module.doctype.asn.test_asn import _resolve_test_company, create_purchase_order
from asn_module.templates.pages.asn_new_services import (
	ParsedBulkRow,
	PortalValidationError,
	create_bulk_asns_for_supplier,
	create_bulk_asns_job,
	create_job_asn_for_supplier,
	enforce_bulk_limits,
	error_entry,
	fetch_purchase_order_items,
	get_supplier_open_purchase_orders,
	normalize_group_field,
	normalize_group_value,
	parse_bulk_csv_content,
	parse_non_negative_rate,
	parse_optional_non_negative_rate,
	parse_positive_qty,
	parse_required_supplier_invoice_amount,
	validate_bulk_group_count,
	validate_bulk_rows,
	validate_invoice_group_consistency,
	validate_invoice_group_single_purchase_order,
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
	make_test_breach,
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


class TestParseRequiredSupplierInvoiceAmount(IntegrationTestCase):
	def test_valid(self):
		self.assertEqual(parse_required_supplier_invoice_amount("250", row_number=1), 250.0)

	def test_zero_raises_because_submit_would_refuse_it(self):
		with self.assertRaises(PortalValidationError) as ctx:
			parse_required_supplier_invoice_amount("0", row_number=1, invoice_no="INV-1")
		error = ctx.exception.errors[0]
		self.assertEqual((error["row_number"], error["invoice_no"]), (1, "INV-1"))
		self.assertIn("must be greater than 0", error["message"])

	def test_negative_raises(self):
		with self.assertRaises(PortalValidationError):
			parse_required_supplier_invoice_amount("-10", row_number=1)

	def test_empty_raises(self):
		with self.assertRaises(PortalValidationError):
			parse_required_supplier_invoice_amount("", row_number=1)


class TestNormalizeGroupValue(IntegrationTestCase):
	def test_whitespace(self):
		self.assertEqual(normalize_group_value("  hello  "), "hello")

	def test_none(self):
		self.assertEqual(normalize_group_value(None), "")

	def test_normal(self):
		self.assertEqual(normalize_group_value("hello"), "hello")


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


class TestNormalizeGroupField(IntegrationTestCase):
	def test_supplier_invoice_amount_numeric(self):
		result = normalize_group_field("supplier_invoice_amount", "100.00")
		self.assertEqual(result, "100.0")

	def test_supplier_invoice_amount_empty(self):
		result = normalize_group_field("supplier_invoice_amount", "")
		self.assertEqual(result, "")

	def test_other_field(self):
		result = normalize_group_field("lr_no", "  LR123  ")
		self.assertEqual(result, "LR123")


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


class TestValidateInvoiceGroupSinglePurchaseOrder(IntegrationTestCase):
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

	def test_single_purchase_order_group_ok(self):
		rows = [
			self._make_bulk_row(row_number=1, purchase_order="PO-001"),
			self._make_bulk_row(row_number=2, purchase_order="PO-001", sr_no="2"),
		]
		validate_invoice_group_single_purchase_order("INV-1", rows)

	def test_multiple_purchase_orders_in_group_raises(self):
		rows = [
			self._make_bulk_row(row_number=1, purchase_order="PO-001"),
			self._make_bulk_row(row_number=2, purchase_order="PO-002"),
		]
		with self.assertRaises(PortalValidationError) as ctx:
			validate_invoice_group_single_purchase_order("INV-1", rows)
		messages = " ".join(error.get("message", "") for error in ctx.exception.errors)
		self.assertIn("single Purchase Order", messages)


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


class TestBulkUploadStockCap(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		before_tests()
		disable_hsn_validation()

	def _breach(self):
		return make_test_breach()

	def setUp(self):
		self.po, self.supplier, self.po_item = _bulk_fixture()

	def _one_group(self):
		return [_bulk_row(self.po, self.po_item, row_number=1, invoice_no="CAP-INV-1", qty=1)]

	def _two_groups_same_item(self):
		return [
			_bulk_row(self.po, self.po_item, row_number=1, invoice_no="CAP-INV-1", qty=1),
			_bulk_row(self.po, self.po_item, row_number=2, invoice_no="CAP-INV-2", qty=1),
		]

	def test_a_refused_row_does_not_consume_remaining_qty_for_a_later_row(self):
		"""Ordered 10. Row 6 is taken, row 9 is refused, and row 4 still fits in what is left."""
		rows = [
			_bulk_row(self.po, self.po_item, row_number=1, invoice_no="REM-INV-1", qty=6),
			_bulk_row(self.po, self.po_item, row_number=2, invoice_no="REM-INV-2", qty=9),
			_bulk_row(self.po, self.po_item, row_number=3, invoice_no="REM-INV-3", qty=4),
		]
		with (
			patch(
				"asn_module.templates.pages.asn_new_services.asn_rows_cap_check",
				return_value=lambda *_args, **_kwargs: ([], {}),
			),
			self.assertRaises(PortalValidationError) as raised,
		):
			create_bulk_asns_for_supplier(supplier=self.supplier, rows=rows, insert_asn=lambda **kwargs: None)

		messages = [error.get("message", "") for error in raised.exception.errors]
		self.assertIn("Row 2: qty 9 exceeds remaining PO qty 4.0.", messages)
		self.assertFalse(any(message.startswith("Row 3:") for message in messages))

	def test_a_later_file_row_sees_what_an_earlier_row_took_across_invoices(self):
		"""Ordered 10 on the second line. File order takes 6 before the earlier invoice's 5."""
		po = build_purchase_order_with_mandatory_fields(
			create_purchase_order,
			tax_description="_Test ASN Bulk File Order Tax",
			qty=10,
			item_count=2,
			unique_items=True,
		)
		first_line, second_line = po.items[0], po.items[1]
		rows = [
			_bulk_row(po, first_line, row_number=1, invoice_no="FILE-INV-A", qty=1),
			_bulk_row(po, second_line, row_number=2, invoice_no="FILE-INV-B", qty=6),
			_bulk_row(po, second_line, row_number=3, invoice_no="FILE-INV-A", qty=5),
		]
		rows[0] = replace(rows[0], supplier_invoice_amount=1000)
		rows[2] = replace(rows[2], supplier_invoice_amount=1000)
		with (
			patch(
				"asn_module.templates.pages.asn_new_services.asn_rows_cap_check",
				return_value=lambda *_args, **_kwargs: ([], {}),
			),
			self.assertRaises(PortalValidationError) as raised,
		):
			create_bulk_asns_for_supplier(supplier=po.supplier, rows=rows, insert_asn=lambda **kwargs: None)

		messages = [error.get("message", "") for error in raised.exception.errors]
		self.assertIn("Row 3: qty 5 exceeds remaining PO qty 4.0.", messages)
		self.assertFalse(any(message.startswith("Row 2:") for message in messages))

	def test_a_stock_cap_refusal_does_not_consume_remaining_qty_for_a_later_row(self):
		"""Ordered 10. Row 1 is refused by the Stock Cap, so row 2 is judged against 10."""
		rows = [
			_bulk_row(self.po, self.po_item, row_number=1, invoice_no="CAP-REM-1", qty=6),
			_bulk_row(self.po, self.po_item, row_number=2, invoice_no="CAP-REM-2", qty=11),
		]

		def fake_breaches(payload_rows, exclude_asn_name=None, consumed=None):
			if payload_rows and payload_rows[0]["idx"] == 1:
				return [self._breach()], {}
			return [], {}

		with (
			patch(
				"asn_module.templates.pages.asn_new_services.asn_rows_cap_check",
				return_value=fake_breaches,
			),
			self.assertRaises(PortalValidationError) as raised,
		):
			create_bulk_asns_for_supplier(supplier=self.supplier, rows=rows, insert_asn=lambda **kwargs: None)

		messages = [error.get("message", "") for error in raised.exception.errors]
		self.assertIn("Row 2: qty 11 exceeds remaining PO qty 10.0.", messages)
		self.assertFalse(any("remaining PO qty 4" in message for message in messages))

	def test_a_stock_cap_refusal_keeps_a_real_remaining_qty_error_on_the_same_invoice(self):
		"""Ordered 10 on each line. The cap refuses the invoice, and the other line still exceeds 10."""
		po = build_purchase_order_with_mandatory_fields(
			create_purchase_order,
			tax_description="_Test ASN Bulk Cap Remaining Tax",
			qty=10,
			item_count=2,
			unique_items=True,
		)
		capped_line, other_line = po.items[0], po.items[1]
		rows = [
			_bulk_row(po, capped_line, row_number=1, invoice_no="CAP-SAME-A", qty=6),
			_bulk_row(po, other_line, row_number=2, invoice_no="CAP-SAME-A", qty=11),
			_bulk_row(po, capped_line, row_number=3, invoice_no="CAP-SAME-B", qty=6),
		]
		rows[0] = replace(rows[0], supplier_invoice_amount=1000)
		rows[1] = replace(rows[1], supplier_invoice_amount=1000)

		def fake_breaches(payload_rows, exclude_asn_name=None, consumed=None):
			if payload_rows and payload_rows[0]["idx"] == 1:
				return [self._breach()], {}
			return [], {}

		with (
			patch(
				"asn_module.templates.pages.asn_new_services.asn_rows_cap_check",
				return_value=fake_breaches,
			),
			self.assertRaises(PortalValidationError) as raised,
		):
			create_bulk_asns_for_supplier(supplier=po.supplier, rows=rows, insert_asn=lambda **kwargs: None)

		messages = [error.get("message", "") for error in raised.exception.errors]
		self.assertIn("Row 2: qty 11 exceeds remaining PO qty 10.0.", messages)
		self.assertFalse(any(message.startswith("Row 3:") for message in messages))

	def test_breach_prevents_any_asn_from_being_created(self):
		inserted = []

		def fake_insert(**kwargs):
			inserted.append(kwargs)
			return SimpleNamespace(name="ASN-TEST")

		with patch(
			"asn_module.templates.pages.asn_new_services.asn_rows_cap_check",
			return_value=lambda *_args, **_kwargs: ([self._breach()], {}),
		):
			with self.assertRaises(PortalValidationError) as ctx:
				create_bulk_asns_for_supplier(
					supplier=self.supplier, rows=self._one_group(), insert_asn=fake_insert
				)

		self.assertEqual(inserted, [])
		messages = " ".join(error.get("message", "") for error in ctx.exception.errors)
		self.assertIn("WIDGET", messages)
		self.assertIn("No ASNs created", messages)

	def test_no_breach_allows_all_asns_to_be_created(self):
		inserted = []

		def fake_insert(**kwargs):
			inserted.append(kwargs)
			return SimpleNamespace(name=f"ASN-{len(inserted)}")

		with patch(
			"asn_module.templates.pages.asn_new_services.asn_rows_cap_check",
			return_value=lambda *_args, **_kwargs: ([], {}),
		):
			names = create_bulk_asns_for_supplier(
				supplier=self.supplier, rows=self._one_group(), insert_asn=fake_insert
			)

		self.assertEqual(len(names), len(inserted))
		self.assertTrue(names)

	def test_a_later_submit_failure_propagates_without_claiming_nothing_was_created(self):
		"""Validation passed for both invoices. The second submit is refused. The refusal
		propagates (the desk request rolls back), and it must not read as a validation failure.
		"""

		def insert_asn(**kwargs):
			if kwargs["header"]["supplier_invoice_no"] == "CAP-INV-2":
				raise PortalValidationError(
					[error_entry(field="items_csv", message="Stock Cap Exceeded for WIDGET")]
				)
			return SimpleNamespace(name="ASN-0001")

		with (
			patch(
				"asn_module.templates.pages.asn_new_services.asn_rows_cap_check",
				return_value=lambda *_args, **_kwargs: ([], {}),
			),
			self.assertRaises(PortalValidationError) as raised,
		):
			create_bulk_asns_for_supplier(
				supplier=self.supplier,
				rows=self._two_groups_same_item(),
				insert_asn=insert_asn,
			)

		messages = " ".join(error.get("message", "") for error in raised.exception.errors)
		self.assertNotIn("No ASNs created", messages)
		self.assertNotIn("ASN-0001", messages)

	def test_consumed_headroom_is_carried_across_groups(self):
		seen_consumed = []

		def fake_breaches(payload_rows, exclude_asn_name=None, consumed=None):
			seen_consumed.append(dict(consumed or {}))
			return [], {("Mumbai", self.po_item.item_code): 1.0}

		with patch(
			"asn_module.templates.pages.asn_new_services.asn_rows_cap_check",
			return_value=fake_breaches,
		):
			create_bulk_asns_for_supplier(
				supplier=self.supplier,
				rows=self._two_groups_same_item(),
				insert_asn=lambda **kwargs: SimpleNamespace(name="ASN-X"),
			)

		self.assertGreaterEqual(len(seen_consumed), 2)
		self.assertEqual(seen_consumed[0], {})
		self.assertEqual(seen_consumed[1], {("Mumbai", self.po_item.item_code): 1.0})

	def test_breaching_group_does_not_contribute_headroom_to_later_group(self):
		"""A group that produces a breach must not have its ``accepted`` folded into
		``consumed`` for the next group.

		``accepted`` is evaluate()'s record of every filtered group's incoming quantity,
		whether or not that particular group breached -- see evaluate()'s docstring. The
		bulk loop must still only fold a group's ``accepted`` into ``consumed`` when that
		group came back breach-free (mirrored here by returning a non-empty ``accepted``
		alongside a breach for the first group). If it folded accepted in regardless, a
		later group referencing the same item would be evaluated against inflated headroom
		it never earned, and could be spuriously blamed for a breach that the earlier
		(rejected) group actually caused.
		"""
		seen_consumed = []

		def fake_breaches(payload_rows, exclude_asn_name=None, consumed=None):
			seen_consumed.append(dict(consumed or {}))
			if len(seen_consumed) == 1:
				return [self._breach()], {("Mumbai", self.po_item.item_code): 1.0}
			return [], {}

		with patch(
			"asn_module.templates.pages.asn_new_services.asn_rows_cap_check",
			return_value=fake_breaches,
		):
			with self.assertRaises(PortalValidationError):
				create_bulk_asns_for_supplier(
					supplier=self.supplier,
					rows=self._two_groups_same_item(),
					insert_asn=lambda **kwargs: SimpleNamespace(name="ASN-X"),
				)

		self.assertEqual(len(seen_consumed), 2)
		self.assertEqual(seen_consumed[0], {})
		self.assertEqual(
			seen_consumed[1],
			{},
			"the second group must not see headroom claimed by the first group's breaching rows",
		)


def _bulk_cap_warehouse(name: str, *, company: str) -> str:
	"""A second real Warehouse under ``company``, distinct from the one
	build_purchase_order_with_mandatory_fields would otherwise default to, so a test can
	control which one is a branch's registered cap warehouse and which one is not.

	``company`` must be the same company create_purchase_order() resolves to (its default
	is not necessarily whichever Company happens to sort first on this site) -- Purchase
	Order validation rejects a warehouse under a different company outright.
	"""
	abbr = frappe.get_cached_value("Company", company, "abbr")
	full_name = f"{name} - {abbr}"
	if not frappe.db.exists("Warehouse", full_name):
		frappe.get_doc(
			{"doctype": "Warehouse", "warehouse_name": name, "company": company, "is_group": 0}
		).insert(ignore_permissions=True)
	return full_name


class TestBulkUploadStockCapRealPipeline(IntegrationTestCase):
	"""Exercises create_bulk_asns_for_supplier end to end against the real evaluate()/
	fetch_cap_context() layer, without mocking breaches_for_asn_rows.

	TestBulkUploadStockCap above mocks the cap check out entirely, so it cannot see bugs
	in the plumbing between the bulk loop and the real cap-checking layer -- which is
	exactly where both regressions covered here lived: the bulk loop crediting headroom
	for a line the evaluator itself would have ignored, and a breach citing a synthetic
	per-group position instead of the row's real CSV line number.
	"""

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

		# Both warehouses are created explicitly, under the same company
		# create_purchase_order() itself defaults to -- rather than letting one of them
		# come from create_purchase_order's own "first Warehouse for this company"
		# fallback (_ensure_warehouse()). That fallback has no explicit ordering, and once
		# this class's own custom warehouse exists in the same uncommitted transaction, it
		# can just as easily be the one that sorts first on a later test in this class --
		# silently collapsing "cap" and "non-cap" onto the very same warehouse.
		company = _resolve_test_company()
		self.cap_warehouse = _bulk_cap_warehouse("_Test Bulk Real Cap WH", company=company)
		self.non_cap_warehouse = _bulk_cap_warehouse("_Test Bulk Real NonCap WH", company=company)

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

	def test_line_in_non_cap_warehouse_does_not_consume_headroom_from_later_group(self):
		"""Reproduces the finding precisely: an earlier invoice group's line lands in a
		warehouse outside the branch's cap-warehouse list -- invisible to the rule -- and
		must not consume headroom that a later group in the same upload actually needs.

		Pre-fix, consumed_from_breach_free_rows summed every line of the first group
		(including the one in the non-cap warehouse) with none of evaluate()'s filters
		applied, so the second group's 50 units were wrongly evaluated against 90 units of
		phantom headroom (90 + 50 = 140 > the cap of 100) and the whole upload was
		rejected. This test fails against that code and passes once the bulk loop carries
		forward evaluate()'s own ``accepted`` dict instead.
		"""
		po_non_cap = self._po(warehouse=self.non_cap_warehouse, qty=90)
		po_cap = self._po(warehouse=self.cap_warehouse, qty=50)
		self.assertEqual(po_non_cap.supplier, po_cap.supplier)

		rows = [
			_bulk_row(po_non_cap, po_non_cap.items[0], row_number=2, invoice_no="REAL-CAP-INV-1", qty=90),
			_bulk_row(po_cap, po_cap.items[0], row_number=3, invoice_no="REAL-CAP-INV-2", qty=50),
		]

		names = create_bulk_asns_for_supplier(
			supplier=po_non_cap.supplier,
			rows=rows,
			insert_asn=lambda **kwargs: SimpleNamespace(
				name=f"ASN-REAL-{kwargs['header']['supplier_invoice_no']}"
			),
		)

		self.assertEqual(len(names), 2)

	def test_breach_error_reports_the_real_csv_row_number(self):
		"""The reported row number must be the CSV row (ParsedBulkRow.row_number), not a
		position within this invoice group. Pre-fix, _collect_stock_cap_errors built its
		cap-check rows via ``enumerate(items, start=1)``, which restarts at 1 for every
		invoice group regardless of where its rows actually sat in the uploaded CSV, and
		omitted ``row_number=`` on the error_entry call entirely. This test fails against
		that code (row_number is None, or the group-relative 1) and passes once the real
		CSV row_number is threaded through.
		"""
		po = self._po(warehouse=self.cap_warehouse, qty=1000)
		row = _bulk_row(po, po.items[0], row_number=9, invoice_no="REAL-CAP-INV-ROWNUM", qty=150)

		with self.assertRaises(PortalValidationError) as ctx:
			create_bulk_asns_for_supplier(
				supplier=po.supplier,
				rows=[row],
				insert_asn=lambda **kwargs: SimpleNamespace(name="ASN-REAL-ROWNUM"),
			)

		row_numbers = [error.get("row_number") for error in ctx.exception.errors]
		self.assertIn(9, row_numbers)
		self.assertNotIn(1, row_numbers)

	def test_validation_query_count_does_not_grow_with_row_count(self):
		"""Every row after the first is over Remaining Qty, so the per-row Stock Cap check
		runs for each one, and each row is its own invoice group, so the per-group check
		does too. Neither may add queries per row (issue #137).
		"""
		po = self._po(warehouse=self.cap_warehouse, qty=10)

		def validation_queries(count: int) -> int:
			rows = [
				_bulk_row(po, po.items[0], row_number=idx + 2, invoice_no=f"QC-{count}-{idx}", qty=6)
				for idx in range(count)
			]
			with (
				patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql,
				self.assertRaises(PortalValidationError),
			):
				validate_bulk_rows(po.supplier, rows)
			return sql.call_count

		validation_queries(2)  # warm metadata and permission caches
		self.assertEqual(validation_queries(40), validation_queries(2))


class TestBulkRowFieldChecks(IntegrationTestCase):
	def _line(self, *, invoice_no="INV-1", invoice_date=None, vehicle="MH12AB1234") -> bytes:
		dates = _test_dates()
		invoice_date = dates["supplier_invoice_date"] if invoice_date is None else invoice_date
		return _bulk_csv_content(
			f"{invoice_no},{invoice_date},{dates['expected_delivery_date']},,,,{vehicle},,250,PO-0001,1,ITEM-001,10,25"
		)

	def _first_error(self, content: bytes) -> dict:
		with self.assertRaises(PortalValidationError) as ctx:
			parse_bulk_csv_content(content)
		return ctx.exception.errors[0]

	def test_blank_vehicle_number_is_a_row_error_with_invoice_no(self):
		error = self._first_error(self._line(vehicle=""))
		self.assertEqual(
			(error["row_number"], error["invoice_no"], error["field"]), (2, "INV-1", "vehicle_number")
		)

	def test_unreadable_invoice_date_is_a_row_error(self):
		for bad in ("soon", "2026-13-45"):
			error = self._first_error(self._line(invoice_date=bad))
			self.assertEqual((error["row_number"], error["field"]), (2, "supplier_invoice_date"))
			self.assertEqual(error["invoice_no"], "INV-1")
			self.assertEqual(frappe.local.message_log, [])

	def test_invoice_date_is_normalised_to_iso(self):
		rows = parse_bulk_csv_content(self._line(invoice_date="31/12/2026"))
		self.assertEqual(rows[0].supplier_invoice_date, "2026-12-31")

	def test_invoice_no_over_140_characters_is_a_row_error_without_html(self):
		error = self._first_error(self._line(invoice_no="X" * 141))
		self.assertEqual((error["row_number"], error["field"]), (2, "supplier_invoice_no"))
		self.assertEqual(error["invoice_no"], "X" * 141)
		self.assertNotIn("<", error["message"])
		self.assertEqual(len(parse_bulk_csv_content(self._line(invoice_no="X" * 140))), 1)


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
				"asn_module.templates.pages.asn_new_services.insert_and_submit_asn",
				side_effect=insert_side_effect,
			),
			patch("asn_module.templates.pages.asn_new_services.frappe.sendmail") as sendmail,
			# The job commits each ASN; a real commit would break the test's rollback.
			patch.object(frappe.db, "commit") as commit,
		):
			create_bulk_asns_job("Supp-001", self.PAYLOADS, "Administrator")
		sendmail.assert_called_once()
		self.commits = commit.call_count
		return sendmail.call_args.kwargs

	def test_emails_the_created_asns(self):
		mail = self._run([SimpleNamespace(name="ASN-J1"), SimpleNamespace(name="ASN-J2")])

		self.assertEqual(self.commits, 2)
		self.assertEqual(mail["recipients"], [frappe.db.get_value("User", "Administrator", "email")])
		self.assertIn("ASN-J1, ASN-J2", mail["message"])
		self.assertEqual(mail["subject"], "Bulk ASN upload finished")

	def test_a_refused_submit_keeps_earlier_asns_and_emails_the_escaped_reason(self):
		refusal = PortalValidationError([error_entry(field="items_csv", message="<b>Stock Cap</b>")])
		with patch.object(frappe.db, "rollback") as rollback:
			mail = self._run([SimpleNamespace(name="ASN-J1"), refusal])

		rollback.assert_not_called()
		self.assertEqual(self.commits, 1)
		self.assertIn("ASN-J1", mail["message"])
		self.assertIn("&lt;b&gt;Stock Cap&lt;/b&gt;", mail["message"])
		self.assertEqual(mail["subject"], "Bulk ASN upload stopped")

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
		self.assertIn("Created and submitted 1 ASN(s): ASN-J1", mail["message"])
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
			patch("asn_module.templates.pages.asn_new_services.insert_and_submit_asn") as insert,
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
		with self.assertRaises(PortalValidationError) as ctx:
			parse_required_supplier_invoice_amount("abc", row_number=2)
		self.assertIn("Row 2: supplier_invoice_amount is not a number", ctx.exception.errors[0]["message"])

	def test_real_zero_and_thousands_still_parse(self):
		self.assertEqual(parse_non_negative_rate("0.00", row_number=1, field="rate"), 0.0)
		self.assertEqual(parse_non_negative_rate("1,000.5", row_number=1, field="rate"), 1000.5)
