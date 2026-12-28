import frappe
from frappe import _
from frappe.desk.utils import slug
from frappe.query_builder import DocType
from frappe.utils import cint, flt, today

# Since #134 the first linked receipt leaves its ASN in one of these: the ASN is fully booked.
BOOKED_ASN_STATUSES = ("Received", "Closed")


def open_existing(doctype: str, name: str) -> dict:
	"""Scan result for a document that already exists, draft or submitted."""
	frappe.has_permission(doctype, "read", name, throw=True)
	if cint(frappe.db.get_value(doctype, name, "docstatus")):
		message = _("Existing {0} {1} opened").format(_(doctype), name)
	else:
		message = _("Existing draft {0} {1} opened").format(_(doctype), name)
	return {
		"doctype": doctype,
		"name": name,
		"url": f"/app/{slug(doctype)}/{name}",
		"message": message,
	}


def fiscal_year_for_date(date: str, company: str | None = None) -> str | None:
	"""The enabled Fiscal Year that covers ``date``, scoped to ``company`` when given.

	When several fiscal years overlap, the one with the latest ``year_start_date`` wins.
	"""
	candidates = frappe.get_all(
		"Fiscal Year",
		filters={
			"disabled": 0,
			"year_start_date": ("<=", date),
			"year_end_date": (">=", date),
		},
		fields=["name"],
		order_by="year_start_date desc",
		limit_page_length=0,
	)
	if not candidates:
		return None
	if not (company or "").strip():
		return candidates[0]["name"]
	if not frappe.db.table_exists("Fiscal Year Company"):
		return candidates[0]["name"]
	company = company.strip()
	for row in candidates:
		fy_name = row["name"]
		linked = frappe.get_all("Fiscal Year Company", filters={"parent": fy_name}, pluck="company")
		if not linked or company in linked:
			return fy_name
	return None


def apply_site_document_requirements(doc) -> None:
	"""Fill the fields sites mark mandatory on a document built from scratch.

	For documents no mapper fills (a Purchase Return): a site that made
	``custom_fiscal_year`` or the ``taxes`` table mandatory (Property Setter /
	Custom Field) would reject the server-side insert. Taxes are copied from the
	linked Purchase Order -- the PO is the source of truth for an item's tax
	setup. Mapped documents inherit taxes and need only ``fill_custom_fiscal_year``.
	No-op where the site requires neither.
	"""
	fill_custom_fiscal_year(doc)
	_fill_taxes_from_purchase_order(doc)


def _fill_taxes_from_purchase_order(doc) -> None:
	"""Copy the linked PO's taxes rows onto a document built from scratch.

	Whole rows are copied so row references and print-rate flags survive;
	``calculate_taxes_and_totals`` recomputes every computed amount on validate
	except ``Actual`` rows, which get this document's share of the PO amount (a
	return's negative qty makes that share negative).
	"""
	meta = getattr(doc, "meta", None)
	field = meta.get_field("taxes") if meta else None
	if not field or not field.reqd or doc.get("taxes"):
		return

	po_names = sorted(
		{row.get("purchase_order") for row in doc.get("items") or [] if row.get("purchase_order")}
	)
	if not po_names:
		return
	if len(po_names) > 1:
		frappe.throw(
			_("Cannot pick taxes for this {0}: its items come from several Purchase Orders ({1})").format(
				doc.doctype, ", ".join(po_names)
			)
		)

	po = frappe.get_doc("Purchase Order", po_names[0])
	if not po.taxes:
		frappe.throw(
			_("Purchase Order {0} has no taxes to copy, and this site requires taxes on {1}").format(
				po.name, doc.doctype
			)
		)

	doc_amount = sum(flt(row.get("qty")) * flt(row.get("rate")) for row in doc.get("items"))
	share = doc_amount / flt(po.total) if flt(po.total) else 0
	for tax in po.taxes:
		row = tax.as_dict(no_default_fields=True)
		if row.charge_type == "Actual":
			row.tax_amount = flt(row.tax_amount) * share
		doc.append("taxes", row)


def fill_custom_fiscal_year(doc) -> None:
	"""Satisfy a site's mandatory Fiscal Year on a document the scan chain builds.

	Sites mark a ``custom_fiscal_year`` Link mandatory on receipts and invoices.
	A desk form fills it for a desk user, but the scan chain builds these documents
	server-side, where no form ever runs, and the insert then dies on the missing
	mandatory field. Fill it from the document's own posting date. No-op where the
	doctype does not carry the field or does not require it. A value that names a
	Fiscal Year this site actually has is kept; one that does not (a field default
	left behind by a fiscal-year rollover) is replaced, so a stale default cannot
	break the scan chain.
	"""
	meta = getattr(doc, "meta", None)
	field = meta.get_field("custom_fiscal_year") if meta else None
	if not field or not field.reqd:
		return
	existing = (doc.get("custom_fiscal_year") or "").strip()
	if existing and frappe.db.exists("Fiscal Year", existing):
		return
	date = doc.get("posting_date") or doc.get("transaction_date") or today()
	fiscal_year = fiscal_year_for_date(date, company=doc.get("company"))
	if fiscal_year:
		doc.custom_fiscal_year = fiscal_year


def store_scan_code(doc, action: str) -> None:
	"""Store on ``doc`` the code that creates its successor; no image is saved.

	The registry row stays the source of truth that a code is valid. The field is a
	copy for printing, written straight to the database because the document is
	already submitted when the hook runs.
	"""
	from asn_module.qr_engine.scan_codes import resolve_scan_code

	# Gate Pass can be installed after this app with no migrate yet; a missing column
	# must not block the submit.
	if not frappe.get_meta(doc.doctype).has_field("scan_code"):
		return
	code = resolve_scan_code(action, doc.doctype, doc.name)
	doc.db_set("scan_code", code, update_modified=False)


def refuse_repeat_asn_booking(doc) -> None:
	"""Refuse submitting ``doc`` when another submitted document already fully booked its ASN.

	A receipt (Purchase Receipt, Subcontracting Receipt, a stock-updating Purchase Invoice)
	books the ASN's qty, and the first one leaves the ASN Received or Closed. A Purchase
	Invoice that only bills is refused once the ASN's receipt is fully billed by other
	submitted invoices. Cancelling that document frees the ASN again. A return is its own
	transaction and is never refused here. Neither is the Purchase Receipt made from a
	Subcontracting Receipt: the Subcontracting Receipt booked the Job ASN.
	"""
	asn = getattr(doc, "asn", None)
	if not asn or cint(getattr(doc, "is_return", 0)) or getattr(doc, "subcontracting_receipt", None):
		return
	doctype = getattr(doc, "doctype", None)
	# Locking read: two drafts submitted together are checked one after the other.
	status = frappe.db.get_value("ASN", asn, "status", for_update=True)
	if doctype == "Purchase Invoice" and not cint(getattr(doc, "update_stock", 0)):
		invoice = _invoice_billing_asn_in_full(asn)
		if invoice:
			frappe.throw(
				_(
					"ASN {0} is already fully invoiced on Purchase Invoice {1}. Cancel {1} to invoice it again."
				).format(asn, invoice)
			)
		return
	if status not in BOOKED_ASN_STATUSES:
		return
	booking_doctype = doctype if doctype == "Subcontracting Receipt" else "Purchase Receipt"
	receipt = frappe.db.get_value(booking_doctype, {"asn": asn, "docstatus": 1, "is_return": 0}, "name")
	frappe.throw(
		_("ASN {0} is already {1}, booked on {2}. Cancel that document to book the ASN again.").format(
			asn, _(status), f"{_(booking_doctype)} {receipt}" if receipt else _("another receipt")
		)
	)


def _invoice_billing_asn_in_full(asn: str) -> str | None:
	"""A submitted Purchase Invoice for ``asn`` once the ASN's receipt is fully billed, else None.

	Locking read, so it sees an invoice another request submitted while this one waited on the ASN.
	"""
	invoice = DocType("Purchase Invoice")
	receipt = DocType("Purchase Receipt")
	rows = (
		frappe.qb.from_(invoice)
		.join(receipt)
		.on(receipt.asn == invoice.asn)
		.select(invoice.name)
		.where(
			(invoice.asn == asn)
			& (invoice.docstatus == 1)
			& (invoice.is_return == 0)
			& (receipt.docstatus == 1)
			& (receipt.is_return == 0)
			& (receipt.per_billed >= 100)
		)
		.limit(1)
		.for_update()
	).run()
	return rows[0][0] if rows else None
