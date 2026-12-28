import frappe
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import (
	make_purchase_invoice as make_purchase_invoice_from_pr,
)
from frappe import _
from frappe.query_builder import DocType, Order
from frappe.utils import cint, flt

from asn_module.handlers.purchase_receipt import refuse_qty_declared_on_open_asns
from asn_module.handlers.utils import fill_custom_fiscal_year, open_existing, refuse_repeat_asn_booking


def create_from_purchase_receipt(source_doctype: str, source_name: str, payload: dict) -> dict:
	"""Create a draft Purchase Invoice from a submitted Purchase Receipt."""
	del source_doctype, payload

	pr = frappe.get_doc("Purchase Receipt", source_name)
	if pr.docstatus != 1:
		frappe.throw(
			_("Purchase Receipt {0} must be submitted before creating a Purchase Invoice").format(pr.name)
		)

	fully_billed = flt(pr.per_billed) >= 100
	existing = _invoice_of_receipt(pr.name, fully_billed)
	# A partly billed receipt still needs an invoice for the rest.
	if existing and (fully_billed or existing.docstatus == 0):
		return open_existing("Purchase Invoice", existing.name)
	if fully_billed:
		frappe.throw(_("Purchase Receipt {0} is already fully billed").format(pr.name))

	pi = make_purchase_invoice_from_pr(pr.name)
	fill_custom_fiscal_year(pi)
	pi.insert()

	return {
		"doctype": "Purchase Invoice",
		"name": pi.name,
		"url": f"/app/purchase-invoice/{pi.name}",
		"message": _("Purchase Invoice {0} created from Purchase Receipt {1}").format(pi.name, pr.name),
	}


def find_invoice_from_purchase_receipt(purchase_receipt: str) -> dict | None:
	per_billed = frappe.db.get_value("Purchase Receipt", purchase_receipt, "per_billed")
	existing = _invoice_of_receipt(purchase_receipt, flt(per_billed) >= 100)
	return open_existing("Purchase Invoice", existing.name) if existing else None


def _invoice_of_receipt(purchase_receipt: str, fully_billed: bool) -> frappe._dict | None:
	"""Name and docstatus of an uncancelled invoice billing this receipt.

	A draft first while there is qty left to bill. After that a leftover draft can no longer
	be submitted, so a submitted invoice comes first.
	"""
	invoice = DocType("Purchase Invoice")
	row = DocType("Purchase Invoice Item")
	invoices = (
		frappe.qb.from_(invoice)
		.join(row)
		.on(row.parent == invoice.name)
		.select(invoice.name, invoice.docstatus)
		.where(
			(row.purchase_receipt == purchase_receipt) & (invoice.docstatus != 2) & (invoice.is_return == 0)
		)
		.orderby(invoice.docstatus, order=Order.desc if fully_billed else Order.asc)
		.orderby(invoice.creation, order=Order.desc)
		.limit(1)
	).run(as_dict=True)
	return invoices[0] if invoices else None


def stamp_asn_from_purchase_receipt(doc, method=None) -> None:
	"""Link the invoice to the ASN of the receipt it bills and fill the supplier invoice.

	Runs before_validate, not before_insert: receipt rows can be added to or swapped on a
	saved draft. A number someone typed is kept; the previous ASN's number is not.
	"""
	del method
	if cint(doc.get("is_return")):
		return
	receipts = {row.purchase_receipt for row in doc.get("items") or [] if row.get("purchase_receipt")}
	if not receipts:
		return
	asns = sorted(
		set(
			frappe.get_all(
				"Purchase Receipt",
				filters={"name": ["in", list(receipts)], "asn": ["is", "set"]},
				pluck="asn",
			)
		)
	)
	if len(asns) > 1:
		frappe.throw(
			_(
				"This Purchase Invoice bills receipts of ASNs {0}. Each ASN has its own supplier invoice, so make one Purchase Invoice per ASN."
			).format(", ".join(asns)),
			title=_("More Than One ASN"),
		)

	asn = asns[0] if asns else None
	if doc.asn and doc.asn != asn:
		if doc.bill_no == frappe.db.get_value("ASN", doc.asn, "supplier_invoice_no"):
			doc.bill_no = doc.bill_date = None
	doc.asn = asn
	if not asn:
		return

	invoice_no, invoice_date = frappe.db.get_value(
		"ASN", asn, ["supplier_invoice_no", "supplier_invoice_date"]
	)
	doc.bill_no = doc.bill_no or invoice_no
	if doc.bill_no == invoice_no:
		doc.bill_date = doc.bill_date or invoice_date


def on_purchase_invoice_before_submit(doc, method=None):
	"""Refuse an invoice for a fully booked ASN, or a stock row that takes qty an open ASN declares.

	Such a row receives goods the way a receipt with no ASN link does. A row billed against
	a Purchase Receipt is skipped: that receipt brought the goods in and was checked then.
	"""
	del method
	refuse_repeat_asn_booking(doc)
	if not cint(doc.get("update_stock")) or cint(doc.get("is_return")):
		return
	refuse_qty_declared_on_open_asns(
		[
			frappe._dict(
				idx=row.idx,
				purchase_order_item=row.po_detail,
				qty=flt(row.qty),
				rejected_qty=flt(row.get("rejected_qty")),
				stock_qty=row.get("stock_qty"),
				conversion_factor=row.get("conversion_factor"),
			)
			for row in doc.get("items") or []
			if row.get("po_detail") and not row.get("purchase_receipt")
		]
	)
