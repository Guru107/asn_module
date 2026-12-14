import frappe


def execute():
	"""Delete the Scan Code fields of the outward documents: the Scan Chain starts at the ASN."""
	for doctype in ("Subcontracting Order", "Stock Entry"):
		name = frappe.db.get_value("Custom Field", {"dt": doctype, "fieldname": "scan_code"})
		if name:
			frappe.delete_doc("Custom Field", name, ignore_permissions=True, force=True)
