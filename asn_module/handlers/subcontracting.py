import frappe
from frappe import _
from frappe.utils import cint

from asn_module.handlers.gate_pass_create import _set_field
from asn_module.handlers.purchase_receipt import (
	_pair_unmapped_rows,
	_record_linked_received_qty,
)
from asn_module.handlers.utils import (
	fill_custom_fiscal_year,
	open_existing,
	refuse_repeat_asn_booking,
	store_scan_code,
)
from asn_module.qr_engine.scan_codes import void_scan_codes
from asn_module.stock_cap.api import breaches_for_subcontracting_receipt
from asn_module.stock_cap.messages import throw_stock_cap_exceeded

SUBCONTRACTING_RECEIPT_PR_ACTION = "create_purchase_receipt_from_subcontracting_receipt"


def create_receipt_from_subcontracting_receipt(source_doctype: str, source_name: str, payload: dict) -> dict:
	"""Create a draft Purchase Receipt from a submitted Subcontracting Receipt.

	The finished goods the supplier returned are received into stock through
	a Purchase Receipt; the invoice for that receipt is raised from it in turn,
	never from the Subcontracting Receipt itself.
	"""
	del source_doctype, payload

	scr = frappe.get_doc("Subcontracting Receipt", source_name)
	if scr.docstatus != 1:
		frappe.throw(_("Subcontracting Receipt {0} must be submitted").format(source_name))
	if getattr(scr, "is_return", 0):
		frappe.throw(_("A subcontracting return does not create a Purchase Receipt."))

	existing = find_receipt_from_subcontracting_receipt(scr.name)
	if existing:
		return existing

	from erpnext.subcontracting.doctype.subcontracting_receipt.subcontracting_receipt import (
		make_purchase_receipt,
	)

	pr = make_purchase_receipt(scr.name)
	_set_field(pr, "custom_purchase_receipt_type", "Job")
	fill_custom_fiscal_year(pr)
	pr.insert()

	return {
		"doctype": "Purchase Receipt",
		"name": pr.name,
		"url": f"/app/purchase-receipt/{pr.name}",
		"message": _("Purchase Receipt {0} created from Subcontracting Receipt {1}").format(
			pr.name, scr.name
		),
	}


def find_receipt_from_subcontracting_receipt(subcontracting_receipt: str) -> dict | None:
	"""The uncancelled Purchase Receipt made from this Subcontracting Receipt, a submitted one first."""
	name = frappe.db.get_value(
		"Purchase Receipt",
		{"subcontracting_receipt": subcontracting_receipt, "docstatus": ["!=", 2], "is_return": 0},
		"name",
		order_by="docstatus desc",
	)
	return open_existing("Purchase Receipt", name) if name else None


def stamp_asn_from_subcontracting_receipt(doc, method=None) -> None:
	"""Link a Purchase Receipt made from a Subcontracting Receipt to the same Job ASN.

	Runs before_insert, so the receipt ERPNext creates by itself on submit is linked too.
	"""
	del method
	if doc.get("subcontracting_receipt") and not cint(doc.get("is_return")):
		doc.asn = frappe.db.get_value("Subcontracting Receipt", doc.subcontracting_receipt, "asn")


def on_subcontracting_receipt_before_submit(doc, method=None):
	"""Block a receipt that would carry a finished good above its branch maximum.

	Runs before_submit so no stock ledger entry is written before the block. Rows the ASN
	map does not know (an amended receipt) are paired to their ASN lines first. A Job ASN
	another receipt already booked is refused.
	"""
	del method
	refuse_repeat_asn_booking(doc)
	_pair_unmapped_rows(doc, "subcontracting_order_item")
	breaches = breaches_for_subcontracting_receipt(doc)
	if breaches:
		throw_stock_cap_exceeded(breaches)


def on_subcontracting_receipt_submit(doc, method=None):
	"""Store the Purchase Receipt scan code and record the receipt on its Job ASN.

	Mirrors a linked Purchase Receipt: received qty goes onto the mapped ASN lines and the
	ASN becomes Received or Closed. A return records nothing against the ASN.
	"""
	del method
	if getattr(doc, "is_return", 0):
		return
	store_scan_code(doc, SUBCONTRACTING_RECEIPT_PR_ACTION)
	if getattr(doc, "asn", None):
		_record_receipt_on_asn(doc, sign=1)


def on_subcontracting_receipt_cancel(doc, method=None):
	"""Void the receipt scan code and take back the qty submit recorded on the Job ASN."""
	del method
	void_scan_codes(SUBCONTRACTING_RECEIPT_PR_ACTION, "Subcontracting Receipt", doc.name)
	if getattr(doc, "is_return", 0) or not getattr(doc, "asn", None):
		return
	_record_receipt_on_asn(doc, sign=-1)


def _record_receipt_on_asn(doc, sign: int) -> None:
	"""Add (sign 1) or take back (sign -1) the receipt's qty on its ASN lines, then set the status."""
	if _record_linked_received_qty(doc, sign=sign):
		frappe.get_doc("ASN", doc.asn).update_receipt_status()
