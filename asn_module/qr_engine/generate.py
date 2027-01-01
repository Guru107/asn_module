import hmac
import io
from urllib.parse import quote

import barcode
import frappe
import pyqrcode
from barcode.writer import ImageWriter
from frappe import _
from frappe.utils.verified_command import get_signed_params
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


SCAN_IMAGE_PATH = "/api/method/asn_module.qr_engine.generate.scan_image"


def _canonical_code(code: str | None, kind: str | None) -> str:
	if kind not in _IMAGE_RENDERERS:
		frappe.throw(_("Unknown image kind."), exc=InvalidScanImageRequest)
	canonical = normalize_scan_code(code)
	if not canonical:
		frappe.throw(_("Malformed scan code."), exc=InvalidScanImageRequest)
	return canonical


def _has_valid_signature(code: str | None, kind: str | None) -> bool:
	# Checked against the raw query string, not form_dict, so no extra or merged parameter gets in.
	request = getattr(frappe.local, "request", None)
	query_string = getattr(request, "query_string", b"") or b""
	if not (code and kind):
		return False
	return hmac.compare_digest(get_signed_params({"code": code, "kind": kind}).encode(), query_string)


# nosemgrep: frappe-semgrep-rules.rules.security.guest-whitelisted-method -- a Guest needs a URL signed by this site, ADR 0007
@frappe.whitelist(allow_guest=True, methods=["GET"])
def scan_image(code: str | None = None, kind: str | None = None) -> Response:
	"""Draw the barcode or QR PNG for a canonical Scan Code; touches no database row."""
	if frappe.session.user == "Guest" and not _has_valid_signature(code, kind):
		frappe.throw(_("Log in, or use a scan image URL signed by this site."), frappe.PermissionError)
	canonical = _canonical_code(code, kind)
	return Response(
		_IMAGE_RENDERERS[kind](canonical),
		mimetype="image/png",
		headers={"Cache-Control": "private, max-age=31536000, immutable"},
	)


def scan_image_url(code: str | None, kind: str | None) -> str:
	"""Jinja method: the absolute ``scan_image`` URL, signed so a PDF made without a session can load it."""
	query = get_signed_params({"code": _canonical_code(code, kind), "kind": kind})
	return f"{frappe.utils.get_url().rstrip('/')}{SCAN_IMAGE_PATH}?{query}"
