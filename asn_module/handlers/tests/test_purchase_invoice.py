from unittest.mock import patch

import frappe
from erpnext.controllers.sales_and_purchase_return import make_return_doc
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_invoice as make_pi_from_pr
from frappe.utils import getdate

from asn_module.asn_module.doctype.asn.test_asn import (
	before_tests,
	create_purchase_order_with_fiscal_dates,
	make_test_asn,
)
from asn_module.handlers.purchase_invoice import (
	create_from_purchase_receipt,
	find_invoice_from_purchase_receipt,
)
from asn_module.qr_engine.dispatch import dispatch
from asn_module.qr_engine.scan_codes import get_or_create_scan_code
from asn_module.tests.compat import IntegrationTestCase
from asn_module.utils.test_setup import apply_receipt_site_requirements


class TestCreatePurchaseInvoice(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		before_tests()
		super().setUpClass()

	def _make_submitted_purchase_receipt(self, *, asn=None, per_billed=0, qty=2):
		purchase_order = create_purchase_order_with_fiscal_dates()
		if asn is None:
			asn = make_test_asn(purchase_order=purchase_order)
			asn.insert(ignore_permissions=True)
			asn.submit()

		pr = frappe.get_doc(
			{
				"doctype": "Purchase Receipt",
				"supplier": purchase_order.supplier,
				"company": purchase_order.company,
				"asn": asn.name,
				"items": [
					{
						"item_code": purchase_order.items[0].item_code,
						"qty": qty,
						"rate": purchase_order.items[0].rate,
						"purchase_order": purchase_order.name,
						"purchase_order_item": purchase_order.items[0].name,
						"warehouse": purchase_order.items[0].warehouse,
					}
				],
			}
		)
		apply_receipt_site_requirements(pr)
		pr.insert(ignore_permissions=True)
		if per_billed:
			frappe.db.set_value("Purchase Receipt", pr.name, "per_billed", per_billed, update_modified=False)
			pr.reload()
		with (
			patch("asn_module.handlers.purchase_receipt.store_scan_code"),
		):
			pr.submit()
		return pr

	def _make_partially_billed_purchase_receipt(self, billed_qty=4):
		pr = self._make_submitted_purchase_receipt(qty=10)
		partial_pi = make_pi_from_pr(pr.name)
		partial_pi.items[0].qty = billed_qty
		partial_pi.save(ignore_permissions=True)
		partial_pi.submit()
		pr.reload()
		return pr, partial_pi

	def _make_partially_billed_and_returned_purchase_receipt(self):
		pr = self._make_submitted_purchase_receipt(qty=10)
		partial_pi = make_pi_from_pr(pr.name)
		partial_pi.items[0].qty = 4
		partial_pi.save(ignore_permissions=True)
		partial_pi.submit()

		from erpnext.stock.doctype.purchase_receipt.purchase_receipt import make_purchase_return

		return_pr = make_purchase_return(pr.name)
		return_pr.asn = pr.asn
		with (
			patch("asn_module.handlers.purchase_receipt.store_scan_code"),
		):
			return_pr.submit()

		pr.reload()
		self.assertEqual(return_pr.items[0].purchase_receipt_item, pr.items[0].name)
		self.assertEqual(pr.items[0].returned_qty, 10)
		return pr, partial_pi, return_pr

	def test_an_invoice_made_without_a_scan_takes_the_asn_of_its_receipt(self):
		pr = self._make_submitted_purchase_receipt()
		asn = frappe.get_doc("ASN", pr.asn)

		pi = make_pi_from_pr(pr.name)
		pi.insert(ignore_permissions=True)

		self.assertEqual(pi.asn, asn.name)
		self.assertEqual(pi.bill_no, asn.supplier_invoice_no)
		self.assertEqual(getdate(pi.bill_date), getdate(asn.supplier_invoice_date))

	def test_a_supplier_invoice_number_already_typed_is_kept(self):
		pi = make_pi_from_pr(self._make_submitted_purchase_receipt().name)
		pi.bill_no = "TYPED-BY-HAND"
		pi.insert(ignore_permissions=True)

		self.assertTrue(pi.asn)
		self.assertEqual(pi.bill_no, "TYPED-BY-HAND")
		self.assertFalse(pi.bill_date, "the ASN's date belongs to the ASN's number")

	def test_the_asn_date_is_filled_when_the_form_already_set_its_number(self):
		pr = self._make_submitted_purchase_receipt()
		asn = frappe.get_doc("ASN", pr.asn)
		pi = make_pi_from_pr(pr.name)
		pi.bill_no = asn.supplier_invoice_no
		pi.insert(ignore_permissions=True)

		self.assertEqual(getdate(pi.bill_date), getdate(asn.supplier_invoice_date))

	def _swap_receipt(self, pi, pr):
		row = make_pi_from_pr(pr.name).items[0].as_dict(no_default_fields=True)
		pi.items = []
		pi.append("items", row)
		pi.save(ignore_permissions=True)

	def test_swapping_the_receipt_on_a_saved_draft_swaps_the_supplier_invoice(self):
		first = self._make_submitted_purchase_receipt()
		second = self._make_submitted_purchase_receipt()
		pi = make_pi_from_pr(first.name)
		pi.insert(ignore_permissions=True)

		self._swap_receipt(pi, second)

		asn = frappe.get_doc("ASN", second.asn)
		self.assertEqual(pi.asn, asn.name)
		self.assertEqual(pi.bill_no, asn.supplier_invoice_no)
		self.assertEqual(getdate(pi.bill_date), getdate(asn.supplier_invoice_date))

	def test_swapping_the_receipt_keeps_a_typed_supplier_invoice_number(self):
		first = self._make_submitted_purchase_receipt()
		second = self._make_submitted_purchase_receipt()
		pi = make_pi_from_pr(first.name)
		pi.bill_no = "TYPED-BY-HAND"
		pi.insert(ignore_permissions=True)

		self._swap_receipt(pi, second)

		self.assertEqual(pi.asn, second.asn)
		self.assertEqual(pi.bill_no, "TYPED-BY-HAND")

	def test_swapping_to_a_receipt_without_an_asn_clears_the_link(self):
		first = self._make_submitted_purchase_receipt()
		second = self._make_submitted_purchase_receipt()
		frappe.db.set_value("Purchase Receipt", second.name, "asn", None)
		pi = make_pi_from_pr(first.name)
		pi.insert(ignore_permissions=True)

		self._swap_receipt(pi, second)

		self.assertFalse(pi.asn)
		self.assertFalse(pi.bill_no)
		self.assertFalse(pi.bill_date)

	def test_a_debit_note_gets_no_asn(self):
		pi = make_pi_from_pr(self._make_submitted_purchase_receipt().name)
		pi.insert(ignore_permissions=True)
		pi.submit()

		debit_note = make_return_doc("Purchase Invoice", pi.name)
		debit_note.insert(ignore_permissions=True)

		self.assertTrue(debit_note.items[0].purchase_receipt)
		self.assertFalse(debit_note.asn)

	def test_a_row_of_a_second_asn_added_to_a_saved_draft_is_refused(self):
		first = self._make_submitted_purchase_receipt()
		second = self._make_submitted_purchase_receipt()
		pi = make_pi_from_pr(first.name)
		pi.insert(ignore_permissions=True)

		row = make_pi_from_pr(second.name).items[0].as_dict(no_default_fields=True)
		pi.append("items", row)
		with self.assertRaises(frappe.ValidationError) as raised:
			pi.save(ignore_permissions=True)

		self.assertIn(first.asn, str(raised.exception))
		self.assertIn(second.asn, str(raised.exception))

	def test_creates_draft_purchase_invoice_from_purchase_receipt(self):
		asn = make_test_asn(supplier_invoice_no=f"INV-{frappe.generate_hash(length=8)}")
		asn.insert(ignore_permissions=True)
		with (
			patch("asn_module.handlers.purchase_receipt.store_scan_code"),
		):
			asn.submit()
		pr = self._make_submitted_purchase_receipt(asn=asn)

		result = create_from_purchase_receipt(
			source_doctype="Purchase Receipt",
			source_name=pr.name,
			payload={"action": "create_purchase_invoice"},
		)

		self.assertEqual(result["doctype"], "Purchase Invoice")
		pi = frappe.get_doc("Purchase Invoice", result["name"])
		self.assertEqual(pi.docstatus, 0)
		self.assertEqual(pi.supplier, pr.supplier)
		self.assertEqual(pi.bill_no, asn.supplier_invoice_no)
		self.assertEqual(pi.bill_date, asn.supplier_invoice_date)
		self.assertEqual(pi.asn, pr.asn)
		self.assertEqual(len(pi.items), len(pr.items))
		self.assertEqual(pi.items[0].purchase_receipt, pr.name)
		self.assertEqual(pi.items[0].pr_detail, pr.items[0].name)
		self.assertEqual(pi.items[0].purchase_order, pr.items[0].purchase_order)
		self.assertEqual(pi.items[0].po_detail, pr.items[0].purchase_order_item)

	def test_returns_existing_draft_purchase_invoice_for_same_purchase_receipt(self):
		pr = self._make_submitted_purchase_receipt()

		first = create_from_purchase_receipt(
			source_doctype="Purchase Receipt",
			source_name=pr.name,
			payload={"action": "create_purchase_invoice"},
		)
		second = create_from_purchase_receipt(
			source_doctype="Purchase Receipt",
			source_name=pr.name,
			payload={"action": "create_purchase_invoice"},
		)

		self.assertEqual(first["name"], second["name"])
		self.assertEqual(
			frappe.db.count("Purchase Invoice Item", {"purchase_receipt": pr.name, "docstatus": 0}),
			1,
		)

	def test_uses_pending_quantity_for_partially_billed_purchase_receipt(self):
		pr, partial_pi = self._make_partially_billed_purchase_receipt(billed_qty=4)

		result = create_from_purchase_receipt(
			source_doctype="Purchase Receipt",
			source_name=pr.name,
			payload={"action": "create_purchase_invoice"},
		)

		pi = frappe.get_doc("Purchase Invoice", result["name"])
		self.assertEqual(partial_pi.items[0].qty, 4)
		self.assertEqual(pi.items[0].qty, 6)
		self.assertEqual(pi.items[0].received_qty, 10)
		self.assertEqual(pi.items[0].purchase_receipt, pr.name)

	def test_raises_when_no_pending_quantity_after_partial_bill_and_return(self):
		pr, partial_pi, return_pr = self._make_partially_billed_and_returned_purchase_receipt()
		old_value = frappe.db.get_single_value(
			"Buying Settings", "bill_for_rejected_quantity_in_purchase_invoice"
		)
		frappe.db.set_single_value("Buying Settings", "bill_for_rejected_quantity_in_purchase_invoice", 0)
		self.addCleanup(
			frappe.db.set_single_value,
			"Buying Settings",
			"bill_for_rejected_quantity_in_purchase_invoice",
			old_value,
		)

		self.assertEqual(partial_pi.items[0].qty, 4)
		self.assertEqual(return_pr.items[0].qty, -10)

		with self.assertRaises(frappe.ValidationError) as excinfo:
			create_from_purchase_receipt(
				source_doctype="Purchase Receipt",
				source_name=pr.name,
				payload={"action": "create_purchase_invoice"},
			)

		self.assertIn("already been Invoiced/Returned", str(excinfo.exception))

	def test_rejects_unsubmitted_purchase_receipt(self):
		pr = self._make_submitted_purchase_receipt()
		frappe.db.set_value("Purchase Receipt", pr.name, "docstatus", 0, update_modified=False)

		with self.assertRaises(frappe.ValidationError):
			create_from_purchase_receipt(
				source_doctype="Purchase Receipt",
				source_name=pr.name,
				payload={"action": "create_purchase_invoice"},
			)

	def test_a_second_invoice_for_a_fully_invoiced_asn_is_refused(self):
		pr = self._make_submitted_purchase_receipt(qty=2)
		first = self._invoice_from_receipt(pr)
		first.items[0].qty = 1
		first.save(ignore_permissions=True)
		first.submit()

		# The ASN is only half invoiced: an invoice for the rest submits.
		rest = self._invoice_from_receipt(pr)
		rest.submit()

		# Amend copies the ASN link, so the copy is a third invoice for the same ASN.
		extra = frappe.copy_doc(rest)
		extra.docstatus = 0
		extra.insert(ignore_permissions=True)
		with self.assertRaises(frappe.ValidationError) as raised:
			extra.submit()
		message = str(raised.exception)
		self.assertIn(f"ASN {pr.asn} is already fully invoiced on Purchase Invoice", message)
		self.assertTrue(first.name in message or rest.name in message, message)

	def _invoice_from_receipt(self, pr):
		result = create_from_purchase_receipt(
			source_doctype="Purchase Receipt",
			source_name=pr.name,
			payload={"action": "create_purchase_invoice"},
		)
		return frappe.get_doc("Purchase Invoice", result["name"])

	def test_a_fully_billed_receipt_opens_its_submitted_invoice(self):
		pr = self._make_submitted_purchase_receipt()
		invoice = make_pi_from_pr(pr.name)
		invoice.insert(ignore_permissions=True)
		invoice.submit()

		result = create_from_purchase_receipt("Purchase Receipt", pr.name, {})

		self.assertEqual(result["name"], invoice.name)
		self.assertEqual(result["message"], f"Existing Purchase Invoice {invoice.name} opened")
		self.assertEqual(find_invoice_from_purchase_receipt(pr.name)["name"], invoice.name)
		invoice.cancel()
		self.assertIsNone(find_invoice_from_purchase_receipt(pr.name))

	def test_a_leftover_draft_does_not_hide_the_invoice_of_a_fully_billed_receipt(self):
		pr = self._make_submitted_purchase_receipt()
		code = get_or_create_scan_code("create_purchase_invoice", "Purchase Receipt", pr.name)
		by_hand = make_pi_from_pr(pr.name)
		by_hand.insert(ignore_permissions=True)
		draft = make_pi_from_pr(pr.name)
		draft.insert(ignore_permissions=True)
		# Still unbilled: the scan opens a draft and uses the code.
		self.assertEqual(dispatch(code=code)["name"], draft.name)
		by_hand.submit()

		self.assertEqual(create_from_purchase_receipt("Purchase Receipt", pr.name, {})["name"], by_hand.name)
		self.assertEqual(dispatch(code=code)["name"], by_hand.name)

	def test_rejects_fully_billed_purchase_receipt(self):
		pr = self._make_submitted_purchase_receipt(per_billed=100)

		with self.assertRaises(frappe.ValidationError):
			create_from_purchase_receipt(
				source_doctype="Purchase Receipt",
				source_name=pr.name,
				payload={"action": "create_purchase_invoice"},
			)
