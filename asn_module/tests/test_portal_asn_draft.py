"""A supplier draft is saved without scan codes. Submit stores the scan code label."""

from types import SimpleNamespace
from unittest.mock import patch

import frappe

from asn_module.asn_module.doctype.asn.asn import get_purchase_order_items
from asn_module.asn_module.doctype.asn.test_asn import (
	_ensure_item,
	create_purchase_order,
	make_test_asn,
)
from asn_module.templates.pages.asn import delete_portal_asn, get_context, submit_portal_asn
from asn_module.templates.pages.asn_new import portal_draft_form
from asn_module.tests.compat import IntegrationTestCase
from asn_module.utils.test_setup import before_tests, build_purchase_order_with_mandatory_fields


class TestPortalAsnDraft(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		before_tests()
		_ensure_item()

	def test_a_draft_has_no_scan_codes_until_the_supplier_submits(self):
		po = build_purchase_order_with_mandatory_fields(
			create_purchase_order,
			tax_description="_Test Portal Draft Tax",
			qty=10,
		)
		asn = make_test_asn(purchase_order=po, qty=2)
		asn.insert(ignore_permissions=True)
		asn.reload()
		self.assertEqual(asn.docstatus, 0)
		self.assertEqual(asn.status, "Draft")
		self.assertFalse(asn.scan_code_label)

		form = portal_draft_form(asn.supplier, asn.name)
		self.assertEqual(form["supplier_invoice_no"], asn.supplier_invoice_no)
		self.assertEqual(form["rows"][0]["qty"], 2)
		self.assertEqual(form["purchase_order"], po.name)

		with patch(
			"asn_module.templates.pages.asn._get_supplier_for_user",
			return_value=asn.supplier,
		):
			result = submit_portal_asn(asn.name)

		asn.reload()
		self.assertEqual(asn.docstatus, 1)
		self.assertEqual(asn.status, "Submitted")
		self.assertTrue(asn.scan_code_label)
		self.assertTrue(result["redirect"].startswith("/asn/"))
		self.assertIsNone(portal_draft_form(asn.supplier, asn.name))

	def _as_supplier(self, supplier: str):
		return patch("asn_module.templates.pages.asn._get_supplier_for_user", return_value=supplier)

	def test_deleting_a_draft_frees_its_quantity_and_invoice_number(self):
		po = create_purchase_order(qty=10)
		draft = make_test_asn(purchase_order=po, qty=10).insert(ignore_permissions=True)
		self.assertEqual(get_purchase_order_items(po.name), [])

		with self._as_supplier("_Test Another Supplier"), self.assertRaises(frappe.PermissionError):
			delete_portal_asn(draft.name)
		self.assertTrue(frappe.db.exists("ASN", draft.name))

		with self._as_supplier(draft.supplier):
			delete_portal_asn(draft.name)

		self.assertFalse(frappe.db.exists("ASN", draft.name))
		self.assertEqual(get_purchase_order_items(po.name)[0]["qty"], 10)
		make_test_asn(purchase_order=po, supplier_invoice_no=draft.supplier_invoice_no).insert(
			ignore_permissions=True
		)

	def test_the_list_shows_every_draft_above_the_newest_other_asns(self):
		po = create_purchase_order(qty=10)
		drafts = [make_test_asn(purchase_order=po).insert(ignore_permissions=True).name for _ in range(2)]
		submitted = []
		for _ in range(2):
			asn = make_test_asn(purchase_order=po).insert(ignore_permissions=True)
			asn.submit()
			submitted.append(asn.name)

		context = SimpleNamespace()
		with (
			self._as_supplier(po.supplier),
			patch("asn_module.templates.pages.asn.RECENT_ASN_LIMIT", 1),
		):
			get_context(context)

		names = [row.name for row in context.asn_list]
		self.assertTrue(set(drafts) <= set(names[:-1]))
		self.assertTrue(all(row.docstatus == 0 and row.can_delete_portal for row in context.asn_list[:-1]))
		self.assertIn(names[-1], submitted)
		self.assertFalse(context.asn_list[-1].can_delete_portal)
