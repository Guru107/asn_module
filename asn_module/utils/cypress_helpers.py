import frappe
from frappe import _
from frappe.utils import flt

from asn_module.stock_cap.fetch import EXCLUDED_ASN_STATUSES
from asn_module.utils.test_setup import apply_item_site_requirements, ensure_leaf_supplier_group


def _assert_e2e_seeders_enabled() -> None:
	"""Gate every seeder: Administrator, developer mode and an explicit site-config flag.

	``frappe.conf`` merges common_site_config.json, so ``allow_tests`` alone can be set
	bench-wide; the dedicated flag must be set per throwaway E2E site.
	"""
	frappe.only_for("Administrator")
	if not (frappe.conf.get("developer_mode") and frappe.conf.get("asn_enable_e2e_seeders")):
		frappe.throw(_("E2E seeders are disabled on this site"), frappe.PermissionError)


def _ensure_supplier_portal_user(
	*,
	supplier_name: str,
	portal_email: str,
	portal_password: str,
) -> tuple[frappe.model.document.Document, str, str]:
	supplier_docname = frappe.db.get_value("Supplier", {"supplier_name": supplier_name}, "name")
	if supplier_docname:
		supplier = frappe.get_doc("Supplier", supplier_docname)
	else:
		supplier = frappe.get_doc(
			{
				"doctype": "Supplier",
				"supplier_name": supplier_name,
				"supplier_group": ensure_leaf_supplier_group(),
				"supplier_type": "Individual",
			}
		).insert(ignore_permissions=True)

	if frappe.db.exists("User", portal_email):
		portal_user = frappe.get_doc("User", portal_email)
	else:
		portal_user = frappe.get_doc(
			{
				"doctype": "User",
				"email": portal_email,
				"first_name": "Supplier",
				"send_welcome_email": 0,
				"user_type": "Website User",
			}
		).insert(ignore_permissions=True)
	frappe.db.set_value("User", portal_user.name, "enabled", 1)

	from frappe.utils.password import update_password

	update_password(portal_user.name, portal_password)

	if not frappe.db.exists(
		"User Permission",
		{"user": portal_user.name, "allow": "Supplier", "for_value": supplier.name},
	):
		frappe.permissions.add_user_permission("Supplier", supplier.name, portal_user.name)

	portal_user_doc = frappe.get_doc("User", portal_user.name)
	if not any((row.role or "").strip() == "Supplier" for row in portal_user_doc.roles):
		portal_user_doc.append("roles", {"doctype": "Has Role", "role": "Supplier"})
		portal_user_doc.save(ignore_permissions=True)

	if not frappe.db.exists(
		"Portal User",
		{"parent": supplier.name, "parenttype": "Supplier", "user": portal_user.name},
	):
		frappe.get_doc(
			{
				"doctype": "Portal User",
				"parent": supplier.name,
				"parenttype": "Supplier",
				"parentfield": "portal_users",
				"user": portal_user.name,
			}
		).insert(ignore_permissions=True)

	return supplier, portal_user.name, portal_password


@frappe.whitelist(methods=["POST"])
def seed_minimal_asn():
	_assert_e2e_seeders_enabled()

	from asn_module.asn_module.doctype.asn.test_asn import (
		create_purchase_order,
		make_test_asn,
	)

	po = create_purchase_order(qty=10)
	asn = make_test_asn(
		purchase_order=po,
		supplier_invoice_no="NIGHTLY-" + frappe.generate_hash(length=8),
		qty=10,
	)
	asn.insert(ignore_permissions=True)
	asn.submit()

	return {"asn_name": asn.name, "asn_status": asn.status, "supplier": asn.supplier}


def _submitted_scannable_asn(prefix: str) -> tuple[str, str]:
	"""A submitted ASN and its unused scan code, as ``(asn_name, scan_code)``."""
	from asn_module.asn_module.doctype.asn.test_asn import (
		create_purchase_order,
		make_test_asn,
	)
	from asn_module.qr_engine.scan_codes import get_or_create_scan_code

	asn = make_test_asn(
		purchase_order=create_purchase_order(qty=10),
		supplier_invoice_no=f"{prefix}-{frappe.generate_hash(length=8)}",
		qty=10,
	)
	asn.insert(ignore_permissions=True)
	asn.submit()
	scan_code_name = get_or_create_scan_code("create_purchase_receipt", "ASN", asn.name)
	return asn.name, scan_code_name


@frappe.whitelist(methods=["POST"])
def seed_scan_station_context():
	_assert_e2e_seeders_enabled()

	from asn_module.utils.test_setup import ensure_receipt_type_field

	# The scan station spec asserts the receipt type, which lives in a site-only field.
	ensure_receipt_type_field()
	asn_name, scan_code_name = _submitted_scannable_asn("SCAN")
	scan_code_value = frappe.db.get_value("Scan Code", scan_code_name, "scan_code")

	return {
		"asn_name": asn_name,
		"scan_code": scan_code_value,
		"scan_code_name": scan_code_name,
	}


RACE_ASN_COUNT = 5


@frappe.whitelist(methods=["POST"])
def seed_scan_race_context():
	"""Fresh, unscanned ASNs so a spec can fire two scans of one code at the same moment."""
	_assert_e2e_seeders_enabled()

	from asn_module.utils.test_setup import ensure_receipt_type_field

	ensure_receipt_type_field()
	asns = []
	for _i in range(RACE_ASN_COUNT):
		asn_name, scan_code_name = _submitted_scannable_asn("RACE")
		asns.append(
			{
				"asn_name": asn_name,
				"scan_code": frappe.db.get_value("Scan Code", scan_code_name, "scan_code"),
			}
		)
	return {"asns": asns}


@frappe.whitelist(methods=["POST"])
def seed_job_asn_draft_receipt_context():
	"""A submitted Job ASN for a Subcontracting Order, scanned so a draft receipt exists."""
	_assert_e2e_seeders_enabled()

	from asn_module.handlers.tests.test_subcontracting import (
		TestSubcontractingHandlers,
		patch_subcontracting_incoming_rate,
	)
	from asn_module.qr_engine.dispatch import dispatch
	from asn_module.qr_engine.scan_codes import get_or_create_scan_code
	from asn_module.templates.pages.asn_new_services import create_job_asn_for_supplier
	from asn_module.tests.integration.fixtures import with_gate_pass_mode

	order = TestSubcontractingHandlers()._make_integration_subcontracting_order()
	finished_good = order.items[0]
	shipped_qty = flt(finished_good.qty)
	asn = create_job_asn_for_supplier(
		supplier=order.supplier,
		subcontracting_order=order.name,
		header={
			"supplier_invoice_no": f"JOBCXL-{frappe.generate_hash(length=8)}",
			"supplier_invoice_date": frappe.utils.today(),
			"vehicle_number": "MH12AB1234",
			"supplier_invoice_amount": shipped_qty * flt(finished_good.rate),
		},
		lines=[{"subcontracting_order_item": finished_good.name, "qty": shipped_qty}],
	)
	asn.submit()
	code = get_or_create_scan_code("create_purchase_receipt", "ASN", asn.name)
	# The real scan path, as Administrator (a System User), the way the Scan Station runs it.
	with with_gate_pass_mode(False), patch_subcontracting_incoming_rate(5):
		result = dispatch(code=code, device_info="e2e-job-asn")
	return {"asn_name": asn.name, "receipt": result["name"], "receipt_doctype": result["doctype"]}


@frappe.whitelist(methods=["POST"])
def seed_po_idx_order_context():
	"""A portal supplier's three-line PO whose rows were created in a different order than their idx."""
	_assert_e2e_seeders_enabled()

	from frappe.utils import add_to_date, now_datetime

	from asn_module.asn_module.doctype.asn.test_asn import create_purchase_order

	supplier, portal_user, portal_password = _portal_e2e_supplier()
	po = create_purchase_order(qty=5, supplier=supplier.name, item_count=3, unique_items=True)
	# idx 1, 2, 3 created 2nd, 3rd, 1st: neither creation order nor its reverse is the idx order.
	base = now_datetime()
	for row, minutes in zip(po.items, (-2, -1, -3), strict=True):
		stamp = add_to_date(base, minutes=minutes)
		frappe.db.set_value(
			"Purchase Order Item", row.name, {"creation": stamp, "modified": stamp}, update_modified=False
		)
	return {
		"purchase_order": po.name,
		"item_codes": [row.item_code for row in sorted(po.items, key=lambda r: r.idx)],
		"portal_user": portal_user,
		"portal_password": portal_password,
	}


@frappe.whitelist(methods=["POST"])
def seed_supplier_context():
	_assert_e2e_seeders_enabled()

	supplier_name = "Test Supplier E2E"
	portal_email = "supplier_e2e@test.com"
	portal_password = "supplier_e2e"

	supplier, portal_user_name, portal_password = _ensure_supplier_portal_user(
		supplier_name=supplier_name,
		portal_email=portal_email,
		portal_password=portal_password,
	)

	from asn_module.asn_module.doctype.asn.test_asn import create_purchase_order

	po1 = create_purchase_order(qty=10, supplier=supplier.name)
	po2 = create_purchase_order(qty=5, supplier=supplier.name)

	return {
		"supplier": supplier.name,
		"portal_user": portal_user_name,
		"portal_password": portal_password,
		"purchase_orders": [
			{"name": po1.name, "items": [i.as_dict() for i in po1.items]},
			{"name": po2.name, "items": [i.as_dict() for i in po2.items]},
		],
	}


@frappe.whitelist(methods=["POST"])
def seed_supplier_large_po_context():
	_assert_e2e_seeders_enabled()

	supplier_name = "Test Supplier E2E"
	portal_email = "supplier_e2e@test.com"
	portal_password = "supplier_e2e"

	supplier, portal_user_name, portal_password = _ensure_supplier_portal_user(
		supplier_name=supplier_name,
		portal_email=portal_email,
		portal_password=portal_password,
	)

	from asn_module.asn_module.doctype.asn.test_asn import create_purchase_order

	single_po = create_purchase_order(
		qty=1,
		supplier=supplier.name,
		item_count=100,
		rate=10,
		unique_items=True,
	)
	bulk_po = create_purchase_order(
		qty=1,
		supplier=supplier.name,
		item_count=100,
		rate=10,
		unique_items=True,
	)
	return {
		"supplier": supplier.name,
		"portal_user": portal_user_name,
		"portal_password": portal_password,
		"single_purchase_order": {
			"name": single_po.name,
			"items": [i.as_dict() for i in single_po.items],
		},
		"bulk_purchase_order": {
			"name": bulk_po.name,
			"items": [i.as_dict() for i in bulk_po.items],
		},
	}


@frappe.whitelist(methods=["POST"])
def seed_asn_status_context():
	"""Submitted ASNs whose status is Received and Closed, for the desk indicator spec."""
	_assert_e2e_seeders_enabled()

	from asn_module.asn_module.doctype.asn.test_asn import (
		create_purchase_order,
		make_test_asn,
	)

	names = {}
	for status in ("Received", "Closed"):
		asn = make_test_asn(
			purchase_order=create_purchase_order(qty=10),
			supplier_invoice_no=f"STATUS-{frappe.generate_hash(length=8)}",
			qty=10,
		)
		asn.insert(ignore_permissions=True)
		asn.submit()
		# Display-only seed: the spec checks how status is shown, not how it is computed.
		asn.db_set("status", status)
		names[status] = asn.name
	return names


@frappe.whitelist(methods=["POST"])
def seed_rate_difference_context():
	"""A submitted ASN priced above its PO, plus a user holding only Accounts User."""
	_assert_e2e_seeders_enabled()

	from frappe.utils.password import update_password

	from asn_module.asn_module.doctype.asn.test_asn import (
		create_purchase_order,
		make_test_asn,
	)

	asn = make_test_asn(purchase_order=create_purchase_order(qty=10), qty=10)
	asn.items[0].rate = asn.items[0].rate + 10
	asn.insert(ignore_permissions=True)
	asn.submit()

	email = "accounts-user-e2e@example.com"
	password = "AccountsE2E!" + frappe.generate_hash(length=6)
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Accounts E2E",
				"send_welcome_email": 0,
				"user_type": "System User",
				"roles": [{"role": "Accounts User"}],
			}
		).insert(ignore_permissions=True)
	update_password(email, password)

	return {"asn_name": asn.name, "user": email, "password": password}


@frappe.whitelist(methods=["POST"])
def seed_asn_supplier_change_context():
	"""A draft ASN with items and a second supplier, for the desk supplier-change spec."""
	_assert_e2e_seeders_enabled()

	from asn_module.asn_module.doctype.asn.test_asn import (
		create_purchase_order,
		make_test_asn,
	)

	asn = make_test_asn(purchase_order=create_purchase_order(qty=10), qty=10)
	asn.insert(ignore_permissions=True)

	# Looked up by supplier_name: sites that name Suppliers by naming series give it another name.
	other = frappe.db.get_value("Supplier", {"supplier_name": "Supplier Change E2E"}, "name")
	if not other:
		other = (
			frappe.get_doc(
				{
					"doctype": "Supplier",
					"supplier_name": "Supplier Change E2E",
					"supplier_type": "Company",
					"supplier_group": ensure_leaf_supplier_group(),
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
	# A second draft under the other supplier, to prove No restores the open ASN's own supplier.
	other_asn = make_test_asn(purchase_order=create_purchase_order(supplier=other, qty=10), qty=10)
	other_asn.insert(ignore_permissions=True)
	return {
		"asn_name": asn.name,
		"supplier": asn.supplier,
		"other_supplier": other,
		"other_asn_name": other_asn.name,
	}


@frappe.whitelist(methods=["POST"])
def seed_asn_with_items():
	_assert_e2e_seeders_enabled()

	from asn_module.asn_module.doctype.asn.test_asn import (
		create_purchase_order,
		make_test_asn,
	)

	po = create_purchase_order(qty=10)
	asn = make_test_asn(purchase_order=po, qty=10)
	asn.insert(ignore_permissions=True)

	po2 = create_purchase_order(qty=5)
	po2_item = po2.items[0]
	asn.append(
		"items",
		{
			"item_code": po2_item.item_code,
			"qty": 5,
			"rate": po2_item.rate,
			"uom": po2_item.uom,
			"stock_uom": po2_item.stock_uom,
		},
	)
	asn.save(ignore_permissions=True)
	asn.submit()

	return {
		"asn_name": asn.name,
		"item_count": len(asn.items),
		"items": [{"name": i.name, "item_code": i.item_code, "qty": i.qty} for i in asn.items],
	}


def _cancel_orphaned_stock_cap_asns(item_code: str) -> None:
	"""Cancel leftover in-transit ASNs from earlier runs of the stock cap e2e spec.

	stock_cap_e2e.js's own "submits when projected stock stays within the cap" test
	submits an ASN and deliberately never receives it, so it stays docstatus=1 with
	received_qty=0 forever -- exactly what fetch.py's _fetch_in_transit sums as
	in-transit stock for that item+warehouse. Run the spec twice without this cleanup
	and the second run's fresh in-transit total lands on top of the first run's
	leftovers, breaching the cap the "stays within the cap" test itself relies on
	staying clear.

	Scoped to ``item_code`` -- always "_Cypress Cap Item", this seeder's own fixture --
	by looking up ASN Item rows for that item_code first and only ever touching the
	parent ASNs found that way. Several other nightly seeders (seed_minimal_asn,
	seed_scan_station_context, ...) leave their own submitted-and-never-received ASNs
	behind too, but against a different, shared default item; this lookup can never
	reach those, or any real ASN against `item_code` in production data (a bench with
	production-like data would not have this Cypress-only item at all).

	Cancels rather than deletes: cancel() flips docstatus to 2, which alone removes the
	row from _fetch_in_transit's ``docstatus = 1`` filter regardless of ``status``. That
	makes deleting the ASN (and separately, carefully, its ASN Item child rows so none
	are left orphaned from a deleted parent for some future query to pick up) both
	unnecessary and a strictly bigger hammer than the job calls for.
	"""
	candidate_asns = frappe.get_all(
		"ASN Item",
		filters={"item_code": item_code},
		pluck="parent",
		distinct=True,
	)
	if not candidate_asns:
		return

	orphaned_asns = frappe.get_all(
		"ASN",
		filters={
			"name": ["in", candidate_asns],
			"docstatus": 1,
			"status": ["not in", list(EXCLUDED_ASN_STATUSES)],
		},
		pluck="name",
	)
	for asn_name in orphaned_asns:
		asn_doc = frappe.get_doc("ASN", asn_name)
		asn_doc.flags.ignore_permissions = True
		asn_doc.cancel()


@frappe.whitelist(methods=["POST"])
def seed_stock_manager_context():
	"""A Branch with no Stock Cap Settings, plus a user holding only Stock Manager."""
	_assert_e2e_seeders_enabled()

	from frappe.utils.password import update_password

	branch = "_Cypress Stock Manager Branch"
	if not frappe.db.exists("Branch", branch):
		frappe.get_doc({"doctype": "Branch", "branch": branch}).insert(ignore_permissions=True)
	frappe.delete_doc("ASN Stock Cap Settings", branch, ignore_missing=True, force=True)
	item_code = "_Cypress Stock Manager Item"
	_ensure_cypress_item(item_code)
	frappe.delete_doc("ASN Item Branch Cap", f"{branch}::{item_code}", ignore_missing=True, force=True)

	email = "stock-manager-e2e@example.com"
	password = "StockMgrE2E!" + frappe.generate_hash(length=6)
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Stock Manager E2E",
				"send_welcome_email": 0,
				"user_type": "System User",
				"roles": [{"role": "Stock Manager"}],
			}
		).insert(ignore_permissions=True)
	update_password(email, password)

	return {"branch": branch, "item": item_code, "user": email, "password": password}


@frappe.whitelist(methods=["POST"])
def seed_stock_cap_context():
	"""Seed a branch with one cap warehouse and an item capped below the PO quantity.

	Returns everything the stock cap spec needs to drive the desk form.
	"""
	_assert_e2e_seeders_enabled()

	branch = "_Cypress Cap Branch"
	if not frappe.db.exists("Branch", branch):
		frappe.get_doc({"doctype": "Branch", "branch": branch}).insert(ignore_permissions=True)

	supplier, _portal_user_name, _portal_password = _ensure_supplier_portal_user(
		supplier_name="Test Supplier E2E",
		portal_email="supplier_e2e@test.com",
		portal_password="supplier_e2e",
	)

	# Build the PO directly with build_purchase_order_with_mandatory_fields rather than
	# going through seed_supplier_context(): some benches (this one included) import
	# Property Setters/Custom Fields from a production-like setup that make
	# `custom_order_type` and a `taxes` row mandatory on Purchase Order, which the plain
	# create_purchase_order() fixture used by seed_supplier_context() does not populate.
	# build_purchase_order_with_mandatory_fields() fills them in only when the current
	# site's metadata actually requires them, so this keeps working on a clean CI bench
	# too (see asn_module/utils/test_setup.py and TestASNStockCap.setUp() for the same
	# pattern used by this app's own test suite).
	from asn_module.asn_module.doctype.asn.test_asn import _ensure_company, create_purchase_order
	from asn_module.utils.test_setup import build_purchase_order_with_mandatory_fields

	# Dedicated item + warehouse, distinct from every other nightly seeder's fixtures.
	# seed_minimal_asn/seed_scan_station_context (used by asn_desk_nightly.js,
	# asn_portal_nightly.js and scan_station_nightly.js) submit ASNs against the shared
	# default item/warehouse and never complete a Purchase Receipt, so those ASNs stay
	# docstatus=1 for the life of the site. stock_cap/fetch.py's _fetch_in_transit sums
	# *all* submitted, unreceived ASN Items for an item+warehouse with no branch/PO
	# filter, so if this seeder reused that default item/warehouse, CI's full nightly
	# run (no --spec filter, alphabetically after those three specs) would attribute
	# their leftover in-transit stock to this branch's cap and break test 1. Using our
	# own item/warehouse, seeded fresh here, structurally makes that impossible.
	item_code = "_Cypress Cap Item"
	if not frappe.db.exists("Item", item_code):
		item_doc = {
			"doctype": "Item",
			"item_code": item_code,
			"item_name": item_code,
			"item_group": frappe.db.get_value("Item Group", {}, "name") or "All Item Groups",
			"stock_uom": frappe.db.get_value("UOM", {}, "name") or "Nos",
			"inspection_required_before_purchase": 0,
		}
		# A live RPC endpoint has no test transaction, so it must not reach for
		# disable_hsn_validation() (a site-wide GST Settings change); satisfy india_compliance
		# with a valid HSN code and tax template instead. A site without it is unchanged.
		apply_item_site_requirements(frappe.get_doc(item_doc)).insert(ignore_permissions=True)

	# The e2e spec's first test submits an ASN against this item and deliberately never
	# receives it (to prove a within-cap submission succeeds pre-receipt). Left
	# docstatus=1, that ASN is exactly what stock_cap/fetch.py's _fetch_in_transit
	# counts as in-transit forever, so a second run of this spec on the same site would
	# see the first run's leftover ASN(s) on top of its own fresh fixtures and the
	# "stays within the cap" test would start failing. Clear out this fixture's own
	# stale submissions -- and only this fixture's, see the helper's docstring -- before
	# seeding fresh ones below.
	_cancel_orphaned_stock_cap_asns(item_code)

	company = _ensure_company()
	abbr = frappe.get_cached_value("Company", company, "abbr")
	warehouse_short_name = "_Cypress Cap Warehouse"
	warehouse = f"{warehouse_short_name} - {abbr}"
	if not frappe.db.exists("Warehouse", warehouse):
		frappe.get_doc(
			{
				"doctype": "Warehouse",
				"warehouse_name": warehouse_short_name,
				"company": company,
				"is_group": 0,
			}
		).insert(ignore_permissions=True)

	po = build_purchase_order_with_mandatory_fields(
		create_purchase_order,
		tax_description="asn_module stock cap e2e",
		# Keeps every quantity below whole, since the item's UOM may refuse fractions.
		qty=20,
		supplier=supplier.name,
		item_code=item_code,
		warehouse=warehouse,
	)
	purchase_order = po.name
	frappe.db.set_value("Purchase Order", purchase_order, "branch", branch)

	po_item = frappe.get_all(
		"Purchase Order Item",
		filters={"parent": purchase_order},
		fields=["name", "item_code", "warehouse", "qty"],
		limit=1,
	)[0]

	frappe.db.delete("ASN Stock Cap Warehouse", {"warehouse": po_item.warehouse})
	if frappe.db.exists("ASN Stock Cap Settings", branch):
		frappe.delete_doc("ASN Stock Cap Settings", branch, force=True)

	frappe.get_doc(
		{
			"doctype": "ASN Stock Cap Settings",
			"branch": branch,
			"enabled": 1,
			"warehouses": [{"warehouse": po_item.warehouse}],
		}
	).insert(ignore_permissions=True)

	# Cap at half the PO quantity, so a quarter-quantity ASN never breaches. The e2e spec
	# drives the "passing" and "breaching" ASNs against this *same* purchase order back to
	# back and submits the passing one first, which consumes `passing_qty` of the PO's
	# receivable quantity (see asn.py's "exceeds remaining PO qty" check). So breaching_qty
	# can't just be the full PO quantity -- by the time the breaching ASN is saved, only
	# `po_item.qty - passing_qty` (= 3/4 of the PO qty) is still receivable. 0.6x the PO
	# quantity clears the cap (> 0.5x) while staying inside that remaining receivable
	# quantity (< 0.75x).
	frappe.db.delete("ASN Item Branch Cap", {"item": po_item.item_code})
	frappe.get_doc(
		{
			"doctype": "ASN Item Branch Cap",
			"branch": branch,
			"item": po_item.item_code,
			"max_qty": flt(po_item.qty) / 2,
		}
	).insert(ignore_permissions=True)

	return {
		"branch": branch,
		"supplier": supplier.name,
		"purchase_order": purchase_order,
		"item_code": po_item.item_code,
		"warehouse": po_item.warehouse,
		"breaching_qty": flt(po_item.qty) * 0.6,
		"passing_qty": flt(po_item.qty) / 4,
	}


def _ensure_cypress_item(item_code: str, stock_uom: str | None = None) -> None:
	if frappe.db.exists("Item", item_code):
		return
	item_doc = {
		"doctype": "Item",
		"item_code": item_code,
		"item_name": item_code,
		"item_group": frappe.db.get_value("Item Group", {}, "name") or "All Item Groups",
		"stock_uom": stock_uom or frappe.db.get_value("UOM", {}, "name") or "Nos",
		"inspection_required_before_purchase": 0,
	}
	apply_item_site_requirements(frappe.get_doc(item_doc)).insert(ignore_permissions=True)


def _ensure_cypress_warehouse(warehouse_name: str) -> str:
	from asn_module.asn_module.doctype.asn.test_asn import _ensure_company

	company = _ensure_company()
	abbr = frappe.get_cached_value("Company", company, "abbr")
	warehouse = f"{warehouse_name} - {abbr}"
	if not frappe.db.exists("Warehouse", warehouse):
		frappe.get_doc(
			{
				"doctype": "Warehouse",
				"warehouse_name": warehouse_name,
				"company": company,
				"is_group": 0,
			}
		).insert(ignore_permissions=True)
	return warehouse


def _drop_cypress_asns(item_code: str) -> None:
	"""Remove earlier Cypress ASNs for this item so a rerun starts from a known quantity."""
	names = frappe.get_all(
		"ASN Item",
		filters={"item_code": item_code},
		pluck="parent",
		distinct=True,
	)
	for name in names:
		doc = frappe.get_doc("ASN", name)
		doc.flags.ignore_permissions = True
		if doc.docstatus == 1:
			doc.cancel()
		elif doc.docstatus == 0:
			doc.delete()


def _portal_e2e_supplier():
	return _ensure_supplier_portal_user(
		supplier_name="Test Supplier E2E",
		portal_email="supplier_e2e@test.com",
		portal_password="supplier_e2e",
	)


def _insert_cypress_asn(*, supplier: str, purchase_order, qty: float, submit: bool = False):
	from frappe.utils import add_days, today

	po_item = purchase_order.items[0]
	asn = frappe.get_doc(
		{
			"doctype": "ASN",
			"supplier": supplier,
			"supplier_invoice_no": f"CY-{frappe.generate_hash(length=8)}",
			"supplier_invoice_date": today(),
			"expected_delivery_date": add_days(today(), 1),
			"supplier_invoice_amount": flt(qty) * flt(po_item.rate),
			"vehicle_number": "MH12AB1234",
			"items": [
				{
					"purchase_order": purchase_order.name,
					"purchase_order_item": po_item.name,
					"item_code": po_item.item_code,
					"qty": qty,
					"uom": po_item.uom,
					"rate": po_item.rate,
				}
			],
		}
	)
	asn.flags.ignore_permissions = True
	asn.insert()
	if submit:
		asn.submit()
	return asn


def _cypress_purchase_order(*, supplier: str, qty: float, item_code: str, warehouse: str, branch: str | None):
	from asn_module.asn_module.doctype.asn.test_asn import create_purchase_order
	from asn_module.utils.test_setup import build_purchase_order_with_mandatory_fields

	po = build_purchase_order_with_mandatory_fields(
		create_purchase_order,
		tax_description="asn_module portal e2e",
		qty=qty,
		supplier=supplier,
		item_code=item_code,
		warehouse=warehouse,
	)
	if branch:
		frappe.db.set_value("Purchase Order", po.name, "branch", branch)
	return po


@frappe.whitelist(methods=["POST"])
def seed_portal_whole_number_uom_context():
	"""A portal purchase order for an item counted in a whole-number UOM."""
	_assert_e2e_seeders_enabled()

	supplier, portal_user, portal_password = _portal_e2e_supplier()
	uom = "_Cypress Whole UOM"
	if not frappe.db.exists("UOM", uom):
		frappe.get_doc({"doctype": "UOM", "uom_name": uom, "must_be_whole_number": 1}).insert(
			ignore_permissions=True
		)
	item_code = "_Cypress Whole UOM Item"
	_ensure_cypress_item(item_code, stock_uom=uom)
	warehouse = _ensure_cypress_warehouse("_Cypress Whole UOM Warehouse")
	po = _cypress_purchase_order(
		supplier=supplier.name, qty=10, item_code=item_code, warehouse=warehouse, branch=None
	)
	return {"portal_user": portal_user, "portal_password": portal_password, "purchase_order": po.name}


@frappe.whitelist(methods=["POST"])
def seed_portal_batch_context():
	"""A portal purchase order of 10 for an item tracked by batch."""
	_assert_e2e_seeders_enabled()

	supplier, portal_user, portal_password = _portal_e2e_supplier()
	item_code = "_Cypress Batch Item"
	_ensure_cypress_item(item_code)
	frappe.db.set_value("Item", item_code, "has_batch_no", 1)
	po = _cypress_purchase_order(
		supplier=supplier.name,
		qty=10,
		item_code=item_code,
		warehouse=_ensure_cypress_warehouse("_Cypress Batch Warehouse"),
		branch=None,
	)
	return {"portal_user": portal_user, "portal_password": portal_password, "purchase_order": po.name}


@frappe.whitelist(methods=["POST"])
def seed_portal_draft_remaining_context():
	"""Ordered 10, this supplier's draft declares 6. Another supplier has a draft too.

	The create page should offer the draft's quantity back only when that draft is the
	one being edited.
	"""
	_assert_e2e_seeders_enabled()

	supplier, portal_user, portal_password = _portal_e2e_supplier()
	other_supplier, _other_user, _other_password = _ensure_supplier_portal_user(
		supplier_name="Other Cypress Supplier",
		portal_email="other_supplier_e2e@test.com",
		portal_password="other_supplier_e2e",
	)
	item_code = "_Cypress Portal Draft Item"
	other_item = "_Cypress Other Draft Item"
	_ensure_cypress_item(item_code)
	_ensure_cypress_item(other_item)
	_drop_cypress_asns(item_code)
	_drop_cypress_asns(other_item)
	warehouse = _ensure_cypress_warehouse("_Cypress Portal Draft Warehouse")
	po = _cypress_purchase_order(
		supplier=supplier.name,
		qty=10,
		item_code=item_code,
		warehouse=warehouse,
		branch=None,
	)
	other_po = _cypress_purchase_order(
		supplier=other_supplier.name,
		qty=6,
		item_code=other_item,
		warehouse=warehouse,
		branch=None,
	)
	draft = _insert_cypress_asn(supplier=supplier.name, purchase_order=po, qty=6)
	other_draft = _insert_cypress_asn(supplier=other_supplier.name, purchase_order=other_po, qty=6)
	submitted_po = _cypress_purchase_order(
		supplier=supplier.name,
		qty=10,
		item_code=item_code,
		warehouse=warehouse,
		branch=None,
	)
	submitted = _insert_cypress_asn(supplier=supplier.name, purchase_order=submitted_po, qty=6, submit=True)
	return {
		"portal_user": portal_user,
		"portal_password": portal_password,
		"purchase_order": po.name,
		"draft_name": draft.name,
		"other_draft_name": other_draft.name,
		"submitted_purchase_order": submitted_po.name,
		"submitted_asn_name": submitted.name,
	}


@frappe.whitelist(methods=["POST"])
def seed_portal_draft_hidden_line_context():
	"""Draft row on a PO line whose full Remaining Qty another notice then shipped.

	The draft row carries qty 0, so it holds back no Remaining Qty and the submitted
	notice can ship all 10. Reopening the draft then finds the line missing from the
	item picker (Remaining Qty 0) — the restore path must still render the stored row.
	"""
	_assert_e2e_seeders_enabled()

	supplier, portal_user, portal_password = _portal_e2e_supplier()
	item_code = "_Cypress Draft Hidden Item"
	_ensure_cypress_item(item_code)
	_drop_cypress_asns(item_code)
	warehouse = _ensure_cypress_warehouse("_Cypress Draft Hidden Warehouse")
	po = _cypress_purchase_order(
		supplier=supplier.name,
		qty=10,
		item_code=item_code,
		warehouse=warehouse,
		branch=None,
	)
	draft = _insert_cypress_asn(supplier=supplier.name, purchase_order=po, qty=0)
	shipped = _insert_cypress_asn(supplier=supplier.name, purchase_order=po, qty=10, submit=True)
	return {
		"portal_user": portal_user,
		"portal_password": portal_password,
		"purchase_order": po.name,
		"draft_name": draft.name,
		"shipped_asn_name": shipped.name,
	}


@frappe.whitelist(methods=["POST"])
def seed_supplier_asn_context():
	"""Portal supplier with one draft ASN, so the /asn portal list renders a row."""
	_assert_e2e_seeders_enabled()

	supplier, portal_user, portal_password = _portal_e2e_supplier()
	item_code = "_Cypress Portal List Item"
	_ensure_cypress_item(item_code)
	warehouse = _ensure_cypress_warehouse("_Cypress Portal List Warehouse")
	po = _cypress_purchase_order(
		supplier=supplier.name,
		qty=10,
		item_code=item_code,
		warehouse=warehouse,
		branch=None,
	)
	asn = _insert_cypress_asn(supplier=supplier.name, purchase_order=po, qty=1)
	return {
		"portal_user": portal_user,
		"portal_password": portal_password,
		"asn_name": asn.name,
	}


@frappe.whitelist(methods=["POST"])
def seed_portal_branch_capacity_context(already_full: int = 0):
	"""A portal purchase order whose branch can take 4, or nothing when already full."""
	_assert_e2e_seeders_enabled()

	from frappe.utils import cint

	supplier, portal_user, portal_password = _portal_e2e_supplier()
	branch = "_Cypress Portal Cap Branch"
	item_code = "_Cypress Portal Cap Item"
	if not frappe.db.exists("Branch", branch):
		frappe.get_doc({"doctype": "Branch", "branch": branch}).insert(ignore_permissions=True)
	_ensure_cypress_item(item_code)
	_drop_cypress_asns(item_code)
	warehouse = _ensure_cypress_warehouse("_Cypress Portal Cap Warehouse")
	po = _cypress_purchase_order(
		supplier=supplier.name,
		qty=10,
		item_code=item_code,
		warehouse=warehouse,
		branch=branch,
	)
	po_item = po.items[0]
	if frappe.db.has_column("Purchase Order", "has_unit_price_items"):
		frappe.db.set_value(
			"Purchase Order",
			po.name,
			{"has_unit_price_items": 1, "branch": branch},
		)
		frappe.db.set_value("Purchase Order Item", po_item.name, "qty", 0)
	frappe.db.delete("ASN Stock Cap Warehouse", {"warehouse": po_item.warehouse})
	if frappe.db.exists("ASN Stock Cap Settings", branch):
		frappe.delete_doc("ASN Stock Cap Settings", branch, force=True)
	frappe.get_doc(
		{
			"doctype": "ASN Stock Cap Settings",
			"branch": branch,
			"enabled": 1,
			"warehouses": [{"warehouse": po_item.warehouse}],
		}
	).insert(ignore_permissions=True)
	cap_qty = 4
	frappe.db.delete("ASN Item Branch Cap", {"branch": branch, "item": item_code})
	frappe.get_doc(
		{
			"doctype": "ASN Item Branch Cap",
			"branch": branch,
			"item": item_code,
			"max_qty": cap_qty,
		}
	).insert(ignore_permissions=True)
	if cint(already_full):
		_insert_cypress_asn(supplier=supplier.name, purchase_order=po, qty=cap_qty, submit=True)
	return {
		"portal_user": portal_user,
		"portal_password": portal_password,
		"purchase_order": po.name,
		"cap_qty": cap_qty,
	}
