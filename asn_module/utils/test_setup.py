from __future__ import annotations

from collections.abc import Callable
from datetime import date
from importlib import import_module
from typing import TYPE_CHECKING
from unittest.mock import patch

import frappe

if TYPE_CHECKING:
	from frappe.model.document import Document

from asn_module.qr_engine.dispatch import FAILURE_LOG_JOB
from asn_module.qr_engine.scan_codes import purge_scan_codes_for_source
from asn_module.stock_cap.models import Breach

TEST_COMPANY_NAME = "_Test Company"
TEST_COMPANY_ABBR = "_TC"
TEST_SUPPLIER_GROUP = "_Test ASN Supplier Group"


def inline_enqueue_patcher():
	"""Run dispatch's failure-log job in the test transaction (a worker would commit); other jobs enqueue as usual."""
	real_enqueue = frappe.enqueue

	def run_job(method, *args, queue=None, **kwargs):
		if method != FAILURE_LOG_JOB:
			return real_enqueue(method, *args, queue=queue, **kwargs)
		frappe.get_attr(method)(**kwargs)

	return patch("frappe.enqueue", side_effect=run_job)


def ensure_leaf_supplier_group() -> str:
	"""A non-group Supplier Group for test suppliers; ERPNext refuses group-type ones."""
	if frappe.db.exists("Supplier Group", TEST_SUPPLIER_GROUP):
		return TEST_SUPPLIER_GROUP
	parent = frappe.db.get_value("Supplier Group", {"is_group": 1}, "name", order_by="lft asc")
	return (
		frappe.get_doc(
			{
				"doctype": "Supplier Group",
				"supplier_group_name": TEST_SUPPLIER_GROUP,
				"parent_supplier_group": parent,
				"is_group": 0,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def _get_erpnext_before_tests() -> Callable[[], None] | None:
	try:
		erpnext_setup_utils = import_module("erpnext.setup.utils")
	except ImportError:
		return None

	before_tests = getattr(erpnext_setup_utils, "before_tests", None)
	return before_tests if callable(before_tests) else None


def _fiscal_year_bounds(on: date) -> tuple[str, str]:
	"""The April-March fiscal year that contains ``on``; January to March belong to the previous year's."""
	start_year = on.year if on.month >= 4 else on.year - 1
	return f"{start_year}-04-01", f"{start_year + 1}-03-31"


def _bootstrap_erpnext_defaults_without_hook() -> None:
	if not frappe.db.exists("Company", {}):
		from frappe.desk.page.setup_wizard.setup_wizard import setup_complete
		from frappe.utils import now_datetime

		fy_start_date, fy_end_date = _fiscal_year_bounds(now_datetime().date())
		setup_complete(
			{
				"currency": "INR",
				"full_name": "Test User",
				"company_name": TEST_COMPANY_NAME,
				"timezone": "Asia/Kolkata",
				"company_abbr": TEST_COMPANY_ABBR,
				"industry": "Manufacturing",
				"country": "India",
				"fy_start_date": fy_start_date,
				"fy_end_date": fy_end_date,
				"language": "english",
				"company_tagline": "Testing",
				"email": "test@asn-module.local",
				"password": "test",
				"chart_of_accounts": "Standard",
			}
		)

	try:
		erpnext_setup_utils = import_module("erpnext.setup.utils")
	except ImportError:
		erpnext_setup_utils = None

	for fn_name in ("set_defaults_for_tests",):
		fn = getattr(erpnext_setup_utils, fn_name, None) if erpnext_setup_utils else None
		if callable(fn):
			fn()

	frappe.db.commit()  # nosemgrep: frappe-manual-commit - test bootstrap must persist baseline fixtures


def _ensure_company_defaults() -> None:
	company = TEST_COMPANY_NAME if frappe.db.exists("Company", TEST_COMPANY_NAME) else None
	if not company:
		company = frappe.db.get_value("Company", {}, "name", order_by="creation asc")
	if not company:
		return

	frappe.db.set_single_value("Global Defaults", "default_company", company)
	frappe.defaults.set_user_default("company", company)


def before_test_run() -> None:
	"""The ``before_tests`` hook: runs once per process, before tests are loaded."""
	# v15 test discovery auto-creates test records for every linked doctype of
	# each doctype test file; on multi-app dev sites that machinery needs
	# cross-app test accounts that do not exist (LinkValidationError). ASN tests
	# build their own fixtures, so skip it like india_compliance does. v16 ignores
	# the flag.
	frappe.flags.skip_test_records = True
	_ensure_test_baseline()


def before_tests() -> None:
	"""Ensure a deterministic ERPNext company baseline exists for ASN tests."""
	# Called from setUpClass, so the runner has finished loading tests: drop the
	# hook's flag so it cannot change what a test's own make_test_records does.
	frappe.flags.skip_test_records = False
	_ensure_test_baseline()


def _ensure_test_baseline() -> None:
	# exists(dt, None) is always None; {} asks for any row. A false miss here reruns the
	# bootstrap, whose commit persists whatever the calling test has created so far.
	if not frappe.db.exists("Company", {}) or not frappe.db.exists("Cost Center", {}):
		if erpnext_before_tests := _get_erpnext_before_tests():
			erpnext_before_tests()
		else:
			_bootstrap_erpnext_defaults_without_hook()

	_ensure_company_defaults()
	ensure_branch_dimension()


def ensure_branch_dimension() -> None:
	"""Make `Purchase Order.branch` and `Purchase Receipt.branch` exist.

	Those columns are not ours: ERPNext's Branch Accounting Dimension creates them as
	custom fields on every transaction doctype. Production has the dimension configured,
	and so do the dev benches, but a freshly-built CI site does not -- which is why the
	stock cap's branch tests passed locally for the whole build and only failed in CI.

	Fails open: a site without the Accounting Dimension doctype simply keeps no branch
	column, which is exactly the configuration the stock cap already skips.
	"""
	if not frappe.db.table_exists("Accounting Dimension"):
		return
	if frappe.db.exists("Accounting Dimension", {"document_type": "Branch"}):
		return
	if not frappe.db.exists("DocType", "Branch"):
		return

	dimension = frappe.get_doc({"doctype": "Accounting Dimension", "document_type": "Branch"})
	dimension.insert(ignore_permissions=True)

	# ERPNext only builds the per-doctype custom fields inline when frappe.in_test is set;
	# otherwise it enqueues them, and a CI run has no worker to pick that up. Build them
	# directly if the column we actually need did not appear.
	if not frappe.db.has_column("Purchase Order", "branch"):
		from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
			make_dimension_in_accounting_doctypes,
		)

		make_dimension_in_accounting_doctypes(doc=dimension)

	frappe.db.commit()  # nosemgrep: frappe-manual-commit - test bootstrap must persist baseline fixtures


def disable_hsn_validation() -> None:
	"""Disable india_compliance's HSN/SAC validation for the current test class.

	Fresh Items created via ``build_purchase_order_with_mandatory_fields()`` (or by hand)
	have no HSN/SAC code. india_compliance's ``Item.validate`` hook rejects that whenever
	the test company's country is India (as ``before_tests()`` sets it up here), which has
	nothing to do with whatever stock-cap behaviour is actually under test. ``--lightmode``
	skips the app-level ``before_tests`` hooks that would otherwise disable this, so
	disable it directly here.

	This bench's ``FrappeTestCase`` only rolls back at class teardown, not per test (see
	``frappe.deprecation_dumpster.FrappeTestCase.setUpClass``). Call this once from
	``setUpClass`` and rely on that class-level rollback to restore the setting -- do not
	attempt to restore it yourself, or you will re-enable HSN validation partway through a
	test class that still needs it disabled.
	"""
	if frappe.db.exists("DocType", "GST Settings"):
		frappe.db.set_single_value("GST Settings", "validate_hsn_code", 0)


def apply_purchase_order_site_requirements(po, *, tax_description: str):
	"""Fill Purchase Order fields this site marks mandatory, and only those.

	``custom_order_type`` and a ``taxes`` row are mandatory here because of Property
	Setters and Custom Fields imported from production. A site without those
	customisations leaves the document unchanged.
	"""
	order_type_field = po.meta.get_field("custom_order_type")
	if order_type_field and order_type_field.reqd and not po.get("custom_order_type"):
		po.custom_order_type = "Material"

	if not po.get("billing_address") and (address := ensure_company_billing_address(po.company)):
		po.billing_address = address

	taxes_field = po.meta.get_field("taxes")
	# Receipt-side requirement counts too: production POs carry the tax rows that
	# mapped receipts inherit, so a test PO must have one whenever the site forces
	# taxes onto Purchase Receipts.
	receipt_taxes_field = frappe.get_meta("Purchase Receipt").get_field("taxes")
	needs_taxes = (taxes_field and taxes_field.reqd) or (receipt_taxes_field and receipt_taxes_field.reqd)
	if needs_taxes and not po.get("taxes"):
		tax_account = frappe.db.get_value(
			"Account",
			{"company": po.company, "account_type": "Tax", "is_group": 0},
			"name",
			order_by="name asc",
		)
		if tax_account:
			po.append(
				"taxes",
				{
					"category": "Total",
					"add_deduct_tax": "Add",
					"charge_type": "Actual",
					"account_head": tax_account,
					"description": tax_description,
					"tax_amount": 0,
				},
			)
	return po


def build_purchase_order_with_mandatory_fields(
	create_purchase_order_fn, *, tax_description, do_not_submit=False, **kwargs
):
	"""Build a real Purchase Order fixture that satisfies this bench's mandatory fields.

	``create_purchase_order_fn`` is passed in rather than imported here so callers that
	need to route through a locally captured or ``unittest.mock.patch(..., side_effect=)``
	reference -- e.g. to transparently patch a module-global ``create_purchase_order`` --
	can do so without this helper importing ``test_asn`` (and risking an import cycle).

	:param tax_description: Description for the synthetic tax row, when one is needed.
		Callers should use a description that identifies which test suite created it.
	:param do_not_submit: When ``True``, insert but do not submit the Purchase Order.
	"""
	po = create_purchase_order_fn(do_not_save=True, **kwargs)
	apply_purchase_order_site_requirements(po, tax_description=tax_description)
	po.insert(ignore_permissions=True)
	if not do_not_submit:
		po.submit()
	return po


def delete_asns_with_items(item_codes: list[str]) -> None:
	"""Raw-delete ASNs carrying these items, with their Scan Codes.

	Raw deletes skip ASN's on-trash purge; without this, dispatch's failure-path
	commit can persist the delete and leave the Scan Codes orphaned.
	"""
	names = frappe.get_all("ASN Item", filters={"item_code": ["in", item_codes]}, pluck="parent")
	if not names:
		return
	for name in set(names):
		purge_scan_codes_for_source("ASN", name)
	frappe.db.delete("ASN Item", {"parent": ["in", names]})
	frappe.db.delete("ASN", {"name": ["in", names]})


def resolve_test_company() -> str:
	company = TEST_COMPANY_NAME if frappe.db.exists("Company", TEST_COMPANY_NAME) else None
	return (
		company
		or frappe.db.get_single_value("Global Defaults", "default_company")
		or frappe.db.get_value("Company", {}, "name", order_by="creation asc")
	)


def reset_test_item_stock_flags(item_code: str) -> None:
	"""Clear serial/batch flags a previous run or site import left on a test Item.

	``frappe.db.set_value`` bypasses Item validation on purpose (the flag has
	historical stock-ledger rows behind it) and invalidates the document cache
	itself; a broader ``frappe.clear_cache(doctype=...)`` here would bump the
	global metadata version mid-test and break meta-cold tests.
	"""
	frappe.db.set_value(
		"Item",
		item_code,
		{"has_serial_no": 0, "has_batch_no": 0},
		update_modified=False,
	)


def valid_hsn_code() -> str | None:
	"""An 8-digit GST HSN Code: india_compliance accepts that length at any ``min_hsn_digits``.

	The HSN master also holds 2- and 4-digit chapter headings, which its validation rejects.
	"""
	from frappe.query_builder.functions import Length

	hsn = frappe.qb.DocType("GST HSN Code")
	rows = frappe.qb.from_(hsn).select(hsn.name).where(Length(hsn.name) == 8).orderby(hsn.name).limit(1).run()
	return rows[0][0] if rows else None


def ensure_company_billing_address(company: str) -> str | None:
	"""The company's default Address, created from its GSTIN when it has none.

	india_compliance refuses a purchase document without a Company Billing Address once the
	company has a GSTIN. Production-clone benches import the company and its GSTIN but no
	Address records. Returns None on sites without india_compliance or without a GSTIN.
	"""
	if not frappe.get_meta("Company").has_field("gstin"):
		return None
	from erpnext.setup.doctype.company.company import get_default_company_address

	if address := get_default_company_address(company):
		return address
	gstin = frappe.db.get_value("Company", company, "gstin")
	if not gstin:
		return None

	from india_compliance.gst_india.constants import STATE_NUMBERS, STATE_PINCODE_MAPPING

	state = next((name for name, number in STATE_NUMBERS.items() if number == gstin[:2]), None)
	if not state:
		# A non-state GSTIN (e.g. 96-99): let india_compliance's own message name the gap.
		return None
	# A (low, high) prefix range, or a tuple of them for states with several.
	low = STATE_PINCODE_MAPPING[state][0]
	pincode_prefix = low[0] if isinstance(low, tuple) else low
	address = frappe.get_doc(
		{
			"doctype": "Address",
			"address_title": company,
			"address_type": "Billing",
			"address_line1": "E2E test billing address",
			"city": state,
			"state": state,
			"country": "India",
			# A pincode inside the state's range: india_compliance checks it.
			"pincode": f"{pincode_prefix}001",
			"gstin": gstin,
			"is_your_company_address": 1,
			"is_primary_address": 1,
			"links": [{"link_doctype": "Company", "link_name": company}],
		}
	)
	return address.insert(ignore_permissions=True).name


def apply_item_site_requirements(item):
	"""Fill Item fields this site requires, and only those.

	With india_compliance installed, ``Item.gst_hsn_code`` is validated (and
	production-clone sites also make it mandatory by Property Setter), and
	``item_tax_template`` is mandatory on purchase rows, which mapped PO->PR rows
	only carry when the Item has an Item Tax row. A site without those
	customisations leaves the document unchanged.
	"""
	if item.meta.has_field("gst_hsn_code") and not item.get("gst_hsn_code"):
		if hsn_code := valid_hsn_code():
			item.gst_hsn_code = hsn_code

	pr_item_template = frappe.get_meta("Purchase Receipt Item").get_field("item_tax_template")
	gst_site = frappe.get_meta("Item Tax Template").has_field("gst_treatment")
	if ((pr_item_template and pr_item_template.reqd) or gst_site) and not item.get("taxes"):
		filters = {"company": resolve_test_company(), "disabled": 0}
		if gst_site:
			# A taxable item would make india_compliance demand GST rows on every test PO.
			filters["gst_treatment"] = "Nil-Rated"
		template = frappe.db.get_value("Item Tax Template", filters, "name", order_by="name asc")
		if template:
			item.append("taxes", {"item_tax_template": template})
	return item


def apply_bom_site_requirements(bom: Document) -> Document:
	"""Fill BOM fields this site marks mandatory, and only those.

	Production-clone sites add a mandatory ``custom_operation`` Link to Operation.
	"""
	operation_field = bom.meta.get_field("custom_operation")
	if operation_field and operation_field.reqd and not bom.get("custom_operation"):
		bom.custom_operation = frappe.db.get_value("Operation", {}, "name", order_by="name asc") or (
			frappe.get_doc({"doctype": "Operation", "__newname": "_Test ASN Operation"})
			.insert(ignore_permissions=True)
			.name
		)
	return bom


def apply_receipt_site_requirements(receipt):
	"""Fill Purchase Receipt fields this site marks mandatory, and only those.

	``custom_fiscal_year`` (Custom Field, reqd) carries a stale default after a
	fiscal-year rollover on production-clone sites, and ``taxes`` is mandatory
	via Property Setter. A site without those customisations leaves the
	document unchanged.
	"""
	from asn_module.handlers.utils import apply_site_document_requirements

	apply_site_document_requirements(receipt)
	return receipt


def ensure_receipt_type_field() -> bool:
	"""Create the site-only ``custom_purchase_receipt_type`` field if missing; return whether it was created.

	Mirrors the production field, including its "Job" default. Adding a column commits, so the
	caller deletes the field itself when it must not outlive the run.
	"""
	if frappe.get_meta("Purchase Receipt").has_field("custom_purchase_receipt_type"):
		return False
	from frappe.custom.doctype.custom_field.custom_field import create_custom_field

	create_custom_field(
		"Purchase Receipt",
		{
			"fieldname": "custom_purchase_receipt_type",
			"fieldtype": "Select",
			"label": "Purchase Receipt Type",
			"options": "Job\nMaterial\nService",
			"default": "Job",
			"insert_after": "supplier",
		},
	)
	return True


def message_log_text() -> str:
	"""Flatten Frappe's message log the way a save warning and a submit block are asserted."""
	return " ".join(str(entry) for entry in frappe.local.message_log or [])


def make_test_breach(
	*,
	branch: str = "Mumbai",
	item_code: str = "WIDGET",
	row_idxs: tuple[int, ...] = (1,),
	on_hand: float = 95.0,
	in_transit: float = 0.0,
	incoming: float = 20.0,
	cap: float = 100.0,
) -> Breach:
	"""Build a real ``Breach`` for tests that stub a breach-producing function's return value.

	Three call sites (the ASN controller, the Purchase Receipt handler, and the supplier
	portal's bulk upload path) each hand-rolled an identical ``SimpleNamespace`` standing in
	for a ``Breach``, and all three had drifted: none of them set ``baseline``, a field
	``models.Breach`` gained when a float-precision bug in ``allowed_qty`` was fixed. A
	``SimpleNamespace`` cannot catch that kind of drift -- it accepts whatever attributes are
	handed to it, dataclass or no. A real ``Breach`` can: construction itself fails the
	moment a field is renamed, added, or removed, so this fixture cannot go stale the way the
	three copies it replaces did.

	``baseline`` and ``projected`` are derived the same way ``evaluate()`` derives them
	(``baseline = on_hand + in_transit``; ``projected = baseline + incoming``), so
	``allowed_qty`` -- a computed property on ``Breach``, not a field a caller can just
	declare -- comes out consistent with the rest of the fixture rather than needing to be
	hand-computed and passed in separately, the way the old fixtures did.
	"""
	baseline = on_hand + in_transit
	projected = baseline + incoming
	return Breach(
		branch=branch,
		item_code=item_code,
		row_idxs=row_idxs,
		on_hand=on_hand,
		in_transit=in_transit,
		baseline=baseline,
		incoming=incoming,
		projected=projected,
		cap=cap,
	)
