# Stock Manager reads Branch through a Custom DocPerm

Stock Cap Settings and ASN Item Branch Cap link to Branch, and ERPNext gives Branch read only to HR User and HR Manager. A Stock Manager could not pick a Branch. `after_install` and `after_migrate` now call `frappe.permissions.add_permission("Branch", "Stock Manager", 0)` once, which creates a read-only Custom DocPerm. This is a maintainer-approved exception to the rule against Custom DocPerm.

## Considered Options

**A `DocPerm` fixture.** Rejected. ERPNext rewrites Branch's standard DocPerm rows when it syncs the doctype on migrate, so the grant would be lost.

**Document a manual Role Permission Manager step.** Rejected. Every new site would repeat it, and it was the cause of the issue.

**`ignore_user_permissions` on the Branch link.** Rejected. It weakens permission checks on the field instead of granting the one read that is missing.

## Consequences

Once Branch has Custom DocPerm rows, later ERPNext changes to Branch's standard permissions no longer apply on that site. Frappe copies the HR User and HR Manager rows into Custom DocPerm unchanged. The grant is read at permlevel 0 for Stock Manager only, and is not removed on uninstall.
