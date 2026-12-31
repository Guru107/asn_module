from __future__ import annotations

import csv
import io
from collections import Counter
from dataclasses import dataclass, replace

import frappe
from dateutil import parser as date_parser
from frappe import _
from frappe.utils import escape_html, flt

from asn_module.asn_module.doctype.asn.asn import (
	items_tracked_by_batch,
	over_receipt_allowance_qty,
	remaining_qty_by_purchase_order_item,
	remaining_qty_by_subcontracting_order_item,
)
from asn_module.handlers.purchase_receipt import batch_key
from asn_module.stock_cap.api import breaches_for_asn_rows
from asn_module.stock_cap.messages import format_breaches, may_see_stock_figures
from asn_module.stock_cap.precision import flt_qty
from asn_module.templates.pages.asn import (
	get_open_purchase_orders_for_supplier,
	get_open_subcontracting_orders_for_supplier,
)

MAX_BULK_ROWS = 5000
MAX_BULK_INVOICES = 500
# Errors, and warnings, shown for one upload; the rest are summed up in one line.
MAX_BULK_ERRORS = 50
BULK_ASN_JOB = "asn_module.templates.pages.asn_new_services.create_bulk_asns_job"
# Seconds: up to MAX_BULK_INVOICES drafts, at most ~6 s each.
BULK_ASN_JOB_TIMEOUT = MAX_BULK_INVOICES * 6
# The template's order: what every row needs comes first. An upload may use any order.
BULK_CSV_HEADERS = [
	"supplier_invoice_no",
	"purchase_order",
	"subcontracting_order",
	"item_code",
	"sr_no",
	"batch_no",
	"qty",
	"rate",
	"supplier_invoice_date",
	"supplier_invoice_amount",
	"expected_delivery_date",
	"vehicle_number",
	"transporter_name",
	"driver_contact",
	"lr_no",
	"lr_date",
]
INVOICE_GROUP_FIELDS = (
	"supplier_invoice_date",
	"expected_delivery_date",
	"lr_no",
	"lr_date",
	"transporter_name",
	"vehicle_number",
	"driver_contact",
	"supplier_invoice_amount",
)


@dataclass
class PortalValidationError(Exception):
	errors: list[dict]

	def __str__(self):
		return "\n".join(error.get("message", "") for error in self.errors)


@dataclass(frozen=True)
class ParsedSingleRow:
	row_number: int
	purchase_order: str
	sr_no: str
	item_code: str
	uom: str
	qty: float
	rate: float | None = None
	batch_no: str = ""


@dataclass(frozen=True)
class ParsedBulkRow:
	"""One CSV row. A blank text cell is "", a blank invoice amount is 0, a blank qty or rate is None."""

	row_number: int
	supplier_invoice_no: str
	supplier_invoice_date: str
	expected_delivery_date: str
	lr_no: str
	lr_date: str
	transporter_name: str
	vehicle_number: str
	driver_contact: str
	supplier_invoice_amount: float
	purchase_order: str
	sr_no: str
	item_code: str
	qty: float | None
	rate: float | None
	subcontracting_order: str = ""
	batch_no: str = ""

	@property
	def order(self) -> str:
		return self.purchase_order or self.subcontracting_order


def error_entry(
	*,
	message: str,
	row_number: int | None = None,
	field: str | None = None,
	invoice_no: str | None = None,
) -> dict:
	return {
		"row_number": row_number,
		"invoice_no": invoice_no,
		"field": field,
		"message": message,
	}


def get_supplier_open_purchase_orders(supplier: str, names: list[str]) -> dict[str, frappe._dict]:
	open_purchase_orders = get_open_purchase_orders_for_supplier(supplier, names=names)
	return {row.name: row for row in open_purchase_orders}


def parse_bulk_csv_content(content: bytes) -> list[ParsedBulkRow]:
	try:
		text = content.decode("utf-8-sig")
	except UnicodeDecodeError as exc:
		raise PortalValidationError([error_entry(field="items_csv", message=str(exc))]) from exc

	reader = csv.DictReader(io.StringIO(text))
	_validate_csv_headers(reader.fieldnames or [])

	rows: list[ParsedBulkRow] = []
	errors: list[dict] = []
	for line_no, raw in enumerate(reader, start=2):
		if line_no - 1 > MAX_BULK_ROWS:
			_raise_too_many_rows()
		try:
			rows.append(_parse_bulk_row(raw, line_no))
		except PortalValidationError as exc:
			errors.extend(exc.errors)

	if errors:
		raise PortalValidationError(bounded_errors(errors))
	return rows


def _validate_csv_headers(headers: list[str]) -> None:
	"""Only the known columns, each once. Their order is free and the optional ones may be left out."""
	problems = []
	unknown = [header or _("(blank)") for header in headers if header not in BULK_CSV_HEADERS]
	if unknown:
		problems.append(
			_("Unknown CSV columns: {0}. Use only: {1}").format(
				", ".join(unknown), ", ".join(BULK_CSV_HEADERS)
			)
		)
	repeated = sorted({header for header in headers if header and headers.count(header) > 1})
	if repeated:
		problems.append(_("Repeated CSV columns: {0}").format(", ".join(repeated)))
	missing = [field for field in ("supplier_invoice_no", "item_code") if field not in headers]
	if "purchase_order" not in headers and "subcontracting_order" not in headers:
		missing.append(_("purchase_order or subcontracting_order"))
	if missing:
		problems.append(_("Missing CSV columns: {0}").format(", ".join(missing)))
	if problems:
		raise PortalValidationError([error_entry(field="items_csv", message=text) for text in problems])


def _parse_bulk_row(raw: dict, line_no: int) -> ParsedBulkRow:
	cells = {field: (raw.get(field) or "").strip() for field in BULK_CSV_HEADERS}
	invoice_no = cells["supplier_invoice_no"]
	missing = [field for field in ("supplier_invoice_no", "item_code") if not cells[field]]
	if not cells["purchase_order"] and not cells["subcontracting_order"]:
		missing.append(_("purchase_order or subcontracting_order"))
	if missing:
		raise _row_error(
			line_no,
			"row",
			invoice_no or None,
			_("Row {0}: Missing required fields: {1}.").format(line_no, ", ".join(missing)),
		)
	if cells["purchase_order"] and cells["subcontracting_order"]:
		raise _row_error(
			line_no,
			"row",
			invoice_no,
			_("Row {0}: enter a purchase_order or a subcontracting_order, not both.").format(line_no),
		)
	for doctype, field in (
		("ASN", "supplier_invoice_no"),
		("ASN", "lr_no"),
		("ASN", "transporter_name"),
		("ASN", "vehicle_number"),
		("ASN", "driver_contact"),
		("ASN Item", "batch_no"),
	):
		_validate_length(
			cells[field], doctype=doctype, field=field, row_number=line_no, invoice_no=invoice_no
		)

	at = {"row_number": line_no, "invoice_no": invoice_no}
	values = {
		"qty": parse_positive_qty(cells["qty"], field="qty", **at) if cells["qty"] else None,
		"rate": parse_optional_non_negative_rate(cells["rate"], field="rate", **at),
		"supplier_invoice_amount": parse_optional_non_negative_rate(
			cells["supplier_invoice_amount"], field="supplier_invoice_amount", **at
		)
		or 0.0,
	}
	for field in ("supplier_invoice_date", "expected_delivery_date", "lr_date"):
		values[field] = parse_optional_date(cells[field], field=field, **at)
	return ParsedBulkRow(row_number=line_no, **{**cells, **values})


def bounded_warnings(warnings: list[str]) -> list[str]:
	"""Keep the first MAX_BULK_ERRORS warnings and say how many more there were."""
	if len(warnings) <= MAX_BULK_ERRORS:
		return warnings
	hidden = len(warnings) - MAX_BULK_ERRORS
	return [*warnings[:MAX_BULK_ERRORS], _("{0} more warnings are not shown.").format(hidden)]


def bounded_errors(errors: list[dict]) -> list[dict]:
	"""Keep the first MAX_BULK_ERRORS errors and say how many more there were."""
	if len(errors) <= MAX_BULK_ERRORS:
		return errors
	hidden = len(errors) - MAX_BULK_ERRORS
	return [
		*errors[:MAX_BULK_ERRORS],
		error_entry(
			field="bulk",
			message=_("{0} more errors are not shown. Fix the errors above and upload again.").format(hidden),
		),
	]


def validate_supplier_invoices_not_reused(
	supplier: str, invoice_numbers: list[str], exclude_asn_name: str | None = None
):
	"""Raise PortalValidationError if any invoice number is already on a non-cancelled ASN.

	``exclude_asn_name`` is the draft being resumed. The ASN controller already ignores
	that document in its own uniqueness check. This gate has to do the same, or the
	supplier cannot submit the draft under the invoice number already stored on it.

	One batched query for the whole list; a bulk CSV can carry 500 invoice numbers.
	"""
	requested = [inv for raw in invoice_numbers if (inv := (raw or "").strip())]
	if not requested:
		return
	filters = {
		"supplier": supplier,
		"supplier_invoice_no": ("in", sorted(set(requested))),
		"docstatus": ("!=", 2),
	}
	if exclude_asn_name:
		filters["name"] = ("!=", exclude_asn_name)
	reused = set(frappe.get_all("ASN", filters=filters, pluck="supplier_invoice_no"))
	errors: list[dict] = []
	for inv in requested:
		if inv not in reused:
			continue
		errors.append(
			error_entry(
				invoice_no=inv,
				field="supplier_invoice_no",
				message=_(
					"Supplier invoice number {0} is already used on another notice. "
					"Use a different number, or cancel that notice from your ASN list if it is still submitted "
					"and no purchase receipt has been created yet."
				).format(inv),
			)
		)
	if errors:
		raise PortalValidationError(errors)


def validate_selected_purchase_orders(
	*,
	supplier: str,
	selected_purchase_orders: list[str],
	field: str = "purchase_order",
):
	if not selected_purchase_orders:
		raise PortalValidationError(
			[
				error_entry(
					field=field,
					message=_("Select at least one open Purchase Order."),
				)
			]
		)

	open_po_map = get_supplier_open_purchase_orders(supplier, selected_purchase_orders)
	invalid = sorted(po for po in selected_purchase_orders if po not in open_po_map)
	if invalid:
		raise PortalValidationError(
			[
				error_entry(
					field=field,
					message=_("Only open Purchase Orders can be selected. Invalid selections: {0}").format(
						", ".join(invalid)
					),
				)
			]
		)

	return open_po_map


def parse_number(value: str, *, row_number: int, field: str, invoice_no: str | None = None) -> float:
	"""flt() turns text into 0; only let it through when the text really is a number."""
	text = (value or "").strip()
	number = flt(text)
	if number == 0 and not _is_zero(text):
		raise PortalValidationError(
			[
				error_entry(
					row_number=row_number,
					field=field,
					invoice_no=invoice_no,
					message=_("Row {0}: {1} is not a number.").format(row_number, field),
				)
			]
		)
	return number


def _row_error(row_number: int, field: str, invoice_no: str | None, message: str) -> PortalValidationError:
	return PortalValidationError(
		[error_entry(row_number=row_number, field=field, invoice_no=invoice_no, message=message)]
	)


def parse_optional_date(value: str | None, *, row_number: int, field: str, invoice_no: str | None) -> str:
	"""Blank stays blank; anything else must be a date, returned as ISO so the DB never sees raw text."""
	text = (value or "").strip()
	if not text:
		return ""
	try:
		# Same parse as frappe getdate, minus its frappe.throw (which queues a stray popup message).
		return date_parser.parse(text, dayfirst=False).date().isoformat()
	except (ValueError, OverflowError):
		raise _row_error(
			row_number, field, invoice_no, _("Row {0}: {1} is not a valid date.").format(row_number, field)
		) from None


def _validate_length(value: str, *, doctype: str, field: str, row_number: int, invoice_no: str) -> None:
	max_length = frappe.get_meta(doctype).get_field(field).length or 140  # Data default
	if len(value) > max_length:
		raise _row_error(
			row_number,
			field,
			invoice_no,
			_("Row {0}: {1} is longer than {2} characters.").format(row_number, field, max_length),
		)


def _is_zero(text: str) -> bool:
	try:
		return float(text.replace(",", "")) == 0
	except ValueError:
		return False


def parse_positive_qty(value: str, *, row_number: int, field: str, invoice_no: str | None = None) -> float:
	qty = parse_number(value, row_number=row_number, field=field, invoice_no=invoice_no)
	if qty > 0:
		return qty
	raise PortalValidationError(
		[
			error_entry(
				row_number=row_number,
				field=field,
				invoice_no=invoice_no,
				message=_("Row {0}: qty must be greater than 0.").format(row_number),
			)
		]
	)


def parse_non_negative_rate(
	value: str, *, row_number: int, field: str, invoice_no: str | None = None
) -> float:
	rate = parse_number(value, row_number=row_number, field=field, invoice_no=invoice_no)
	if rate >= 0:
		return rate
	raise PortalValidationError(
		[
			error_entry(
				row_number=row_number,
				field=field,
				invoice_no=invoice_no,
				message=_("Row {0}: {1} cannot be negative.").format(row_number, field),
			)
		]
	)


def parse_optional_non_negative_rate(
	value: str | None, *, row_number: int, field: str, invoice_no: str | None = None
) -> float | None:
	if not (value or "").strip():
		return None
	return parse_non_negative_rate(
		(value or "").strip(), row_number=row_number, field=field, invoice_no=invoice_no
	)


def fetch_purchase_order_items(
	purchase_orders: list[str],
	exclude_asn_name: str | None = None,
) -> tuple[dict[tuple[str, str], list[frappe._dict]], dict[str, float | None]]:
	if not purchase_orders:
		return {}, {}

	rows = frappe.get_all(
		"Purchase Order Item",
		filters={"parent": ["in", purchase_orders]},
		fields=["name", "parent", "idx", "item_code", "uom", "rate", "qty"],
		limit_page_length=0,
	)
	po_item_qty_by_name = {row.name: flt(row.qty) for row in rows}
	remaining_qty_by_name = remaining_qty_by_purchase_order_item(
		po_item_qty_by_name, exclude_asn_name=exclude_asn_name
	)

	rows_by_key: dict[tuple[str, str], list[frappe._dict]] = {}
	for row in rows:
		sr_no = str(row.idx).strip()
		rows_by_key.setdefault((row.parent, sr_no), []).append(row)

	return rows_by_key, remaining_qty_by_name


def fetch_subcontracting_order_items(
	subcontracting_orders: list[str],
) -> tuple[dict[tuple[str, str], list[frappe._dict]], dict[str, float | None]]:
	"""The same two dicts as ``fetch_purchase_order_items``, for Subcontracting Orders."""
	if not subcontracting_orders:
		return {}, {}

	rows = frappe.get_all(
		"Subcontracting Order Item",
		filters={"parent": ["in", subcontracting_orders]},
		fields=["name", "parent", "idx", "item_code", "stock_uom as uom", "rate", "qty", "received_qty"],
		limit_page_length=0,
	)
	rows_by_key = {(row.parent, str(row.idx)): [row] for row in rows}
	return rows_by_key, remaining_qty_by_subcontracting_order_item(rows)


def resolve_order_line(
	*,
	order: str,
	sr_no: str,
	item_code: str,
	row_number: int,
	invoice_no: str | None,
	rows_by_key: dict[tuple[str, str], list[frappe._dict]],
) -> frappe._dict:
	"""The order line whose row number is ``sr_no``. Its item must be the one the row names."""
	candidates = rows_by_key.get((order, sr_no), [])
	if len(candidates) != 1:
		message = _("Row {0}: {1} has no line with sr_no {2}.")
		if candidates:
			message = _("Row {0}: {1} has more than one line with sr_no {2}.")
		raise _row_error(row_number, "sr_no", invoice_no, message.format(row_number, order, sr_no))

	row = candidates[0]
	if (row.item_code or "").strip() != item_code.strip():
		raise _row_error(
			row_number,
			"item_code",
			invoice_no,
			_("Row {0}: item_code {1} does not match {2}, the item on sr_no {3} of {4}.").format(
				row_number, item_code, row.item_code, sr_no, order
			),
		)
	return row


def validate_qty_within_remaining(
	*,
	purchase_order_item: str,
	qty: float,
	row_number: int,
	invoice_no: str | None,
	remaining_qty_by_name: dict[str, float | None],
):
	remaining = remaining_qty_by_name.get(purchase_order_item, 0)
	if remaining is None or qty <= flt(remaining):
		return
	# A Stock Cap refusal explains the excess better than the Remaining Qty figure, so it wins.
	cap_message = _stock_cap_refusal_for_po_item(
		purchase_order_item=purchase_order_item,
		qty=qty,
		row_number=row_number,
	)
	raise _row_error(
		row_number,
		"qty",
		invoice_no,
		cap_message or _("Row {0}: qty {1} exceeds remaining PO qty {2}.").format(row_number, qty, remaining),
	)


def _stock_cap_refusal_for_po_item(*, purchase_order_item: str, qty: float, row_number: int) -> str | None:
	"""Plain-language cap refusal for portal suppliers when a row exceeds branch headroom."""
	po_item = frappe.db.get_value(
		"Purchase Order Item",
		purchase_order_item,
		["parent", "item_code"],
		as_dict=True,
	)
	if not po_item or not po_item.parent:
		return None
	rows = [
		{
			"idx": row_number,
			"purchase_order": po_item.parent,
			"purchase_order_item": purchase_order_item,
			"item_code": po_item.item_code,
			"qty": flt(qty),
		}
	]
	breaches = breaches_for_asn_rows(rows)
	if not breaches:
		return None
	return format_breaches(breaches, detailed=may_see_stock_figures())


def consume_remaining_qty(
	remaining_qty_by_name: dict[str, float | None], purchase_order_item: str, qty: float
):
	"""Reduce the running ceiling after a row is accepted.

	``None`` is an uncapped unit-price line. Later rows on that line stay uncapped.
	"""
	remaining = remaining_qty_by_name.get(purchase_order_item, 0)
	if remaining is None:
		return
	remaining_qty_by_name[purchase_order_item] = flt(remaining) - flt(qty)


def enforce_bulk_limits(rows: list[ParsedBulkRow]):
	if len(rows) > MAX_BULK_ROWS:
		_raise_too_many_rows()


def _raise_too_many_rows():
	raise PortalValidationError(
		[
			error_entry(
				field="items_csv",
				message=_("Bulk upload supports up to {0} rows.").format(MAX_BULK_ROWS),
			)
		]
	)


def validate_bulk_group_count(invoice_groups: dict[str, list[ParsedBulkRow]]):
	if len(invoice_groups) <= MAX_BULK_INVOICES:
		return
	raise PortalValidationError(
		[
			error_entry(
				field="items_csv",
				message=_("Bulk upload supports up to {0} invoice groups.").format(MAX_BULK_INVOICES),
			)
		]
	)


def validate_invoice_group_consistency(invoice_no: str, rows: list[ParsedBulkRow]):
	"""Rows of one invoice may not name different header values. A blank cell names none."""
	header = _invoice_header(rows)
	errors: list[dict] = []
	for row in rows:
		for field in INVOICE_GROUP_FIELDS:
			value = getattr(row, field)
			if not value or value == header[field]:
				continue
			errors.append(
				error_entry(
					row_number=row.row_number,
					invoice_no=invoice_no,
					field=field,
					message=_("Row {0}: {1} mismatch for invoice {2}; expected '{3}', found '{4}'.").format(
						row.row_number, field, invoice_no, header[field], value
					),
				)
			)

	if errors:
		raise PortalValidationError(errors)


def validate_invoice_group_single_order(invoice_no: str, rows: list[ParsedBulkRow]):
	errors = [
		error_entry(
			row_number=row.row_number,
			invoice_no=invoice_no,
			field="purchase_order",
			message=_("Row {0}: invoice {1} must name a single order. Expected {2}, found {3}.").format(
				row.row_number, invoice_no, rows[0].order, row.order
			),
		)
		for row in rows
		if row.order != rows[0].order
	]
	if errors:
		raise PortalValidationError(errors)


def _invoice_header(rows: list[ParsedBulkRow]) -> dict:
	"""The invoice's header: for each field, the first of its rows that fills it."""
	header = {
		field: next((value for row in rows if (value := getattr(row, field))), getattr(rows[0], field))
		for field in ("supplier_invoice_no", *INVOICE_GROUP_FIELDS)
	}
	# An amount in the file is the supplier's own figure.
	header["calculated_amount"] = 0 if header["supplier_invoice_amount"] else 1
	return header


def _validate_orders_are_open(supplier: str, rows: list[ParsedBulkRow]) -> None:
	errors: list[dict] = []
	purchase_orders = sorted({row.purchase_order for row in rows if row.purchase_order})
	if purchase_orders:
		try:
			validate_selected_purchase_orders(
				supplier=supplier, selected_purchase_orders=purchase_orders, field="purchase_order"
			)
		except PortalValidationError as exc:
			errors.extend(exc.errors)
			# A subcontracted Purchase Order is shipped on its Subcontracting Order: name that one.
			for order in get_open_subcontracting_orders_for_supplier(
				supplier, purchase_orders=purchase_orders
			):
				message = _("{0} is subcontracted. Enter {1} in the subcontracting_order column instead.")
				errors.append(
					error_entry(
						field="purchase_order", message=message.format(order.purchase_order, order.name)
					)
				)

	subcontracting_orders = {row.subcontracting_order for row in rows if row.subcontracting_order}
	if subcontracting_orders:
		open_orders = get_open_subcontracting_orders_for_supplier(
			supplier, names=sorted(subcontracting_orders)
		)
		not_open = sorted(subcontracting_orders - {order.name for order in open_orders})
		if not_open:
			errors.append(
				error_entry(
					field="subcontracting_order",
					message=_("These are not open Subcontracting Orders of this supplier: {0}").format(
						", ".join(not_open)
					),
				)
			)
	if errors:
		raise PortalValidationError(errors)


def _batch_errors(rows: list[ParsedBulkRow]) -> list[dict]:
	"""The ASN's own batch rule, checked here so every bad row is reported before any draft is queued."""
	batch_rows = [row for row in rows if row.batch_no]
	tracked = items_tracked_by_batch([row.item_code for row in batch_rows])
	errors = []
	for row in batch_rows:
		if row.subcontracting_order:
			message = _(
				"Row {0}: item {1} is on a Subcontracting Order, which takes no batch. Remove batch_no {2}."
			)
		elif row.item_code not in tracked:
			message = _("Row {0}: item {1} is not tracked by batch. Remove batch_no {2}.")
		else:
			continue
		errors.append(
			error_entry(
				row_number=row.row_number,
				invoice_no=row.supplier_invoice_no,
				field="batch_no",
				message=message.format(row.row_number, row.item_code, row.batch_no),
			)
		)
	return errors


def _merge_repeated_items(rows: list[ParsedBulkRow]) -> tuple[list[ParsedBulkRow], list[str]]:
	"""Keep one row for an item an invoice repeats, with quantity 0 for the user to enter on the draft.

	Rows that name a different ``sr_no`` or batch become different ASN Lines, so each is kept. A row without
	one repeats the first ``sr_no`` the invoice names for that item. The first row's rate is kept.
	"""
	by_item: dict[tuple[str, str], list[ParsedBulkRow]] = {}
	for row in rows:
		by_item.setdefault((row.supplier_invoice_no, row.item_code), []).append(row)

	kept: list[ParsedBulkRow] = []
	warnings: list[str] = []
	for (invoice_no, item_code), item_rows in by_item.items():
		first_sr_no = next((row.sr_no for row in item_rows if row.sr_no), "")
		by_line: dict[tuple[str, str], list[ParsedBulkRow]] = {}
		for row in item_rows:
			by_line.setdefault((row.sr_no or first_sr_no, batch_key(row.batch_no)), []).append(row)
		for (sr_no, _batch), same_line in by_line.items():
			if len(same_line) == 1:
				kept.append(replace(same_line[0], sr_no=sr_no))
				continue
			kept.append(replace(same_line[0], sr_no=sr_no, qty=0.0))
			warnings.append(
				_(
					"Invoice {0}: rows {1} repeat item {2}. Only one line was added, with quantity 0. "
					"Enter its quantity on the draft."
				).format(invoice_no, ", ".join(str(row.row_number) for row in same_line), item_code)
			)
	return kept, warnings


def _qty_available(
	row: ParsedBulkRow, line: frappe._dict, remaining: dict[str, float | None]
) -> float | None:
	"""What ``row`` may still take from ``line``. None is a unit-price line: it has no ordered quantity.

	A blank quantity never fills in the over-receipt allowance, only what is left of the order.
	The Stock Cap is not looked at: saving the draft warns about it and submit blocks it.
	"""
	if row.purchase_order and not flt(line.qty):
		return None
	qty = flt(remaining[line.name])
	if row.purchase_order and row.qty is None:
		qty -= over_receipt_allowance_qty(line.item_code, line.qty)
	return max(flt_qty(qty), 0.0)


def _pick_line_and_qty(
	row: ParsedBulkRow,
	lines_by_key: dict[tuple[str, str], list[frappe._dict]],
	lines_by_item: dict[tuple[str, str], list[frappe._dict]],
	remaining: dict[str, float | None],
) -> tuple[frappe._dict, float, str | None]:
	"""The order line ``row`` ships, the quantity for the draft, and a warning when that became 0."""
	named_line = None
	if row.sr_no:
		named_line = resolve_order_line(
			order=row.order,
			sr_no=row.sr_no,
			item_code=row.item_code,
			row_number=row.row_number,
			invoice_no=row.supplier_invoice_no,
			rows_by_key=lines_by_key,
		)
	item_lines = lines_by_item.get((row.order, row.item_code), [])
	available = {line.name: _qty_available(row, line, remaining) for line in item_lines}
	open_lines = [line for line in item_lines if available[line.name] != 0]
	if not open_lines:
		message = _("Row {0}: item {1} is not on {2}.")
		if item_lines:
			message = _("Row {0}: nothing is left to ship for item {1} on {2}.")
		raise _row_error(
			row.row_number,
			"item_code",
			row.supplier_invoice_no,
			message.format(row.row_number, row.item_code, row.order),
		)

	line = named_line or open_lines[0]
	can_take = available[line.name]
	if can_take is None:
		if row.qty is not None:
			return line, row.qty, None
		raise _row_error(
			row.row_number,
			"qty",
			row.supplier_invoice_no,
			_("Row {0}: enter a qty. {1} has no ordered quantity for item {2}.").format(
				row.row_number, row.order, row.item_code
			),
		)
	qty = can_take if row.qty is None else row.qty
	if can_take and flt_qty(qty) <= can_take:
		return line, qty, None
	return (
		line,
		0.0,
		_(
			"Row {0}: only {1} of item {2} is left on row {3} of {4}, so the quantity was set to 0. "
			"Enter it on the draft."
		).format(row.row_number, can_take, row.item_code, line.idx, row.order),
	)


def _draft_items_by_row(rows: list[ParsedBulkRow]) -> tuple[dict[int, dict], list[dict], list[str]]:
	"""The ASN Item for each CSV row that becomes one, keyed by row number, with errors and warnings.

	Rows that state a quantity claim it first, in file order. Blank quantities take what is left.
	"""
	po_lines, po_remaining = fetch_purchase_order_items(
		sorted({row.purchase_order for row in rows if row.purchase_order})
	)
	sco_lines, sco_remaining = fetch_subcontracting_order_items(
		sorted({row.subcontracting_order for row in rows if row.subcontracting_order})
	)
	lines_by_key = {**po_lines, **sco_lines}
	remaining = {**po_remaining, **sco_remaining}
	lines_by_item: dict[tuple[str, str], list[frappe._dict]] = {}
	for line in sorted(
		(line for lines in lines_by_key.values() for line in lines), key=lambda line: line.idx
	):
		lines_by_item.setdefault((line.parent, line.item_code), []).append(line)

	invoices_without_qty: dict[tuple[str, str], set[str]] = {}
	for row in rows:
		if row.qty is None:
			invoices_without_qty.setdefault((row.order, row.item_code), set()).add(row.supplier_invoice_no)

	kept_rows, warnings = _merge_repeated_items(rows)
	# Kept rows that share an order line differ by batch.
	rows_on_line = Counter((row.supplier_invoice_no, row.item_code, row.sr_no) for row in kept_rows)
	items: dict[int, dict] = {}
	# Only for items on the order: a supplier must not learn how any other item is set up.
	errors = _batch_errors([row for row in rows if (row.order, row.item_code) in lines_by_item])
	for row in sorted(kept_rows, key=lambda row: (row.qty is None, row.row_number)):
		try:
			if row.qty is None and len(invoices_without_qty[(row.order, row.item_code)]) > 1:
				raise _row_error(
					row.row_number,
					"qty",
					row.supplier_invoice_no,
					_(
						"Row {0}: enter a qty. Another invoice also leaves it blank for item {1} on {2}."
					).format(row.row_number, row.item_code, row.order),
				)
			if row.qty is None and rows_on_line[(row.supplier_invoice_no, row.item_code, row.sr_no)] > 1:
				raise _row_error(
					row.row_number,
					"qty",
					row.supplier_invoice_no,
					_("Row {0}: enter a qty for each batch of item {1} on {2}.").format(
						row.row_number, row.item_code, row.order
					),
				)
			line, qty, warning = _pick_line_and_qty(row, lines_by_key, lines_by_item, remaining)
		except PortalValidationError as exc:
			errors.extend(exc.errors)
			continue
		if warning:
			warnings.append(warning)
		consume_remaining_qty(remaining, line.name, qty)
		order_field = "purchase_order" if row.purchase_order else "subcontracting_order"
		items[row.row_number] = {
			order_field: row.order,
			f"{order_field}_item": line.name,
			"item_code": row.item_code,
			"batch_no": row.batch_no,
			"uom": line.uom,
			"qty": qty,
			"rate": flt(line.rate) if row.rate is None else row.rate,
		}
	return items, errors, warnings


def create_bulk_asns_for_supplier(
	supplier: str,
	rows: list[ParsedBulkRow],
	insert_asn=None,
) -> tuple[list[str], list[str]]:
	"""Create one draft ASN per invoice; return their names and what the user should check on them."""
	payloads, warnings = validate_bulk_rows(supplier, rows)
	insert_asn = insert_asn or save_draft_asn
	asn_names = []
	for header, items in payloads:
		logged = len(frappe.get_message_log())
		# Desk upload: a refusal propagates and rolls the whole request back.
		asn_names.append(insert_asn(supplier=supplier, header=header, items=items).name)
		warnings.extend(_take_save_warnings(header["supplier_invoice_no"], logged))
	return asn_names, warnings


def _take_save_warnings(invoice_no: str, logged_before: int) -> list[str]:
	"""Move what saving the draft warned about, a Stock Cap Breach, from popups to the upload's warnings."""
	log = frappe.get_message_log()
	frappe.local.message_log = log[:logged_before]
	return [
		_("Invoice {0}: {1}").format(invoice_no, message.get("message")) for message in log[logged_before:]
	]


def validate_bulk_rows(
	supplier: str, rows: list[ParsedBulkRow]
) -> tuple[list[tuple[dict, list[dict]]], list[str]]:
	"""Check a whole upload; return ``(header, items)`` for each draft ASN to create, and the warnings.

	Raises PortalValidationError with the problems found, so nothing is created. The
	number of queries does not grow with the number of rows or invoice groups.
	"""
	enforce_bulk_limits(rows)
	if not rows:
		raise PortalValidationError([error_entry(field="items_csv", message=_("Upload a CSV with rows."))])

	_validate_orders_are_open(supplier, rows)

	invoice_groups: dict[str, list[ParsedBulkRow]] = {}
	for row in rows:
		invoice_groups.setdefault(row.supplier_invoice_no, []).append(row)
	validate_bulk_group_count(invoice_groups)
	validate_supplier_invoices_not_reused(supplier, sorted(invoice_groups.keys()))

	errors: list[dict] = []
	valid_rows: list[ParsedBulkRow] = []
	for invoice_no, invoice_rows in invoice_groups.items():
		try:
			validate_invoice_group_consistency(invoice_no, invoice_rows)
			validate_invoice_group_single_order(invoice_no, invoice_rows)
		except PortalValidationError as exc:
			errors.extend(exc.errors)
			continue
		valid_rows.extend(invoice_rows)

	items_by_row, row_errors, warnings = _draft_items_by_row(valid_rows)
	errors.extend(row_errors)
	if errors:
		raise PortalValidationError(
			[
				*bounded_errors(errors),
				error_entry(field="bulk", message=_("No ASNs created due to validation failures.")),
			]
		)
	payloads = [
		(
			_invoice_header(invoice_rows),
			[items_by_row[row.row_number] for row in invoice_rows if row.row_number in items_by_row],
		)
		for invoice_rows in invoice_groups.values()
	]
	return payloads, warnings


def create_bulk_asns_job(
	supplier: str,
	payloads: list[tuple[dict, list[dict]]],
	notify_user: str,
	warnings: list[str] | None = None,
) -> None:
	"""Background half of a portal bulk upload: create the drafts the request validated, then email the user.

	The ASN controller checks each one again on save. A refusal or an unexpected error
	stops the run; the drafts already created stay, and the email names them.
	"""
	warnings = list(warnings or [])
	asn_names: list[str] = []
	errors: list[dict] = []
	for header, items in payloads:
		logged = len(frappe.get_message_log())
		try:
			asn = _create_claimed_asn(supplier, header, items)
		except PortalValidationError as exc:
			errors = exc.errors
			break
		except frappe.ValidationError as exc:
			# The controller refused this draft, e.g. the quantity went to another ASN meanwhile.
			frappe.db.rollback()
			errors = [
				error_entry(
					field="bulk",
					invoice_no=header.get("supplier_invoice_no"),
					message=_("Invoice {0}: {1}").format(header.get("supplier_invoice_no"), str(exc)),
				)
			]
			break
		except Exception:
			# Job entry point: a caught error is not rolled back for us. Undo this ASN only;
			# the earlier ones are committed.
			frappe.db.rollback()
			frappe.log_error(title="ASN portal bulk upload job failed")
			errors = [
				error_entry(
					field="bulk",
					invoice_no=header.get("supplier_invoice_no"),
					message=_("Invoice {0}: ASN creation failed unexpectedly.").format(
						header.get("supplier_invoice_no")
					),
				)
			]
			break
		# Batch job: commit each ASN so a later failure, timeout or killed worker cannot undo
		# the ones already created, locks stay short, and a rerun sees their invoice numbers.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit - per-ASN batch commit, see above
		asn_names.append(asn.name)
		warnings.extend(_take_save_warnings(header.get("supplier_invoice_no"), logged))
	_email_bulk_result(notify_user, asn_names, errors, warnings)


def _create_claimed_asn(supplier: str, header: dict, items: list[dict]):
	"""Claim the invoice number and create the ASN, once more if MariaDB picks this job to fail.

	Two jobs' gap locks on the invoice number index can deadlock, and with snapshot isolation
	(MariaDB 11.6+) the locking read fails when it meets an ASN another job committed after this
	transaction's snapshot. A fresh transaction clears both; the claim then reports that ASN.
	"""
	try:
		_claim_supplier_invoice(supplier, header.get("supplier_invoice_no"))
		return save_draft_asn(supplier=supplier, header=header, items=items)
	except frappe.QueryDeadlockError:
		# Earlier ASNs are committed, so this undoes only this attempt.
		frappe.db.rollback()
	_claim_supplier_invoice(supplier, header.get("supplier_invoice_no"))
	return save_draft_asn(supplier=supplier, header=header, items=items)


def _claim_supplier_invoice(supplier: str, invoice_no: str | None) -> None:
	"""Stop a concurrent job from creating an ASN for the same supplier invoice number.

	A unique index cannot skip cancelled ASNs, so the supplier row is locked until this ASN
	commits. The check after the lock is a locking read, so it sees what the other job
	committed while we waited, whatever snapshot this transaction already holds.
	"""
	frappe.db.get_value("Supplier", supplier, "name", for_update=True)
	if frappe.db.get_value(
		"ASN",
		{"supplier": supplier, "supplier_invoice_no": invoice_no, "docstatus": ("!=", 2)},
		"name",
		for_update=True,
	):
		message = _(
			"Invoice {0}: a notice with this supplier invoice number was already created, "
			"possibly by an earlier upload. It was not created again."
		).format(invoice_no)
		raise PortalValidationError(
			[error_entry(field="supplier_invoice_no", invoice_no=invoice_no, message=message)]
		)


def _email_bulk_result(user: str, asn_names: list[str], errors: list[dict], warnings: list[str]) -> None:
	lines = [_("Created {0} draft ASN(s): {1}").format(len(asn_names), ", ".join(asn_names) or "-")]
	if asn_names:
		lines.append(_("Review each draft, then submit it."))
	if warnings:
		lines.append(_("Check these on the drafts:"))
		lines.extend(bounded_warnings(warnings))
	if errors:
		lines.append(_("The remaining invoices were not created:"))
		lines.extend(error.get("message") or "" for error in errors)
	frappe.sendmail(
		recipients=[frappe.db.get_value("User", user, "email")],
		subject=_("Bulk ASN upload stopped") if errors else _("Bulk ASN upload finished"),
		message="<br>".join(escape_html(line) for line in lines),
	)


def create_job_asn_for_supplier(
	supplier: str,
	subcontracting_order: str,
	header: dict,
	lines: list[dict] | None = None,
	asn_name: str | None = None,
):
	"""Raise a Job ASN for one open Subcontracting Order.

	The single-ASN page calls this when the form posts ``subcontracting_order``.
	Each line names that order's finished good. Shipped Qty is the line qty.
	``asn_name`` is this supplier's unsubmitted draft; that draft is updated.
	"""
	order_name = (subcontracting_order or "").strip()
	if not order_name:
		frappe.throw(_("Select one open Subcontracting Order."))

	# One generic message: it must not reveal whether another supplier's order exists or is open.
	if not get_open_subcontracting_orders_for_supplier(supplier, names=[order_name], page_len=1):
		frappe.throw(_("Subcontracting Order is not available for this supplier."))

	sco = frappe.get_doc("Subcontracting Order", order_name)

	finished_goods = {row.name: row for row in sco.items}
	requested = lines
	if not requested:
		requested = [
			{
				"subcontracting_order_item": row.name,
				"qty": flt(row.qty) - flt(row.received_qty),
			}
			for row in sco.items
			if flt(row.qty) - flt(row.received_qty) > 0
		]

	items = []
	for line in requested:
		item_name = (line.get("subcontracting_order_item") or "").strip()
		finished_good = finished_goods.get(item_name)
		if not finished_good:
			frappe.throw(_("Subcontracting Order line {0} is not on {1}.").format(item_name, order_name))
		items.append(
			{
				"subcontracting_order": sco.name,
				"subcontracting_order_item": finished_good.name,
				"item_code": finished_good.item_code,
				"uom": finished_good.stock_uom,
				"qty": flt(line.get("qty")),
				"rate": flt(line.get("rate")) if line.get("rate") is not None else flt(finished_good.rate),
			}
		)

	return save_draft_asn(supplier=supplier, header=header, items=items, asn_name=asn_name)


def save_draft_asn(
	*,
	supplier: str,
	header: dict,
	items: list[dict],
	asn_name: str | None = None,
):
	"""Create a draft ASN, or replace the header and items of the draft ``asn_name``."""
	header_fields = {
		"supplier_invoice_no": header.get("supplier_invoice_no"),
		"supplier_invoice_date": header.get("supplier_invoice_date"),
		"expected_delivery_date": header.get("expected_delivery_date"),
		"lr_no": header.get("lr_no"),
		"lr_date": header.get("lr_date"),
		"transporter_name": header.get("transporter_name"),
		"vehicle_number": header.get("vehicle_number"),
		"driver_contact": header.get("driver_contact"),
		"calculated_amount": header.get("calculated_amount", 1),
		"supplier_invoice_amount": header["supplier_invoice_amount"],
		"draft_purchase_order": header.get("draft_purchase_order"),
	}
	if asn_name:
		asn = frappe.get_doc("ASN", asn_name)
		asn.supplier = supplier
		asn.update(header_fields)
		asn.items = []
		for item in items:
			asn.append("items", item)
	else:
		asn = frappe.get_doc({"doctype": "ASN", "supplier": supplier, "items": items, **header_fields})
	asn.flags.ignore_permissions = True
	# A draft is for review and editing. Scan codes are created in on_submit.
	# Mandatory invoice number, items, and quantity are enforced on submit.
	asn.flags.ignore_mandatory = True
	for item in getattr(asn, "items", None) or []:
		item.flags.ignore_mandatory = True
	if asn_name:
		asn.save()
	else:
		asn.insert()
	return asn
