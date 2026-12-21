from collections import Counter

import frappe
from frappe import _

from asn_module.supplier_asn_portal import purchase_receipt_exists_for_asn

# Drafts are the supplier's to-do list, so the portal list shows all of them above these.
RECENT_ASN_LIMIT = 50


def get_context(context):
	context.no_cache = 1
	context.show_sidebar = True
	context.title = "ASN"

	user = frappe.session.user
	supplier = _get_supplier_for_user(user)
	context.can_create_asn = bool(supplier)

	if not supplier:
		context.asn_list = []
		return

	asn_list = _portal_asns(supplier, "=", 0) + _portal_asns(supplier, "!=", RECENT_ASN_LIMIT)

	asns_with_active_pr = set()
	if asn_list and frappe.db.has_column("Purchase Receipt", "asn"):
		for row in frappe.get_all(
			"Purchase Receipt",
			filters={"asn": ["in", [a.name for a in asn_list]]},
			fields=["asn", "docstatus"],
		):
			if not row.asn:
				continue
			if row.docstatus != 2:
				asns_with_active_pr.add(row.asn)

	# Counted in Python rather than by the database on purpose. Frappe's aggregate
	# syntaxes are mutually exclusive across the versions this app supports: v15 rejects
	# the {"COUNT": ...} dict form, and v16 rejects the "count(name) as x" string form.
	# A plain field fetch is the only shape both accept, and this page reads only the
	# supplier's drafts and RECENT_ASN_LIMIT other ASNs, so the row count is small.
	item_counts = Counter(
		row.parent
		for row in frappe.get_all(
			"ASN Item",
			filters={"parent": ["in", [asn.name for asn in asn_list]]},
			fields=["parent"],
			limit_page_length=0,
		)
	)

	for asn in asn_list:
		asn.total_items = item_counts.get(asn.name, 0)
		asn.can_cancel_portal = (
			asn.docstatus == 1 and asn.status == "Submitted" and asn.name not in asns_with_active_pr
		)
		asn.can_delete_portal = asn.docstatus != 1 and asn.name not in asns_with_active_pr

	context.asn_list = asn_list


def _portal_asns(supplier: str, draft_operator: str, limit: int) -> list[frappe._dict]:
	"""This supplier's ASNs, newest first: drafts for ``=``, the rest for ``!=``. ``limit`` 0 means all."""
	return frappe.get_all(
		"ASN",
		filters={"supplier": supplier, "docstatus": (draft_operator, 0)},
		fields=[
			"name",
			"route",
			"supplier_invoice_no",
			"status",
			"expected_delivery_date",
			"asn_date",
			"docstatus",
		],
		order_by="creation desc",
		limit_page_length=limit,
	)


def get_open_purchase_orders_for_supplier(
	supplier: str,
	names: list[str] | None = None,
	txt: str = "",
	start: int = 0,
	page_len: int = 0,
) -> list[frappe._dict]:
	"""This supplier's open Purchase Orders, newest first.

	``names`` limits the result to those orders and ``txt`` to names containing it, so ownership and
	search are answered by the query. ``page_len`` 0 means no limit.
	"""
	if not supplier:
		return []

	filters = {
		"supplier": supplier,
		"docstatus": 1,
		"is_subcontracted": 0,
		"status": ["in", ["To Receive", "To Receive and Bill"]],
	}
	_filter_by_name(filters, names, txt)
	return frappe.get_all(
		"Purchase Order",
		filters=filters,
		fields=["name", "transaction_date", "schedule_date", "status"],
		order_by="transaction_date desc",
		limit_start=start,
		limit_page_length=page_len,
	)


def get_open_subcontracting_orders_for_supplier(
	supplier: str,
	names: list[str] | None = None,
	txt: str = "",
	start: int = 0,
	page_len: int = 0,
	purchase_orders: list[str] | None = None,
) -> list[frappe._dict]:
	"""This supplier's open Subcontracting Orders; ``names``, ``txt`` and ``page_len`` as for POs.

	``purchase_orders`` limits the result to orders raised from those Purchase Orders.
	"""
	if not supplier:
		return []

	filters = {
		"supplier": supplier,
		"docstatus": 1,
		"status": ["not in", ["Completed", "Closed", "Cancelled"]],
	}
	if purchase_orders is not None:
		filters["purchase_order"] = ["in", purchase_orders]
	_filter_by_name(filters, names, txt)
	return frappe.get_all(
		"Subcontracting Order",
		filters=filters,
		fields=["name", "purchase_order", "transaction_date", "status"],
		order_by="transaction_date desc",
		limit_start=start,
		limit_page_length=page_len,
	)


def _filter_by_name(filters: dict, names: list[str] | None, txt: str) -> None:
	if names is not None:
		filters["name"] = ["in", names]
	elif txt:
		filters["name"] = ["like", f"%{txt}%"]


def _get_supplier_for_user(user):
	if user == "Administrator":
		return None

	return frappe.db.get_value(
		"Portal User",
		{"user": user, "parenttype": "Supplier"},
		"parent",
	)


def has_website_permission(doc, ptype, user=None, verbose=False):
	del ptype, verbose

	if not user:
		user = frappe.session.user

	if user == "Administrator":
		return True

	supplier = _get_supplier_for_user(user)
	return doc.supplier == supplier if supplier else False


@frappe.whitelist(methods=["POST"])
def cancel_portal_asn(asn_name: str | None = None):
	"""Cancel a submitted ASN for the logged-in portal supplier, if no purchase receipt exists."""
	asn_name = (asn_name or "").strip()
	if not asn_name:
		frappe.throw(_("ASN is required."))

	supplier = _get_supplier_for_user(frappe.session.user)
	if not supplier:
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	doc = frappe.get_doc("ASN", asn_name)
	if doc.supplier != supplier:
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	if doc.docstatus != 1:
		frappe.throw(_("Only submitted notices can be cancelled from the portal."))

	if doc.status != "Submitted":
		frappe.throw(
			_(
				"This notice cannot be cancelled from the portal in its current state. "
				"Contact your buyer if you need help."
			)
		)

	if purchase_receipt_exists_for_asn(doc.name):
		frappe.throw(
			_(
				"A purchase receipt already exists for this notice, so it cannot be cancelled here. "
				"Contact your buyer if the shipment was created by mistake."
			)
		)

	doc.flags.ignore_permissions = True
	doc.cancel()

	return {"ok": True, "redirect": "/asn"}


@frappe.whitelist(methods=["POST"])
def submit_portal_asn(asn_name: str | None = None):
	"""Submit the supplier's own draft. Scan codes are created by ASN.on_submit."""
	asn_name = (asn_name or "").strip()
	if not asn_name:
		frappe.throw(_("ASN is required."))

	supplier = _get_supplier_for_user(frappe.session.user)
	if not supplier:
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	doc = frappe.get_doc("ASN", asn_name)
	if doc.supplier != supplier:
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if doc.docstatus != 0:
		frappe.throw(_("Only a draft notice can be submitted from the portal."))

	doc.flags.ignore_permissions = True
	doc.submit()
	return {"ok": True, "redirect": f"/{doc.route}"}


@frappe.whitelist(methods=["POST"])
def delete_portal_asn(asn_name: str | None = None):
	"""Permanently delete a draft or cancelled ASN for the portal supplier when no purchase receipt references it."""
	asn_name = (asn_name or "").strip()
	if not asn_name:
		frappe.throw(_("ASN is required."))

	supplier = _get_supplier_for_user(frappe.session.user)
	if not supplier:
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	doc = frappe.get_doc("ASN", asn_name)
	if doc.supplier != supplier:
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	if doc.docstatus == 1:
		frappe.throw(_("Only draft or cancelled ASNs can be deleted from the portal."))

	if purchase_receipt_exists_for_asn(doc.name):
		frappe.throw(
			_(
				"A purchase receipt is still open or submitted for this notice, so it cannot be deleted here. "
				"Contact your buyer if the receipt should be cancelled or removed first."
			)
		)

	frappe.delete_doc("ASN", doc.name, ignore_permissions=True)

	return {"ok": True, "redirect": "/asn"}
