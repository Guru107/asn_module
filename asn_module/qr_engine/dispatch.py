import frappe
from frappe import _
from frappe.model.document import Document
from frappe.rate_limiter import rate_limit
from frappe.utils import cint

from asn_module.qr_engine.scan_codes import (
	claim_scan_code_for_single_use,
	get_scan_code_doc,
	is_single_use_action,
	normalize_scan_code,
	record_successful_scan,
	validate_scan_code_row,
)
from asn_module.setup_actions import get_action


class ActionNotFoundError(frappe.ValidationError):
	pass


class PermissionDeniedError(frappe.PermissionError):
	pass


class ScanCodeNotFoundError(frappe.ValidationError):
	pass


def _resolve_action(action_key: str) -> dict:
	action = get_action(action_key)
	if not action:
		raise ActionNotFoundError(f"Unknown QR action: {action_key}")
	return action


def _check_permission(allowed_roles: list[str]) -> None:
	user_roles = frappe.get_roles()
	if any(role in user_roles for role in allowed_roles):
		return

	raise PermissionDeniedError(
		f"You do not have permission to perform this action. Required roles: {', '.join(allowed_roles)}"
	)


def _validate_source_doctype(expected_source_doctype: str, actual_source_doctype: str) -> None:
	if expected_source_doctype == actual_source_doctype:
		return

	raise ActionNotFoundError(
		f"QR action source doctype mismatch: expected {expected_source_doctype}, got {actual_source_doctype}"
	)


def _validate_handler_result(handler_result: object) -> dict:
	if not isinstance(handler_result, dict):
		raise frappe.ValidationError("Invalid handler result: expected a dict")

	required_keys = ("doctype", "name", "url")
	missing_keys = [key for key in required_keys if not handler_result.get(key)]
	if missing_keys:
		raise frappe.ValidationError(f"Invalid handler result: missing {', '.join(missing_keys)}")

	return handler_result


def _get_failure_log_identity(source_doctype: str | None, source_name: str | None) -> tuple[str, str]:
	try:
		if source_doctype and source_name and frappe.db.exists("DocType", source_doctype):
			if frappe.db.exists(source_doctype, source_name):
				return source_doctype, source_name
	except Exception:
		pass

	user = frappe.session.user or "Administrator"
	return "User", user


def _log_scan(
	*,
	action: str,
	source_doctype: str,
	source_name: str,
	result: str,
	device_info: str,
	scan_code: str | None = None,
	result_doctype: str | None = None,
	result_name: str | None = None,
	error_message: str | None = None,
) -> None:
	# ignore_links: a concurrent scan's receipt is found by the handler's locking read but not by the
	# link check's older snapshot; this system log row must not fail the scan over it.
	frappe.get_doc(
		{
			"doctype": "Scan Log",
			"action": action,
			"source_doctype": source_doctype,
			"source_name": source_name,
			"scan_code": scan_code,
			"device_info": device_info,
			"result": result,
			"result_doctype": result_doctype,
			"result_name": result_name,
			"error_message": error_message,
		}
	).insert(ignore_permissions=True, ignore_links=True)


def _call_handler(handler_method: str, source_doctype: str, source_name: str, payload: dict) -> dict:
	module_path, method_name = handler_method.rsplit(".", 1)
	module = frappe.get_module(module_path)
	handler_fn = getattr(module, method_name)
	return handler_fn(source_doctype=source_doctype, source_name=source_name, payload=payload)


DISPATCH_SAVEPOINT = "qr_scan_dispatch"


def _rollback_to_dispatch_savepoint() -> None:
	"""Undo a failed handler's partial writes and the scan-code claim.

	Dispatch never commits, so the request's own rollback is the backstop if this fails.
	"""
	try:
		frappe.db.rollback(save_point=DISPATCH_SAVEPOINT)
	except Exception:
		frappe.log_error(
			title="QR dispatch: failed to roll back partial handler writes",
			message=frappe.get_traceback(),
		)


FAILURE_LOG_JOB = "asn_module.qr_engine.dispatch.record_failed_scan"


def record_failed_scan(
	action: str,
	source_doctype: str | None,
	source_name: str | None,
	device_info: str,
	scan_code: str | None,
	error_message: str,
) -> None:
	"""Background job: write the Failure Scan Log in its own transaction.

	The failed request rolls back, so the log cannot be written inside it.
	"""
	failure_source_doctype, failure_source_name = _get_failure_log_identity(source_doctype, source_name)
	_log_scan(
		action=action,
		source_doctype=failure_source_doctype,
		source_name=failure_source_name,
		result="Failure",
		device_info=device_info,
		scan_code=scan_code,
		error_message=error_message,
	)


def _latest_success_document(
	action_key: str,
	source_doctype: str,
	source_name: str,
	scan_code: str,
):
	"""Most recent document a successful scan of this code opened, if it still exists."""
	logs = frappe.get_all(
		"Scan Log",
		filters={
			"action": action_key,
			"source_doctype": source_doctype,
			"source_name": source_name,
			"scan_code": scan_code,
			"result": "Success",
			"result_doctype": ("is", "set"),
			"result_name": ("is", "set"),
		},
		fields=["result_doctype", "result_name"],
		order_by="creation desc",
		limit=5,
	)
	for log in logs:
		try:
			if not frappe.db.exists(log["result_doctype"], log["result_name"]):
				continue
			return frappe.get_doc(log["result_doctype"], log["result_name"])
		except (frappe.DoesNotExistError, frappe.PermissionError, ImportError):
			continue
		except Exception:
			frappe.log_error(
				frappe.get_traceback(),
				_("Failed to resolve existing result from Scan Log"),
			)
			raise
	return None


def _record_reopened_scan(scan_doc, action_key, source_doctype, source_name, device_info, result) -> None:
	record_successful_scan(scan_doc.name, action_key)
	_log_scan(
		action=action_key,
		source_doctype=source_doctype,
		source_name=source_name,
		result="Success",
		device_info=device_info,
		scan_code=scan_doc.name,
		result_doctype=result["doctype"],
		result_name=result["name"],
	)


def _is_cancelled(doc) -> bool:
	docstatus = frappe.db.get_value(doc.doctype, doc.name, "docstatus")
	return cint(docstatus if docstatus is not None else getattr(doc, "docstatus", 0)) == 2


def _payload_from_scan_code_registry(scan_doc: Document, device_info: str) -> dict:
	return {
		"action": scan_doc.action_key,
		"source_doctype": scan_doc.source_doctype,
		"source_name": scan_doc.source_name,
		"created_at": str(scan_doc.generated_on or ""),
		"created_by": scan_doc.generated_by or "",
		"device_info": device_info,
		"scan_code": scan_doc.name,
	}


# 120/min per IP: far above a station's scan rate, low enough to stop a failure-log flood.
DISPATCH_RATE_LIMIT = 120
DISPATCH_RATE_WINDOW_SECONDS = 60


@frappe.whitelist(allow_guest=False, methods=["POST"])
@rate_limit(limit=DISPATCH_RATE_LIMIT, seconds=DISPATCH_RATE_WINDOW_SECONDS)
def dispatch(code: str | None = None, device_info: str = "Desktop") -> dict:
	"""Resolve a short scan ``code`` (URL param or raw) and run the registered handler."""
	# Before any Scan Log: portal users must not be able to write rows.
	if frappe.get_cached_value("User", frappe.session.user, "user_type") != "System User":
		frappe.throw(_("Only desk users can scan codes."), frappe.PermissionError)

	if not code:
		code = frappe.form_dict.get("code")

	raw_input = (code or "").strip()
	normalized = normalize_scan_code(raw_input)

	action_key = "unknown"
	source_doctype = None
	source_name = None
	scan_code_name = None
	handler_savepoint_taken = False

	try:
		if not normalized:
			if raw_input:
				raise ScanCodeNotFoundError(_("Unknown or invalid scan code."))
			raise ScanCodeNotFoundError(_("Missing scan code."))

		scan_doc = get_scan_code_doc(normalized)
		if not scan_doc:
			raise ScanCodeNotFoundError(_("Unknown or invalid scan code."))

		scan_code_name = scan_doc.name
		action_key = scan_doc.action_key
		source_doctype = scan_doc.source_doctype
		source_name = scan_doc.source_name

		action = _resolve_action(action_key)
		_validate_source_doctype(action["source_doctype"], source_doctype)
		_check_permission(action["allowed_roles"])
		# Roles alone ignore User Permissions (e.g. Company); handlers insert as this user.
		frappe.has_permission(source_doctype, "read", source_name, throw=True)

		if action["source_doctype"] == "ASN":
			# The ASN handler reopens its own draft. A Used code is not rejected here.
			if scan_doc.status != "Used":
				validate_scan_code_row(scan_doc, action_key)
		elif scan_doc.status == "Used":
			# Looked up first: the document this code opened may be cancelled, deleted or a leftover
			# draft, while an amendment or one made by hand took its place.
			find_existing = action.get("find_existing")
			existing_result = frappe.get_attr(find_existing)(source_name) if find_existing else None
			if not existing_result:
				logged = _latest_success_document(action_key, source_doctype, source_name, scan_doc.name)
				if logged is not None and not _is_cancelled(logged):
					logged.check_permission("read")
					existing_result = {
						"doctype": logged.doctype,
						"name": logged.name,
						"url": logged.get_url(),
						"message": _("Existing {0} {1} opened").format(logged.doctype, logged.name),
					}
			if existing_result:
				_record_reopened_scan(
					scan_doc,
					action_key,
					source_doctype,
					source_name,
					device_info,
					existing_result,
				)
				return {
					"success": True,
					"action": action_key,
					**existing_result,
				}
			validate_scan_code_row(scan_doc, action_key)
		else:
			validate_scan_code_row(scan_doc, action_key)

		payload = _payload_from_scan_code_registry(scan_doc, device_info)

		# On handler error the except path rolls back to this savepoint, undoing the
		# handler's partial writes and the scan-code claim.
		frappe.db.savepoint(DISPATCH_SAVEPOINT)
		handler_savepoint_taken = True

		if is_single_use_action(action_key, action["source_doctype"]):
			claim_scan_code_for_single_use(scan_doc.name)

		handler_result = _validate_handler_result(
			_call_handler(action["handler"], source_doctype, source_name, payload)
		)

		record_successful_scan(scan_doc.name, action_key)

		if handler_result.get("doctype") != "Scan Log":
			_log_scan(
				action=action_key,
				source_doctype=source_doctype,
				source_name=source_name,
				result="Success",
				device_info=device_info,
				scan_code=scan_doc.name,
				result_doctype=handler_result.get("doctype"),
				result_name=handler_result.get("name"),
			)

		return {
			"success": True,
			"action": action_key,
			"doctype": handler_result["doctype"],
			"name": handler_result["name"],
			"url": handler_result["url"],
			"message": handler_result.get("message", ""),
		}
	except Exception as exc:
		if handler_savepoint_taken:
			_rollback_to_dispatch_savepoint()
		# Not enqueue_after_commit: the request rolls back, which would drop the job.
		frappe.enqueue(
			FAILURE_LOG_JOB,
			queue="short",
			action=action_key,
			source_doctype=source_doctype,
			source_name=source_name,
			device_info=device_info,
			scan_code=scan_code_name,
			error_message=str(exc),
		)
		if isinstance(exc, frappe.QueryDeadlockError):
			# Lost a lock race with another scan or save (deadlock, or MariaDB 11.6+ snapshot
			# isolation). Nothing was saved; a rescan reads the winner's committed draft.
			frappe.throw(
				_("This code was being processed by another scan or save. Scan it again."),
				title=_("Scan Again"),
			)
		raise
