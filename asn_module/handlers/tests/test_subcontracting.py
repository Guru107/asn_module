from unittest.mock import patch

import frappe
from frappe.utils import nowdate

from asn_module.asn_module.doctype.asn.test_asn import create_purchase_order
from asn_module.handlers.subcontracting import on_subcontracting_receipt_submit
from asn_module.tests.compat import IntegrationTestCase
from asn_module.utils.test_setup import (
	apply_bom_site_requirements,
	apply_item_site_requirements,
	resolve_test_company,
)


def patch_subcontracting_incoming_rate(return_value):
	"""Patch the incoming-rate function the installed Subcontracting Controller calls.

	ERPNext version-16 renamed the import from ``get_incoming_rate`` to
	``_get_incoming_rate``. Patching a name the module does not have raises
	AttributeError before the receipt is created.
	"""
	import erpnext.controllers.subcontracting_controller as controller

	name = "_get_incoming_rate" if hasattr(controller, "_get_incoming_rate") else "get_incoming_rate"
	return patch(f"erpnext.controllers.subcontracting_controller.{name}", return_value=return_value)


def make_integration_subcontracting_order(*, po_item_code=None):
	"""A submitted, open Subcontracting Order with one finished good line."""
	return TestSubcontractingHandlers()._make_integration_subcontracting_order(po_item_code=po_item_code)


class TestSubcontractingHandlers(IntegrationTestCase):
	def _ensure_item(self, item_code: str, *, is_stock_item: int = 1):
		if frappe.db.exists("Item", item_code):
			return item_code

		item_group = frappe.db.get_value("Item Group", {}, "name") or "All Item Groups"
		uom = frappe.db.get_value("UOM", {}, "name") or "Nos"
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": item_code,
				"item_name": item_code,
				"item_group": item_group,
				"stock_uom": uom,
				"is_stock_item": is_stock_item,
				"is_sub_contracted_item": 1 if is_stock_item else 0,
			}
		)
		apply_item_site_requirements(item)
		item.insert(ignore_permissions=True)
		return item_code

	def _ensure_warehouse(self, warehouse_name: str, company: str) -> str:
		existing = frappe.db.get_value(
			"Warehouse",
			{"warehouse_name": warehouse_name, "company": company},
			"name",
		)
		if existing:
			return existing

		warehouse = frappe.get_doc(
			{
				"doctype": "Warehouse",
				"warehouse_name": warehouse_name,
				"company": company,
			}
		)
		warehouse.insert(ignore_permissions=True)
		return warehouse.name

	def _ensure_bom(self, fg_item: str, rm_item: str, company: str, uom: str) -> str:
		existing = frappe.db.get_value(
			"BOM", {"item": fg_item, "is_active": 1, "is_default": 1, "docstatus": 1}, "name"
		)
		if existing:
			return existing

		bom = frappe.get_doc(
			{
				"doctype": "BOM",
				"item": fg_item,
				"company": company,
				"quantity": 1,
				"uom": uom,
				"items": [
					{
						"item_code": rm_item,
						"qty": 1,
						"uom": uom,
						"rate": 5,
					}
				],
			}
		)
		apply_bom_site_requirements(bom)
		bom.insert(ignore_permissions=True)
		bom.submit()
		return bom.name

	def _make_integration_subcontracting_order(self, *, po_item_code=None):
		company = resolve_test_company()
		source_warehouse = self._ensure_warehouse("_Test Subcontract Source Warehouse", company)
		supplier_warehouse = self._ensure_warehouse("_Test Subcontract Supplier Warehouse", company)
		po = create_purchase_order(
			company=company,
			warehouse=source_warehouse,
			item_code=po_item_code,
		)
		supplier = po.supplier
		uom = po.items[0].uom

		fg_item = self._ensure_item("_Test Subcontract FG Item")
		service_item = self._ensure_item("_Test Subcontract Service Item", is_stock_item=0)
		rm_item = self._ensure_item("_Test Subcontract RM Item")
		frappe.db.set_value("Item", rm_item, "valuation_rate", 5)
		bom = self._ensure_bom(fg_item, rm_item, company, uom)

		sco = frappe.get_doc(
			{
				"doctype": "Subcontracting Order",
				"purchase_order": po.name,
				"supplier": supplier,
				"supplier_name": supplier,
				"supplier_warehouse": supplier_warehouse,
				"company": company,
				"transaction_date": nowdate(),
				"status": "Open",
				"items": [
					{
						"item_code": fg_item,
						"item_name": fg_item,
						"bom": bom,
						"qty": 2,
						"stock_uom": uom,
						"rate": 100,
						"amount": 200,
						"warehouse": source_warehouse,
						"purchase_order_item": po.items[0].name,
						"received_qty": 0,
					}
				],
				"service_items": [
					{
						"item_code": service_item,
						"qty": 2,
						"rate": 10,
						"amount": 20,
						"fg_item": fg_item,
						"fg_item_qty": 2,
						"warehouse": source_warehouse,
						"purchase_order_item": po.items[0].name,
					}
				],
				"supplied_items": [
					{
						"main_item_code": fg_item,
						"rm_item_code": rm_item,
						"stock_uom": uom,
						"reserve_warehouse": source_warehouse,
						"required_qty": 2,
						"total_supplied_qty": 0,
						"rate": 5,
					}
				],
			}
		)

		with patch(
			"erpnext.subcontracting.doctype.subcontracting_order.subcontracting_order.SubcontractingOrder.validate"
		):
			sco.insert(ignore_permissions=True, ignore_mandatory=True)
		frappe.db.set_value("Subcontracting Order", sco.name, "docstatus", 1, update_modified=False)
		frappe.db.set_value("Subcontracting Order", sco.name, "status", "Open", update_modified=False)
		return frappe.get_doc("Subcontracting Order", sco.name)

	def test_on_subcontracting_receipt_submit_skips_returns(self):
		doc = frappe._dict(doctype="Subcontracting Receipt", name="SCR-0001", is_return=1)

		with patch("asn_module.handlers.subcontracting.store_scan_code") as store:
			on_subcontracting_receipt_submit(doc, "on_submit")

		store.assert_not_called()

	def test_incoming_rate_patch_follows_the_private_name_when_that_is_what_erpnext_calls(self):
		import erpnext.controllers.subcontracting_controller as controller

		had_public = hasattr(controller, "get_incoming_rate")
		public = getattr(controller, "get_incoming_rate", None)
		had_private = hasattr(controller, "_get_incoming_rate")
		private = getattr(controller, "_get_incoming_rate", None)
		try:
			if had_public:
				del controller.get_incoming_rate
			controller._get_incoming_rate = lambda *args, **kwargs: 0
			with patch_subcontracting_incoming_rate(7):
				self.assertEqual(controller._get_incoming_rate(), 7)
		finally:
			if had_public:
				controller.get_incoming_rate = public
			if had_private:
				controller._get_incoming_rate = private
			else:
				del controller._get_incoming_rate
