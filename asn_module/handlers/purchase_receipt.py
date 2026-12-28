import json
from types import SimpleNamespace

import frappe
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import Case
from frappe.query_builder.functions import IfNull, Sum
from frappe.utils import cint, escape_html, flt

from asn_module.handlers.gate_pass_create import _set_field, gate_pass_receive_qty
from asn_module.handlers.utils import (
	BOOKED_ASN_STATUSES,
	fill_custom_fiscal_year,
	open_existing,
	refuse_repeat_asn_booking,
	store_scan_code,
)
from asn_module.qr_engine.scan_codes import void_scan_codes
from asn_module.stock_cap.api import breaches_for_purchase_receipt
from asn_module.stock_cap.messages import throw_stock_cap_exceeded
from asn_module.stock_cap.precision import flt_qty

ASN_PURCHASE_RECEIPT_SCAN_ACTION = "create_purchase_receipt"
ASN_GATE_PASS_SCAN_ACTION = "create_gate_pass_from_asn"


def asn_dispatch_action_key() -> str:
	"""Label stamped on a submitted ASN's QR; handlers still read Gate Pass Mode at scan time."""
	if _gate_pass_mode_on():
		return ASN_GATE_PASS_SCAN_ACTION
	return ASN_PURCHASE_RECEIPT_SCAN_ACTION


def _load_submitted_asn_for_scan(source_name: str):
	# Row lock: a concurrent scan of this ASN waits here until the first commits its draft.
	# The draft lookups after it are locking reads too, so they see that draft.
	asn = frappe.get_doc("ASN", source_name, for_update=True)
	receipt_label = _("Subcontracting Receipt") if _is_job_asn(asn) else _("Purchase Receipt")
	if asn.docstatus != 1:
		frappe.throw(_("{0} can only be created from a submitted ASN").format(receipt_label))
	return asn


def _open_booked_receipt(asn) -> dict | None:
	"""Open the submitted receipt of a Received or Closed ASN, which takes no other. None for an open ASN."""
	if asn.status not in BOOKED_ASN_STATUSES:
		return None
	if _is_job_asn(asn):
		bookings = {"Subcontracting Receipt": {}}
	else:
		bookings = {"Purchase Receipt": {}, "Purchase Invoice": {"update_stock": 1}}
	for doctype, filters in bookings.items():
		name = frappe.db.get_value(
			doctype, {"asn": asn.name, "docstatus": 1, "is_return": 0, **filters}, "name", for_update=True
		)
		if name:
			return open_existing(doctype, name)
	frappe.throw(
		_("Cannot create {0} from ASN {1} with status {2}").format(
			_(next(iter(bookings))), asn.name, _(asn.status)
		)
	)


def create_gate_pass_from_asn(source_doctype: str, source_name: str, payload: dict) -> dict:
	"""Open or create a draft Gate Pass from a submitted ASN when Gate Pass Mode is on.

	When the mode is off, the same printed code follows the direct receipt path so a
	toggle after the ASN was submitted does not strand barcodes.
	"""
	del source_doctype, payload

	asn = _load_submitted_asn_for_scan(source_name)
	booked = _open_booked_receipt(asn)
	if booked:
		return booked
	if not _gate_pass_mode_on():
		return _create_receipt_from_asn(asn, source_name)
	return _open_gate_pass_from_asn(asn, source_name)


def _open_existing_draft_purchase_receipt_for_asn(asn_name: str) -> dict | None:
	existing_pr = frappe.db.get_value(
		"Purchase Receipt", {"asn": asn_name, "docstatus": 0}, "name", for_update=True
	)
	if not existing_pr:
		return None
	return {
		"doctype": "Purchase Receipt",
		"name": existing_pr,
		"url": f"/app/purchase-receipt/{existing_pr}",
		"message": _("Existing draft Purchase Receipt {0} opened").format(existing_pr),
	}


def _open_gate_pass_from_asn(asn, source_name: str) -> dict:
	if _is_job_asn(asn):
		return _open_or_create_job_gate_pass(asn)

	existing = _open_existing_draft_purchase_receipt_for_asn(source_name)
	if existing:
		return existing

	return _open_or_create_material_gate_pass(asn)


def _create_receipt_from_asn(asn, source_name: str) -> dict:
	if _is_job_asn(asn):
		return _open_or_create_subcontracting_receipt(asn)

	existing = _open_existing_draft_purchase_receipt_for_asn(source_name)
	if existing:
		return existing

	purchase_order, purchase_order_items = _get_single_purchase_order(asn)
	pr = make_purchase_receipt(purchase_order, args={"filtered_children": purchase_order_items})
	_apply_asn_fields(pr, asn)
	# Site-only field: only Material ASNs reach here (Job ASNs become Subcontracting Receipts).
	_set_field(pr, "custom_purchase_receipt_type", "Material")
	fill_custom_fiscal_year(pr)

	pr.insert()

	return {
		"doctype": "Purchase Receipt",
		"name": pr.name,
		"url": f"/app/purchase-receipt/{pr.name}",
		"message": _("Purchase Receipt {0} created from ASN {1}").format(pr.name, source_name),
	}


def _po_conversion_factors(po_item_names: list[str]) -> dict[str, float]:
	names = [name for name in po_item_names if name]
	if not names:
		return {}
	rows = frappe.get_all(
		"Purchase Order Item",
		filters={"name": ["in", names]},
		fields=["name", "conversion_factor"],
		limit_page_length=0,
	)
	return {row.name: flt(row.conversion_factor) for row in rows}


def _delivered_purchase_qty(row, po_factor: float | None) -> float:
	"""Quantity this receipt row delivers, in the Purchase Order line's UOM.

	``ASN Item.qty`` and ``received_qty`` are both in that UOM. A receipt can use a
	different UOM, so ``qty + rejected_qty`` is only right when the units already match.
	When the row carries ``stock_qty`` and a Purchase Order Item, convert stock units
	back through the PO conversion factor. Rows without those fields keep the historical
	``qty + rejected_qty`` sum.
	"""
	rejected = flt(getattr(row, "rejected_qty", 0))
	stock_qty = getattr(row, "stock_qty", None)
	po_item = getattr(row, "purchase_order_item", None)
	if stock_qty is not None and po_item:
		factor = flt(po_factor)
		if factor <= 0:
			factor = 1.0
		receipt_factor = flt(getattr(row, "conversion_factor", 0))
		if receipt_factor <= 0:
			receipt_factor = 1.0
		return (flt(stock_qty) + rejected * receipt_factor) / factor
	return flt(getattr(row, "qty", 0)) + rejected


def _add_received_qty(asn_item_name: str, delta: float) -> None:
	delta = flt_qty(delta)
	if not delta:
		return
	asn_item = frappe.qb.DocType("ASN Item")
	new_qty = IfNull(asn_item.received_qty, 0) + delta
	(
		frappe.qb.update(asn_item)
		.set(asn_item.received_qty, Case().when(new_qty < 0, 0).else_(new_qty))  # GREATEST(new_qty, 0)
		.where(asn_item.name == asn_item_name)
	).run()


def _lines_with_delivered_qty(doc) -> list[tuple]:
	"""Receipt rows paired with the purchase-UOM quantity each one delivers."""
	items = getattr(doc, "items", None) or []
	factors = _po_conversion_factors([getattr(row, "purchase_order_item", None) for row in items])
	return [
		(row, _delivered_purchase_qty(row, factors.get(getattr(row, "purchase_order_item", None))))
		for row in items
	]


def _record_linked_received_qty(doc, sign: int) -> bool:
	"""Apply delivered qty for mapped rows; return whether any quantity was written.

	Cancel refreshes the ASN only when a quantity changed.
	"""
	mapping = json.loads(getattr(doc, "asn_items", None) or "{}")
	received_qty_by_asn_item: dict[str, float] = {}
	for pr_item, delivered in _lines_with_delivered_qty(doc):
		asn_item_name = (mapping.get(pr_item.name) or {}).get("asn_item_name")
		if not asn_item_name:
			continue
		if delivered:
			received_qty_by_asn_item[asn_item_name] = (
				received_qty_by_asn_item.get(asn_item_name, 0.0) + delivered
			)

	for asn_item_name, qty in received_qty_by_asn_item.items():
		_add_received_qty(asn_item_name, sign * qty)

	return bool(received_qty_by_asn_item)


def refuse_qty_declared_on_open_asns(items: list) -> None:
	"""Refuse receipt rows with no ASN link that take quantity an open ASN still declares.

	Such a row may receive at most its PO line's Remaining Qty as it stood before this
	document: the part no open ASN covers, within the over-receipt allowance. Past that the
	goods overlap a shipment in transit, so they must be received by scanning that ASN. An
	excess no ASN covers is left to ERPNext's own over-receipt check.
	"""
	delivered_by_po_item: dict[str, float] = {}
	row_idxs_by_po_item: dict[str, list[str]] = {}
	for row, delivered in _lines_with_delivered_qty(SimpleNamespace(items=items)):
		po_item = getattr(row, "purchase_order_item", None)
		if not po_item:
			continue
		delivered_by_po_item[po_item] = delivered_by_po_item.get(po_item, 0.0) + delivered
		row_idxs_by_po_item.setdefault(po_item, []).append(str(row.idx))
	if not delivered_by_po_item:
		return

	# Imported here: asn.py imports this module.
	from asn_module.asn_module.doctype.asn.asn import remaining_qty_by_purchase_order_item

	po_lines = {
		line.name: line
		for line in frappe.get_all(
			"Purchase Order Item",
			filters={"name": ["in", list(delivered_by_po_item)]},
			fields=["name", "parent", "idx", "item_code", "qty"],
		)
	}
	remaining_by_po_item = remaining_qty_by_purchase_order_item(
		{name: flt(line.qty) for name, line in po_lines.items()}
	)
	excess_by_po_item = {}
	for po_item, delivered in delivered_by_po_item.items():
		remaining = remaining_by_po_item.get(po_item)
		# None is a unit-price line with no cap: it has no ceiling to exceed.
		if remaining is None:
			continue
		excess = flt_qty(delivered - flt(remaining))
		if excess > 0:
			excess_by_po_item[po_item] = excess
	if not excess_by_po_item:
		return

	messages = []
	for po_item, asns in _unreceived_qty_on_open_asns(list(excess_by_po_item)).items():
		line = po_lines[po_item]
		declared = flt_qty(min(excess_by_po_item[po_item], sum(qty for _asn, qty in asns)))
		asn_names = ", ".join(asn for asn, _qty in asns)
		messages.append(
			_(
				"Row {0}: {1} of {2} on {3} row {4} is already declared on {5}; receive it by scanning {5}"
			).format(
				", ".join(row_idxs_by_po_item[po_item]),
				declared,
				line.item_code,
				line.parent,
				line.idx,
				asn_names,
			)
		)
	if messages:
		frappe.throw("<br>".join(messages), title=_("Quantity Declared on an Open ASN"))


def _unreceived_qty_on_open_asns(po_items: list[str]) -> dict[str, list[tuple[str, float]]]:
	"""Unreceived Shipped Qty per ASN for each PO Item, on the ASNs Remaining Qty holds back."""
	asn_item = frappe.qb.DocType("ASN Item")
	asn = frappe.qb.DocType("ASN")
	received = IfNull(asn_item.received_qty, 0)
	rows = (
		frappe.qb.from_(asn_item)
		.inner_join(asn)
		.on(asn.name == asn_item.parent)
		.select(asn_item.purchase_order_item, asn.name.as_("asn"), Sum(asn_item.qty - received).as_("qty"))
		.where(asn_item.purchase_order_item.isin(po_items))
		.where(asn.docstatus != 2)
		.where(asn.status != "Closed")
		.where(asn_item.qty > received)
		.groupby(asn_item.purchase_order_item, asn.name)
		.orderby(asn.name)
	).run(as_dict=True)
	by_po_item: dict[str, list[tuple[str, float]]] = {}
	for row in rows:
		by_po_item.setdefault(row.purchase_order_item, []).append((row.asn, flt(row.qty)))
	return by_po_item


def on_purchase_receipt_cancel(doc, method=None):
	"""Void the receipt's invoice scan code and put delivered quantity back when it is cancelled.

	Submit adds to ``ASN Item.received_qty`` and marks the ASN Received or Closed, which drops
	it out of in-transit. Cancel reverses the stock ledger and must reverse that too.
	A return is a separate transaction: the quantity that arrived stays received, so
	cancelling the return does not change it either. A receipt with no ASN link never
	touched an ASN, so cancelling it leaves every ASN as it is.
	"""
	del method
	void_scan_codes("create_purchase_invoice", "Purchase Receipt", doc.name)
	if getattr(doc, "is_return", 0) or not getattr(doc, "asn", None):
		return
	if _record_linked_received_qty(doc, sign=-1) and frappe.db.exists("ASN", doc.asn):
		frappe.get_doc("ASN", doc.asn).update_receipt_status()


def on_purchase_receipt_before_submit(doc, method=None):
	"""Block a receipt that would carry an item above its branch maximum.

	Runs before_submit so no stock ledger entry is written before the block. The Purchase
	Order Items this receipt is itself receiving are excluded from the in-transit figure
	inside breaches_for_purchase_receipt when this receipt is linked to an ASN.

	A receipt with no ASN link may only take quantity no open ASN declares, and one with a
	link may not book an ASN another receipt already booked.
	"""
	refuse_repeat_asn_booking(doc)
	_pair_unmapped_rows(doc)
	if not getattr(doc, "asn", None) and not getattr(doc, "is_return", 0):
		refuse_qty_declared_on_open_asns(doc.items)
	breaches = breaches_for_purchase_receipt(doc)
	if not breaches:
		return

	throw_stock_cap_exceeded(breaches)


def _pair_unmapped_rows(doc, order_line_field: str = "purchase_order_item") -> None:
	"""Map receipt rows the ASN map does not know to ASN lines with room on the same order line.

	``order_line_field`` names the order line on both the receipt row and the ASN line:
	the Purchase Order Item, or the Subcontracting Order Item on a Subcontracting Receipt.

	The map is keyed by row name. Amend gives every row a new name (the desk still copies the
	old map), and so does deleting and re-adding a row on a draft. Unpaired, submit records
	nothing and the ASN stays in transit with the stock already on hand. Keys for rows no
	longer on the receipt are dropped.

	A line's room is its qty less what this receipt's rows already deliver on it: by now
	refuse_repeat_asn_booking has refused an ASN another receipt booked, so no line holds
	received qty. A row whose order line has no room left (one added to the receipt) is refused.
	"""
	if not getattr(doc, "asn", None) or getattr(doc, "is_return", 0):
		return
	# Its Subcontracting Receipt already recorded the qty on the Job ASN.
	if getattr(doc, "subcontracting_receipt", None):
		return
	row_names = {row.name for row in doc.items}
	mapping = {
		name: entry
		for name, entry in json.loads(getattr(doc, "asn_items", None) or "{}").items()
		if name in row_names
	}
	if all(row.name in mapping for row in doc.items):
		return

	lines_by_po_item: dict[str, list] = {}
	for asn_item in frappe.get_all(
		"ASN Item",
		filters={"parent": doc.asn, "parenttype": "ASN"},
		fields=["name", order_line_field, "qty"],
		order_by="idx asc",
	):
		lines_by_po_item.setdefault(getattr(asn_item, order_line_field), []).append(asn_item)

	delivered_by_line: dict[str, float] = {}
	unmapped = []
	for row, delivered in _lines_with_delivered_qty(doc):
		if row.name not in mapping:
			unmapped.append((row, delivered))
			continue
		line_name = mapping[row.name].get("asn_item_name")
		delivered_by_line[line_name] = delivered_by_line.get(line_name, 0.0) + delivered

	def room(line) -> float:
		return flt_qty(flt(line.qty) - delivered_by_line.get(line.name, 0.0))

	for row, delivered in unmapped:
		lines = lines_by_po_item.get(getattr(row, order_line_field, None))
		if not lines:
			continue
		# A line no row of this receipt holds has room; sharing a line with room is fine, since
		# linked recording sums every row mapped to it.
		# shortcut: a split line the receipt left out can still be picked; read the amended_from map
		# if amended receipts start landing on the wrong line.
		asn_item = min(lines, key=lambda line: (room(line) <= 0, line.name in delivered_by_line))
		if room(asn_item) <= 0:
			frappe.throw(
				_(
					"Row {0}: ASN {1} has no qty left for {2}, so the row's {3} would be received over what was shipped. Remove row {0}."
				).format(row.idx, doc.asn, row.item_code, flt(row.qty))
			)
		delivered_by_line[asn_item.name] = delivered_by_line.get(asn_item.name, 0.0) + delivered
		mapping[row.name] = {"asn_item_name": asn_item.name, "original_qty": asn_item.qty}
	doc.asn_items = json.dumps(mapping)


def _gate_pass_mode_on() -> bool:
	if not frappe.db.exists("DocType", "ASN Settings"):
		return False
	return cint(frappe.db.get_single_value("ASN Settings", "gate_pass_mode")) == 1


def _set_if_present(doc, fieldname: str, value) -> None:
	if value is None or not doc.meta.has_field(fieldname):
		return
	doc.set(fieldname, value)


def _set_asn_invoice_on_gate_pass(gate_pass, asn) -> None:
	"""Map ASN supplier invoice onto Gate Pass invoice and challan fields when present."""
	_set_if_present(gate_pass, "invoice_number", asn.supplier_invoice_no)
	_set_if_present(gate_pass, "invoice_date", asn.supplier_invoice_date)
	_set_if_present(gate_pass, "challan_number", asn.supplier_invoice_no)
	_set_if_present(gate_pass, "challan_date", asn.supplier_invoice_date)


def _open_or_create_material_gate_pass(asn) -> dict:
	"""Save a draft Gate Pass for a Material ASN and open it.

	A non-cancelled Gate Pass for this ASN is reopened. A cancelled one is ignored.
	"""
	existing = _reopen_uncancelled_gate_pass(asn)
	if existing:
		return existing

	purchase_order_name, _purchase_order_items = _get_single_purchase_order(asn)
	purchase_order = frappe.get_doc("Purchase Order", purchase_order_name)
	order_lines = {row.name: row for row in purchase_order.items}

	gate_pass = frappe.new_doc("Gate Pass")
	_set_if_present(gate_pass, "entry_type", "Gate In")
	_set_if_present(gate_pass, "gate_pass_type", "Material")
	_set_if_present(gate_pass, "document_reference", "Purchase Order")
	_set_if_present(gate_pass, "reference_number", purchase_order.name)
	_set_if_present(gate_pass, "company", purchase_order.company)
	_set_if_present(gate_pass, "supplier", asn.supplier)
	_set_if_present(gate_pass, "vehicle_number", asn.vehicle_number)
	_set_asn_invoice_on_gate_pass(gate_pass, asn)
	_set_if_present(gate_pass, "asn", asn.name)

	for asn_item in asn.items:
		order_line = order_lines.get(asn_item.purchase_order_item)
		row = {
			"item_code": asn_item.item_code,
			"uom": asn_item.uom,
			"rate": asn_item.rate,
			"purchase_order_item": asn_item.purchase_order_item,
			"receive_qty": flt(asn_item.qty),
			"asn_item": asn_item.name,
		}
		if order_line:
			row["qty"] = flt(order_line.qty)
			row["pending_qty"] = flt(order_line.qty) - flt(order_line.received_qty)
		gate_pass.append("items", row)

	gate_pass.insert()

	return {
		"doctype": "Gate Pass",
		"name": gate_pass.name,
		"url": f"/app/gate-pass/{gate_pass.name}",
		"message": _("Gate Pass {0} created from ASN {1}").format(gate_pass.name, asn.name),
	}


def _open_or_create_job_gate_pass(asn) -> dict:
	"""Save a draft Gate In of type Job for one Subcontracting Order and open it.

	Arriving qty on each line is the Shipped Qty. A cancelled Gate Pass is ignored.
	"""
	existing = _reopen_uncancelled_gate_pass(asn)
	if existing:
		return existing

	order_name = next(row.subcontracting_order for row in asn.items if row.subcontracting_order)
	order = frappe.get_doc("Subcontracting Order", order_name)
	order_lines = {row.name: row for row in order.items}

	gate_pass = frappe.new_doc("Gate Pass")
	_set_if_present(gate_pass, "entry_type", "Gate In")
	_set_if_present(gate_pass, "gate_pass_type", "Job")
	_set_if_present(gate_pass, "document_reference", "Subcontracting Order")
	_set_if_present(gate_pass, "reference_number", order.name)
	_set_if_present(gate_pass, "company", order.company)
	_set_if_present(gate_pass, "supplier", asn.supplier)
	_set_if_present(gate_pass, "vehicle_number", asn.vehicle_number)
	_set_asn_invoice_on_gate_pass(gate_pass, asn)
	_set_if_present(gate_pass, "asn", asn.name)

	table_field, child_fields = _job_line_table(gate_pass)
	if table_field:
		for asn_item in asn.items:
			if not asn_item.subcontracting_order_item:
				continue
			order_line = order_lines.get(asn_item.subcontracting_order_item)
			row = {}
			if "item_code" in child_fields:
				row["item_code"] = asn_item.item_code
			if "subcontracting_order_item" in child_fields:
				row["subcontracting_order_item"] = asn_item.subcontracting_order_item
			if "qty" in child_fields:
				row["qty"] = flt(asn_item.qty)
			if order_line and "pending_qty" in child_fields:
				row["pending_qty"] = flt(order_line.qty) - flt(getattr(order_line, "received_qty", 0))
			gate_pass.append(table_field, row)

	gate_pass.insert(ignore_mandatory=True)

	return {
		"doctype": "Gate Pass",
		"name": gate_pass.name,
		"url": f"/app/gate-pass/{gate_pass.name}",
		"message": _("Gate Pass {0} created from ASN {1}").format(gate_pass.name, asn.name),
	}


def _reopen_uncancelled_gate_pass(asn) -> dict | None:
	if not frappe.db.exists("DocType", "Gate Pass"):
		frappe.throw(_("Gate Pass is not set up on this site."))
	# The field is added at migrate; Gate Pass installed after this app needs another migrate.
	if not frappe.get_meta("Gate Pass").has_field("asn"):
		frappe.throw(_("Gate Pass has no ASN field on this site. Run bench migrate."))

	name = frappe.db.get_value(
		"Gate Pass",
		{"asn": asn.name, "docstatus": ["!=", 2]},
		"name",
		order_by="modified desc",
		for_update=True,
	)
	if not name:
		return None
	return {
		"doctype": "Gate Pass",
		"name": name,
		"url": f"/app/gate-pass/{name}",
		"message": _("Existing Gate Pass {0} opened").format(name),
	}


def _job_line_table(gate_pass) -> tuple[str | None, set[str]]:
	"""The child table that holds a Job Gate Pass's lines.

	Staging keeps job lines on ``item``. A site that only has ``items`` still
	receives the lines when that table can name a Subcontracting Order line.
	"""
	for fieldname in ("item", "items"):
		field = gate_pass.meta.get_field(fieldname)
		if not field or field.fieldtype != "Table":
			continue
		child_fields = {df.fieldname for df in frappe.get_meta(field.options).fields}
		if fieldname == "item" or "subcontracting_order_item" in child_fields:
			return fieldname, child_fields
	return None, set()


GATE_PASS_RECEIPT_ACTION = "create_receipt_from_gate_pass"


def create_receipt_from_gate_pass(gate_pass_name: str) -> dict:
	"""Open the draft receipt for a submitted Gate Pass.

	A Material Gate In becomes a Purchase Receipt that still carries the ASN.
	A Job Gate In becomes a Subcontracting Receipt linked to the ASN.
	The same roles as the ASN and Subcontracting Order scan actions may call this.
	"""
	frappe.only_for(("Stock User", "Stock Manager"))
	gate_pass = frappe.get_doc("Gate Pass", gate_pass_name)
	frappe.has_permission("Gate Pass", "read", gate_pass, throw=True)
	if cint(gate_pass.docstatus) != 1:
		frappe.throw(_("Submit the Gate Pass before creating a receipt."))
	if not (getattr(gate_pass, "asn", None) or "").strip():
		frappe.throw(_("Gate Pass {0} is not linked to an ASN").format(gate_pass.name))

	if _is_job_gate_pass(gate_pass):
		return _create_subcontracting_receipt_from_gate_pass(gate_pass)
	return _create_purchase_receipt_from_gate_pass(gate_pass)


def create_receipt_from_gate_pass_scan(source_doctype: str, source_name: str, payload: dict) -> dict:
	"""Dispatch adapter: scan the Gate Pass's own code to open its receipt.

	The gate scans the ASN barcode to raise the draft Gate Pass; this action
	is the next link, run from the code stored on the Gate Pass on submit.
	"""
	del source_doctype, payload
	return create_receipt_from_gate_pass(source_name)


def on_gate_pass_submit(doc, method=None):
	"""Store the receipt scan code on a Gate Pass when it is submitted.

	Only a Gate Pass linked to an ASN gets a code: the receipt action refuses
	the others, so their codes would never dispatch. Drafts carry no code; the
	code is stored when the pass is submitted and drawn on the printed pass.
	"""
	del method
	if not (getattr(doc, "asn", None) or "").strip():
		return
	store_scan_code(doc, GATE_PASS_RECEIPT_ACTION)


def refuse_gate_pass_that_differs_from_asn(doc, method=None) -> None:
	"""Refuse to submit a Gate Pass whose lines or quantities are not exactly its ASN's.

	A Material row names its ASN line in ``asn_item``; a Job row names the Subcontracting
	Order line, which an ASN carries once.
	"""
	del method
	if not doc.get("asn"):
		return
	asn_lines = {
		line.subcontracting_order_item or line.name: line
		for line in frappe.get_all(
			"ASN Item",
			filters={"parent": doc.asn, "parenttype": "ASN"},
			fields=["name", "idx", "item_code", "qty", "subcontracting_order_item"],
			order_by="idx",
		)
	}
	problems = []
	for row in (doc.get("items") or []) + (doc.get("item") or []):
		order_line = row.get("subcontracting_order_item")
		asn_line = asn_lines.pop(order_line or row.get("asn_item"), None)
		if not asn_line:
			problems.append(
				_("Row {0}: {1} is not on the ASN, or repeats a row above. Remove it.").format(
					row.idx, row.item_code
				)
			)
			continue
		qty = flt(row.qty) if order_line else gate_pass_receive_qty(row)
		if flt_qty(qty - flt(asn_line.qty)):
			problems.append(
				_("Row {0}: {1} has qty {2}, the ASN has {3}.").format(
					row.idx, row.item_code, qty, flt(asn_line.qty)
				)
			)
	for asn_line in asn_lines.values():
		problems.append(
			_("ASN row {0}: {1}, qty {2}, is missing.").format(
				asn_line.idx, asn_line.item_code, flt(asn_line.qty)
			)
		)
	if asn_lines:
		# ``asn_item`` is read-only, so a deleted row cannot be added back by hand.
		problems.append(_("To bring a missing line back, delete this Gate Pass and scan the ASN again."))
	if problems:
		frappe.throw(
			"<br>".join([_("This Gate Pass must match ASN {0}.").format(doc.asn), *problems]),
			title=_("Gate Pass Differs From Its ASN"),
		)


def on_gate_pass_cancel(doc, method=None):
	"""Void the Gate Pass's scan code so a cancelled pass cannot be scanned."""
	del method
	void_scan_codes(GATE_PASS_RECEIPT_ACTION, "Gate Pass", doc.name)


def find_receipt_from_gate_pass(gate_pass_name: str) -> dict | None:
	"""The uncancelled receipt of this Gate Pass's ASN, a submitted one first."""
	gate_pass = frappe.get_doc("Gate Pass", gate_pass_name)
	if not gate_pass.asn:
		return None
	doctype = "Subcontracting Receipt" if _is_job_gate_pass(gate_pass) else "Purchase Receipt"
	name = frappe.db.get_value(
		doctype,
		{"asn": gate_pass.asn, "docstatus": ["!=", 2], "is_return": 0},
		"name",
		order_by="docstatus desc",
	)
	return open_existing(doctype, name) if name else None


def _is_job_gate_pass(gate_pass) -> bool:
	if (getattr(gate_pass, "gate_pass_type", None) or "") == "Job":
		return True
	return (getattr(gate_pass, "document_reference", None) or "") == "Subcontracting Order"


def _create_purchase_receipt_from_gate_pass(gate_pass) -> dict:
	# A Received or Closed ASN takes no further receipt, whichever path filled it.
	asn = _load_submitted_asn_for_scan(gate_pass.asn)
	existing = _open_booked_receipt(asn) or _existing_purchase_receipt(gate_pass.asn, gate_pass.name)
	if existing:
		return existing

	from asn_module.handlers.gate_pass_create import map_purchase_receipt_draft_from_gate_pass

	pr = map_purchase_receipt_draft_from_gate_pass(gate_pass)
	_apply_asn_fields(pr, asn, gate_pass=gate_pass)
	fill_custom_fiscal_year(pr)
	pr.insert()

	return {
		"doctype": "Purchase Receipt",
		"name": pr.name,
		"url": f"/app/purchase-receipt/{pr.name}",
		"message": _("Purchase Receipt {0} created from Gate Pass {1}").format(pr.name, gate_pass.name),
	}


def _create_subcontracting_receipt_from_gate_pass(gate_pass) -> dict:
	# A Received or Closed ASN takes no further receipt, whichever path filled it.
	asn = _load_submitted_asn_for_scan(gate_pass.asn)
	booked = _open_booked_receipt(asn)
	if booked:
		return booked
	# The receipt holds the Shipped Qty, which a submitted Gate Pass matches. Its qty is left alone,
	# so a shortage stores saved on a reopened draft is kept.
	result = _open_or_create_subcontracting_receipt(asn)
	receipt = frappe.get_doc("Subcontracting Receipt", result["name"])
	if _apply_gate_pass_refs_to_subcontracting_receipt(receipt, gate_pass):
		receipt.save()
	return result


def _existing_purchase_receipt(asn_name: str, gate_pass_name: str) -> dict | None:
	"""Open the receipt already created for this ASN or Gate Pass.

	A submitted receipt that already names the Gate Pass is opened too, so a scan
	cannot add a second draft that would receive the same stock again.
	"""
	draft_name = frappe.db.get_value("Purchase Receipt", {"asn": asn_name, "docstatus": 0}, "name")
	if not draft_name and frappe.get_meta("Purchase Receipt").has_field("custom_gate_pass_reference"):
		linked = frappe.db.get_value(
			"Purchase Receipt",
			{"custom_gate_pass_reference": gate_pass_name, "docstatus": ["!=", 2], "is_return": 0},
			["name", "docstatus"],
			as_dict=True,
		)
		if linked and cint(linked.docstatus) == 0:
			draft_name = linked.name
		elif linked:
			return open_existing("Purchase Receipt", linked.name)
	if not draft_name:
		return None
	return {
		"doctype": "Purchase Receipt",
		"name": draft_name,
		"url": f"/app/purchase-receipt/{draft_name}",
		"message": _("Existing draft Purchase Receipt {0} opened").format(draft_name),
	}


def _apply_gate_pass_refs_to_subcontracting_receipt(receipt, gate_pass) -> bool:
	"""Copy the Gate Pass link, invoice and challan onto the receipt, where the site has the fields.

	The Gate Pass is the source of truth, so a reopened draft takes its values over.
	"""
	values = {
		"custom_gate_pass_reference": gate_pass.name,
		"custom_invoice_number": getattr(gate_pass, "invoice_number", None),
		"custom_invoice_date": getattr(gate_pass, "invoice_date", None),
		"custom_challan_number": getattr(gate_pass, "challan_number", None),
		"custom_challan_date": getattr(gate_pass, "challan_date", None),
	}
	changed = False
	for fieldname, value in values.items():
		if value and receipt.meta.has_field(fieldname) and receipt.get(fieldname) != value:
			receipt.set(fieldname, value)
			changed = True
	return changed


def stamp_receipt_built_by_gate_pass(doc, method=None) -> None:
	"""Stamp the ASN onto a receipt the Gate Pass Create action has already mapped.

	Create sets ``custom_gate_pass_reference`` before insert. This runs then, so the
	stores button keeps the ASN, supplier invoice, lorry receipt, batch, and serial.
	"""
	del method
	if getattr(doc, "asn", None):
		return
	gate_pass_name = doc.get("custom_gate_pass_reference")
	if not gate_pass_name or not frappe.db.exists("DocType", "Gate Pass"):
		return
	if not frappe.db.has_column("Gate Pass", "asn"):
		return
	asn_name = frappe.db.get_value("Gate Pass", gate_pass_name, "asn")
	if not asn_name:
		return
	asn = frappe.get_doc("ASN", asn_name)
	if doc.doctype == "Purchase Receipt":
		# Create on the Gate Pass already mapped each row's qty, and stores may have lowered it
		# before this first save. Keep it. The ASN supplies the link, invoice, batch, and serial.
		_apply_asn_fields(doc, asn, gate_pass=frappe.get_doc("Gate Pass", gate_pass_name))
		return
	doc.meta = frappe.get_meta(doc.doctype)
	if not doc.meta.has_field("asn"):
		return
	doc.asn = asn_name


def _is_job_asn(asn) -> bool:
	for row in getattr(asn, "items", None) or []:
		if (getattr(row, "subcontracting_order", None) or "").strip():
			return True
	return False


def _open_or_create_subcontracting_receipt(asn) -> dict:
	"""Draft Subcontracting Receipt for a Job ASN. Finished-good qty is the Shipped Qty.

	Used when Gate Pass Mode is off, and when Create runs on a submitted Job Gate Pass.
	A later call opens the same draft.
	"""
	existing = frappe.db.get_value(
		"Subcontracting Receipt",
		{"asn": asn.name, "docstatus": 0},
		"name",
		for_update=True,
	)
	if existing:
		return {
			"doctype": "Subcontracting Receipt",
			"name": existing,
			"url": f"/app/subcontracting-receipt/{existing}",
			"message": _("Existing draft Subcontracting Receipt {0} opened").format(existing),
		}

	order_name = next(row.subcontracting_order for row in asn.items if row.subcontracting_order)
	mapped_items = [
		{"name": row.subcontracting_order_item, "qty": flt(row.qty)}
		for row in asn.items
		if row.subcontracting_order_item
	]
	from erpnext.subcontracting.doctype.subcontracting_order.subcontracting_order import (
		make_subcontracting_receipt,
	)

	previous_args = getattr(frappe.flags, "args", None)
	frappe.flags.args = frappe._dict(items=mapped_items)
	try:
		receipt = make_subcontracting_receipt(order_name)
	finally:
		frappe.flags.args = previous_args

	_apply_shipped_qty_to_subcontracting_receipt(receipt, asn)
	receipt.asn = asn.name
	# ASN owns supplier-facing invoice/transport references, as on the Purchase Receipt.
	# india_compliance makes supplier_delivery_note mandatory on the desk form for GST companies.
	receipt.supplier_delivery_note = asn.supplier_invoice_no
	receipt.transporter_name = asn.transporter_name
	receipt.lr_no = asn.lr_no
	receipt.lr_date = asn.lr_date
	fill_custom_fiscal_year(receipt)
	receipt.insert()

	return {
		"doctype": "Subcontracting Receipt",
		"name": receipt.name,
		"url": f"/app/subcontracting-receipt/{receipt.name}",
		"message": _("Subcontracting Receipt {0} created from ASN {1}").format(receipt.name, asn.name),
	}


def _apply_shipped_qty_to_subcontracting_receipt(receipt, asn) -> None:
	"""Put the Shipped Qty on each row and drop the rows the ASN does not name.

	ERPNext v15's mapper ignores the line filter and maps every open order line.
	"""
	pending: dict[str, list] = {}
	for row in asn.items:
		if not row.subcontracting_order_item:
			continue
		pending.setdefault(row.subcontracting_order_item, []).append(row)

	asn_item_pairs = []
	for receipt_item in list(receipt.items):
		matches = pending.get(receipt_item.subcontracting_order_item) or []
		asn_item = matches.pop(0) if matches else None
		if not asn_item:
			receipt.remove(receipt_item)
			continue
		receipt_item.qty = flt(asn_item.qty)
		receipt_item.received_qty = flt(asn_item.qty)
		# Shipped Qty is the finished-good quantity on the receipt. ERPNext may already
		# have split a process-loss percentage out of the mapped qty; that split would
		# no longer match the quantity the supplier shipped.
		if hasattr(receipt_item, "process_loss_qty"):
			receipt_item.process_loss_qty = 0
		receipt_item.amount = flt(receipt_item.qty) * flt(receipt_item.rate)
		asn_item_pairs.append((receipt_item, asn_item))

	# stamp_asn_item_mapping stores these once insert has named the rows.
	receipt._asn_item_pairs = asn_item_pairs


def _get_single_purchase_order(asn) -> tuple[str, list[str]]:
	purchase_orders = {asn_item.purchase_order for asn_item in asn.items if asn_item.purchase_order}
	if not purchase_orders:
		frappe.throw(_("ASN {0} must reference a Purchase Order").format(asn.name))
	if len(purchase_orders) > 1:
		frappe.throw(_("ASN {0} can reference only one Purchase Order").format(asn.name))

	purchase_order_items = _unique(
		[asn_item.purchase_order_item for asn_item in asn.items if asn_item.purchase_order_item]
	)
	if not purchase_order_items:
		frappe.throw(_("ASN {0} must reference Purchase Order Items").format(asn.name))

	return purchase_orders.pop(), purchase_order_items


def _unique(values: list[str]) -> list[str]:
	return list(dict.fromkeys(values))


def batch_key(batch_no: str | None) -> str:
	# casefold: Batch names are case-insensitive in the database.
	return (batch_no or "").strip().casefold()


def _ensure_batches(asn: Document, asn_items: list[Document]) -> dict[str, str]:
	"""Create the Batches these ASN Lines declare that do not exist yet; return names by batch key."""
	batch_lines = [row for row in asn_items if batch_key(row.batch_no)]
	if not batch_lines:
		return {}

	batches = {
		batch_key(batch.name): batch
		for batch in frappe.get_all(
			"Batch",
			filters={"name": ["in", [row.batch_no.strip() for row in batch_lines]]},
			fields=["name", "item"],
		)
	}
	missing = []
	# Check every line before creating any Batch.
	for row in batch_lines:
		key = batch_key(row.batch_no)
		if key not in batches:
			batches[key] = frappe._dict(name=row.batch_no.strip(), item=row.item_code)
			missing.append(batches[key])
		elif batches[key].item != row.item_code:
			frappe.throw(
				_("ASN {0} Row {1}: Batch {2} belongs to Item {3}, not Item {4}.").format(
					asn.name,
					row.idx,
					escape_html(batches[key].name),
					escape_html(batches[key].item),
					escape_html(row.item_code),
				),
				title=_("Batch Belongs to Another Item"),
			)

	for batch in missing:
		# System-side record, as in ERPNext's make_batch: the receipt's user may lack Batch permissions.
		frappe.get_doc(
			{"doctype": "Batch", "batch_id": batch.name, "item": batch.item, "supplier": asn.supplier}
		).insert(ignore_permissions=True)
	return {key: batch.name for key, batch in batches.items()}


def _apply_asn_fields(pr, asn, *, gate_pass=None) -> None:
	"""Stamp the ASN onto a receipt and create the Batches it declares.

	With a Gate Pass, keep the qty already on the receipt's rows.
	"""
	pr.supplier = asn.supplier
	if not getattr(pr, "supplier_name", None):
		pr.supplier_name = getattr(asn, "supplier_name", None) or asn.supplier
	pr.title = pr.supplier_name or pr.supplier
	pr.asn = asn.name
	# ASN owns supplier-facing transport/invoice references.
	pr.supplier_delivery_note = asn.supplier_invoice_no
	pr.transporter_name = asn.transporter_name
	pr.vehicle_no = asn.vehicle_number
	pr.driver_name = asn.driver_contact
	pr.lr_no = asn.lr_no
	pr.lr_date = asn.lr_date

	if gate_pass is None:
		_preserve_asn_item_rows(pr, asn.items)
		asn_items_by_po_item = {}
		for asn_item in asn.items:
			asn_items_by_po_item.setdefault(asn_item.purchase_order_item, []).append(asn_item)
	else:
		# Receipt rows are already one per Gate Pass row; cloning would copy one row's qty.
		# Each Gate Pass row names its ASN line, so reordering rows moves no qty.
		asn_lines = {asn_item.name: asn_item for asn_item in asn.items}
		asn_line_by_gate_row = {
			row.name: asn_lines.get(getattr(row, "asn_item", None)) for row in gate_pass.get("items") or []
		}

	# Row names do not exist until insert, so the map is stamped afterwards, keyed by
	# name: the desk renumbers rows (idx) when a draft is edited, which would silently
	# re-credit quantities to the wrong ASN lines on submit.
	asn_item_pairs = []
	for pr_item in pr.items:
		if gate_pass is None:
			matching_asn_items = asn_items_by_po_item.get(pr_item.purchase_order_item) or []
			asn_item = matching_asn_items.pop(0) if matching_asn_items else None
		else:
			# A row with no Gate Pass row link (added on the desk) is paired on submit.
			asn_item = asn_line_by_gate_row.get(getattr(pr_item, "custom_gate_pass_item", None))
		if not asn_item:
			continue

		if gate_pass is None:
			pr_item.qty = flt(asn_item.qty)
			pr_item.stock_qty = flt(asn_item.qty) * flt(pr_item.conversion_factor or 1)
		pr_item.serial_no = asn_item.serial_nos
		_set_amounts_from_qty(pr, pr_item)
		asn_item_pairs.append((pr_item, asn_item))

	# The receipt's batch_no is a Link, so the Batches must exist before it is inserted.
	batch_names = _ensure_batches(asn, [asn_item for _pr_item, asn_item in asn_item_pairs])
	for pr_item, asn_item in asn_item_pairs:
		pr_item.batch_no = batch_names.get(batch_key(asn_item.batch_no))

	pr._asn_item_pairs = asn_item_pairs


def stamp_asn_item_mapping(doc, method=None) -> None:
	"""Persist the PR-row → ASN-line map keyed by row name (after_insert hook).

	shortcut: drafts created before name keying are not migrated (pre-production)
	"""
	del method
	pairs = getattr(doc, "_asn_item_pairs", None) or []
	if not pairs:
		return
	doc.asn_items = json.dumps(
		{
			pr_item.name: {"asn_item_name": asn_item.name, "original_qty": asn_item.qty}
			for pr_item, asn_item in pairs
		}
	)
	frappe.db.set_value(doc.doctype, doc.name, "asn_items", doc.asn_items, update_modified=False)


def _preserve_asn_item_rows(pr, asn_items) -> None:
	if len(pr.items) == len(asn_items):
		return

	item_templates = {
		pr_item.purchase_order_item: _as_child_row_dict(pr_item)
		for pr_item in pr.items
		if pr_item.purchase_order_item
	}
	pr.set("items", [])
	for asn_item in asn_items:
		template = item_templates.get(asn_item.purchase_order_item)
		if template:
			pr.append("items", template)


def _as_child_row_dict(row) -> dict:
	values = row.as_dict() if hasattr(row, "as_dict") else vars(row).copy()
	for fieldname in (
		"name",
		"parent",
		"parentfield",
		"parenttype",
		"idx",
		"doctype",
		"owner",
		"creation",
		"modified",
		"modified_by",
		"docstatus",
	):
		values.pop(fieldname, None)
	return values


def _set_amounts_from_qty(pr, pr_item) -> None:
	amount = flt(pr_item.qty) * flt(pr_item.rate)
	base_amount = amount * flt(pr.conversion_rate or 1)
	pr_item.amount = amount
	pr_item.base_amount = base_amount
	if hasattr(pr_item, "net_amount"):
		pr_item.net_amount = amount
	if hasattr(pr_item, "base_net_amount"):
		pr_item.base_net_amount = base_amount


def on_purchase_receipt_submit(doc, method):
	"""Update ASN receipt tracking and store the follow-up Scan Code on submit.

	Every non-return receipt carries its next step's code, with or without an ASN.

	A return does not record against the ASN. The supplier's shipment already arrived;
	sending some of it back is its own transaction and leaves ``received_qty`` as it is.
	"""
	del method
	if getattr(doc, "is_return", 0):
		return

	_store_invoice_code(doc)

	if not doc.asn:
		return
	_record_linked_received_qty(doc, sign=1)
	frappe.get_doc("ASN", doc.asn).update_receipt_status()


def _store_invoice_code(doc) -> None:
	"""Store the code that creates this receipt's Purchase Invoice.

	Runs before the ASN bookkeeping so a receipt with no ASN link is not skipped.
	"""
	store_scan_code(doc, "create_purchase_invoice")
