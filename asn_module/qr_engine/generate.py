import base64
import io
from urllib.parse import quote

import barcode
import frappe
import pyqrcode
from barcode.writer import ImageWriter
from frappe import _
from frappe.rate_limiter import rate_limit
from werkzeug.wrappers import Response

from asn_module.qr_engine.scan_codes import normalize_scan_code

# Printability: compact QR modules, barcode tuned for narrow invoice columns.
# ImageWriter paints text with anchor="md" (vertical center on ypos), so roughly half the
# glyph sits above ypos — keep text_distance large enough that the label clears the bars.
_QR_SCALE = 4
_BARCODE_OPTIONS = {
	"module_width": 0.22,
	"module_height": 12.0,
	"quiet_zone": 6.5,
	"font_size": 11,
	"text_distance": 6.5,
	"margin_bottom": 3.0,
}


def _build_scan_station_url(code: str) -> str:
	# A desk route, not the dispatch API: dispatch is POST-only, and the page asks before posting.
	site_url = frappe.utils.get_url().rstrip("/")
	safe_code = quote(code, safe="")
	return f"{site_url}/app/scan-station?code={safe_code}"


def render_qr_png(code: str) -> bytes:
	"""PNG of the QR that encodes the Scan Station URL for ``code``. No registry access."""
	buffer = io.BytesIO()
	pyqrcode.create(_build_scan_station_url(code)).png(buffer, scale=_QR_SCALE)
	return buffer.getvalue()


def render_barcode_png(code: str) -> bytes:
	"""PNG of a Code 128 barcode with ``code`` as its human-readable label. No registry access."""
	buffer = io.BytesIO()
	code128 = barcode.get("code128", code, writer=ImageWriter())
	try:
		code128.write(buffer, options=_BARCODE_OPTIONS)
	except TypeError:
		code128.write(buffer)
	return buffer.getvalue()


class InvalidScanImageRequest(frappe.ValidationError):
	http_status_code = 400


_IMAGE_RENDERERS = {"barcode": render_barcode_png, "qr": render_qr_png}


def _render_scan_image(code: str | None, kind: str | None) -> bytes:
	renderer = _IMAGE_RENDERERS.get(kind or "")
	if renderer is None:
		frappe.throw(_("Unknown image kind."), exc=InvalidScanImageRequest)
	canonical = normalize_scan_code(code)
	if not canonical:
		frappe.throw(_("Malformed scan code."), exc=InvalidScanImageRequest)
	return renderer(canonical)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=120, seconds=60)
def scan_image(code: str | None = None, kind: str | None = None) -> Response:
	"""Draw the barcode or QR PNG for a canonical Scan Code; touches no database row."""
	return Response(
		_render_scan_image(code, kind),
		mimetype="image/png",
		headers={"Cache-Control": "private, max-age=31536000, immutable"},
	)


def scan_image_data_uri(code: str | None, kind: str | None) -> str:
	"""Jinja method: the same PNG as a data URI, so a PDF needs no login to show it (ADR 0007)."""
	return "data:image/png;base64," + base64.b64encode(_render_scan_image(code, kind)).decode()
