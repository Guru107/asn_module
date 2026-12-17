import frappe


def execute():
	"""Tag the app's existing Notifications with its module, so an uninstall removes them.

	Setup skips a Notification that exists. Only the module is set, to keep a site's own edits.
	"""
	notification = frappe.qb.DocType("Notification")
	(
		frappe.qb.update(notification)
		.set(notification.module, "ASN Module")
		.where(notification.name.isin(["ASN Submitted", "Purchase Receipt Ready for Billing"]))
	).run()
