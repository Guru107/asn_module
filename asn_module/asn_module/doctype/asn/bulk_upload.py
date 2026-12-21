from __future__ import annotations

import frappe
from frappe import _

from asn_module.templates.pages.asn_new_services import (
	BULK_CSV_HEADERS,
	PortalValidationError,
	bounded_warnings,
	create_bulk_asns_for_supplier,
	parse_bulk_csv_content,
)


@frappe.whitelist(methods=["GET"])
def get_bulk_csv_headers() -> list[str]:
	_require_desk_bulk_permissions()
	return BULK_CSV_HEADERS


@frappe.whitelist(methods=["POST"])
def create_from_csv_file(file_url: str, supplier: str) -> dict:
	_require_desk_bulk_permissions()
	if not (file_url or "").strip():
		frappe.throw(_("Upload a CSV file before creating ASNs."), frappe.ValidationError)
	if not (supplier or "").strip():
		frappe.throw(_("Supplier is required."), frappe.ValidationError)

	try:
		rows = parse_bulk_csv_content(_read_file_content(file_url))
		asn_names, warnings = create_bulk_asns_for_supplier(supplier, rows)
	except PortalValidationError as exc:
		frappe.throw(_format_validation_errors(exc.errors), frappe.ValidationError)

	return {
		"asn_names": asn_names,
		"created_count": len(asn_names),
		"warnings": bounded_warnings(warnings),
	}


def _require_desk_bulk_permissions():
	if frappe.has_permission("ASN", "create") and frappe.has_permission("ASN", "submit"):
		return
	frappe.throw(
		_("You need create and submit permission on ASN to use bulk upload."), frappe.PermissionError
	)


def _read_file_content(file_url: str) -> bytes:
	# Several File rows can share one URL (same file attached from different
	# places); check permission per row and use the first the caller may read,
	# newest first, instead of whichever an arbitrary first match returns.
	file_names = frappe.get_all(
		"File", filters={"file_url": file_url}, pluck="name", order_by="creation desc"
	)
	if not file_names:
		frappe.throw(
			_("Uploaded file {0} was not found. Please re-upload the CSV.").format(file_url),
			frappe.ValidationError,
		)
	for file_name in file_names:
		file_doc = frappe.get_doc("File", file_name)
		if frappe.has_permission("File", "read", doc=file_doc):
			break
	else:
		# Never echo the file URL, name, or any content back: the caller may not read it.
		frappe.throw(
			_("You do not have permission to read the uploaded file. Please re-upload the CSV."),
			frappe.PermissionError,
		)
	content = file_doc.get_content()
	if isinstance(content, bytes):
		return content
	return (content or "").encode()


def _format_validation_errors(errors: list[dict]) -> str:
	messages = []
	for error in errors:
		message = (error.get("message") or "").strip()
		if message:
			messages.append(message)
	if not messages:
		return _("Bulk upload failed. No ASNs created.")
	return "<br>".join(frappe.utils.escape_html(message) for message in messages)
