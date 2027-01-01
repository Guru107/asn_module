from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

import frappe
from frappe.utils.verified_command import get_signed_params

from asn_module.qr_engine.generate import (
	InvalidScanImageRequest,
	scan_image,
	scan_image_url,
)
from asn_module.tests.compat import IntegrationTestCase

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
CODE = "ABCDEFGH23456789"


class TestScanImageEndpoint(IntegrationTestCase):
	def test_canonical_code_returns_png_for_each_kind_with_private_immutable_cache(self):
		for kind in ("barcode", "qr"):
			response = scan_image(code=CODE, kind=kind)

			self.assertEqual(response.mimetype, "image/png")
			self.assertTrue(response.data.startswith(PNG_MAGIC))
			self.assertEqual(response.headers["Cache-Control"], "private, max-age=31536000, immutable")

	def test_malformed_code_or_unknown_kind_is_a_400(self):
		for code, kind in (
			("SHORT", "qr"),
			("0000000000000000", "barcode"),
			(None, "qr"),
			(CODE, "gif"),
			(CODE, None),
		):
			with self.assertRaises(InvalidScanImageRequest) as ctx:
				scan_image(code=code, kind=kind)
			self.assertEqual(ctx.exception.http_status_code, 400)

	def test_a_guest_gets_the_png_only_with_a_url_this_site_signed(self):
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Guest")
		signed = urlsplit(scan_image_url(CODE, "barcode")).query

		for query_string, kind in (
			(f"code={CODE}&kind=barcode", "barcode"),
			(signed.replace("kind=barcode", "kind=qr"), "qr"),
			(f"{signed}&kind=barcode", "barcode"),
			(signed[:-1], "barcode"),
		):
			with _request(query_string), self.assertRaises(frappe.PermissionError):
				scan_image(code=CODE, kind=kind)

		with _request(signed):
			self.assertTrue(scan_image(code=CODE, kind="barcode").data.startswith(PNG_MAGIC))

	def test_a_logged_in_user_needs_no_signature_and_only_get_is_allowed(self):
		with _request(f"code={CODE}&kind=barcode"):
			self.assertTrue(scan_image(code=CODE, kind="barcode").data.startswith(PNG_MAGIC))
		methods = frappe.allowed_http_methods_for_whitelisted_func[scan_image]
		self.assertIn("GET", methods)  # v16 adds QUERY to a GET method
		self.assertNotIn("POST", methods)

	def test_endpoint_does_no_database_access_and_needs_no_registry_row(self):
		# spec=[] makes any frappe.db attribute access raise.
		with patch("asn_module.qr_engine.generate.frappe.db", MagicMock(spec=[])):
			response = scan_image(code=CODE, kind="barcode")
			scan_image(code=CODE, kind="qr")

		self.assertTrue(response.data.startswith(PNG_MAGIC))

	def test_qr_encodes_the_scan_station_url_for_the_code(self):
		with (
			patch("asn_module.qr_engine.generate.frappe.utils.get_url", return_value="https://example.com"),
			patch("asn_module.qr_engine.generate.pyqrcode.create") as create_qr,
		):
			create_qr.return_value.png.side_effect = lambda buffer, scale: buffer.write(PNG_MAGIC)
			scan_image(code=CODE, kind="qr")

		create_qr.assert_called_once_with(f"https://example.com/app/scan-station?code={CODE}")

	def test_qr_trims_a_trailing_slash_from_the_site_url(self):
		with (
			patch("asn_module.qr_engine.generate.frappe.utils.get_url", return_value="https://example.com/"),
			patch("asn_module.qr_engine.generate.pyqrcode.create") as create_qr,
		):
			create_qr.return_value.png.side_effect = lambda buffer, scale: buffer.write(PNG_MAGIC)
			scan_image(code=CODE, kind="qr")

		create_qr.assert_called_once_with(f"https://example.com/app/scan-station?code={CODE}")

	def test_barcode_falls_back_to_default_options_on_type_error(self):
		writer = MagicMock()
		writer.write.side_effect = [TypeError("options unsupported"), None]
		with patch("asn_module.qr_engine.generate.barcode") as mock_barcode:
			mock_barcode.get.return_value = writer
			response = scan_image(code=CODE, kind="barcode")

		self.assertEqual(writer.write.call_count, 2)
		self.assertNotIn("options", writer.write.call_args_list[1].kwargs)
		self.assertEqual(response.mimetype, "image/png")

	def test_barcode_keeps_its_human_readable_label(self):
		with patch("asn_module.qr_engine.generate.barcode") as mock_barcode:
			mock_barcode.get.return_value.write.side_effect = lambda buffer, options=None: buffer.write(
				PNG_MAGIC
			)
			scan_image(code=CODE.lower(), kind="barcode")

		self.assertEqual(mock_barcode.get.call_args.args[:2], ("code128", CODE))


class TestScanImageUrl(IntegrationTestCase):
	def test_returns_the_absolute_url_signed_for_the_canonical_code(self):
		with patch(
			"asn_module.qr_engine.generate.frappe.utils.get_url", return_value="https://erp.example.com/"
		):
			url = scan_image_url(CODE.lower(), "barcode")

		query = get_signed_params({"code": CODE, "kind": "barcode"})
		self.assertEqual(
			url, f"https://erp.example.com/api/method/asn_module.qr_engine.generate.scan_image?{query}"
		)

	def test_malformed_code_or_unknown_kind_raises(self):
		for code, kind in (("SHORT", "qr"), (None, "barcode"), (CODE, "gif"), (CODE, None)):
			with self.assertRaises(InvalidScanImageRequest):
				scan_image_url(code, kind)

	def test_is_callable_from_a_jinja_template(self):
		html = frappe.render_template("{{ scan_image_url(code, 'qr') }}", {"code": CODE})

		self.assertEqual(html, scan_image_url(CODE, "qr"))


def _request(query_string: str):
	"""A fake request carrying only ``query_string``, which the signature is checked against.

	It has no host, so only the barcode, which needs no site URL, can be drawn under it.
	"""
	return patch.object(
		frappe.local, "request", SimpleNamespace(query_string=query_string.encode()), create=True
	)
