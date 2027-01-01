import base64
import io
import re
from html import unescape
from urllib.parse import parse_qs, quote, urlsplit

import barcode
import frappe
import pyqrcode
from barcode.writer import ImageWriter
from frappe import _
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


def _scan_image_error(code: str | None, kind: str | None) -> str | None:
	"""Why no image can be drawn for ``code`` and ``kind``, or None when one can."""
	if kind not in _IMAGE_RENDERERS:
		return _("Unknown image kind.")
	if not normalize_scan_code(code):
		return _("Malformed scan code.")
	return None


def _render_scan_image(code: str | None, kind: str | None) -> bytes:
	if error := _scan_image_error(code, kind):
		frappe.throw(error, exc=InvalidScanImageRequest)
	return _IMAGE_RENDERERS[kind](normalize_scan_code(code))


@frappe.whitelist(methods=["GET"])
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


_SCAN_IMAGE_SRC = re.compile(
	r"""src=(["'])([^"']*/api/method/asn_module\.qr_engine\.generate\.scan_image\?[^"']*)\1"""
)


def _embed_scan_image_src(match: re.Match) -> str:
	query = parse_qs(urlsplit(unescape(match.group(2))).query)
	code, kind = query.get("code", [None])[0], query.get("kind", [None])[0]
	if _scan_image_error(code, kind):
		return match.group(0)  # checked without throwing, so the print shows no error message
	quote_char = match.group(1)
	return f"src={quote_char}{scan_image_data_uri(code, kind)}{quote_char}"


def embed_scan_images(html: str) -> str:
	"""Swap every ``scan_image`` URL in an ``src`` for its data URI, so the PDF never fetches it."""
	return _SCAN_IMAGE_SRC.sub(_embed_scan_image_src, html)


_PDF_BODY_HOOK = "asn_module.qr_engine.generate.pdf_body_html"


def pdf_body_html(**kwargs) -> str:
	"""``pdf_body_html`` hook: render through the hook before ours, then embed scan images.

	A print format may point an image at the login-only endpoint; a PDF made for a share link or
	in a background job has no session to fetch it with (ADR 0007).
	"""
	hooks = frappe.get_hooks("pdf_body_html")
	previous = hooks[hooks.index(_PDF_BODY_HOOK) - 1]
	return embed_scan_images(frappe.get_attr(previous)(**kwargs))
