import frappe
from frappe.permissions import add_permission

from asn_module.custom_fields.gate_pass import setup as setup_gate_pass_fields
from asn_module.custom_fields.purchase_invoice import setup as setup_pi_fields
from asn_module.custom_fields.purchase_receipt import setup as setup_pr_fields
from asn_module.custom_fields.subcontracting_receipt import setup as setup_scr_fields
from asn_module.notifications.setup import create_notifications


def grant_stock_manager_branch_read() -> None:
	"""Stock Cap forms link to Branch, which gives read only by HR roles (docs/adr/0006)."""
	try:
		if frappe.db.exists("Custom DocPerm", {"parent": "Branch", "role": "Stock Manager", "permlevel": 0}):
			return
		add_permission("Branch", "Stock Manager", 0)
	except Exception as exc:
		raise RuntimeError(f"Could not grant Stock Manager read on Branch: {exc}") from exc


def after_install():
	setup_pr_fields()
	setup_gate_pass_fields()
	setup_scr_fields()
	setup_pi_fields()
	create_notifications()
	grant_stock_manager_branch_read()


def after_migrate():
	setup_pr_fields()
	setup_gate_pass_fields()
	setup_scr_fields()
	setup_pi_fields()
	# Idempotent by name; sites that installed before the templates existed pick them up here.
	create_notifications()
	grant_stock_manager_branch_read()
