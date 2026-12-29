# encodeURIComponent is the escaping: read_only is not enforced on the server, so the code can be any text.
# Rendered by the desk form, not by Jinja, so the field must stay hidden in print.
# No quotes inside {{ }} and no bare &: Frappe v15 sanitizes a custom field's HTML and would mangle them.
BARCODE_HTML = (
	'<img src="/api/method/asn_module.qr_engine.generate.scan_image?code={{ encodeURIComponent(doc.scan_code) }}&amp;kind=barcode"'
	' alt="Scan Code barcode" style="max-width: 100%; max-height: 120px;">'
)


def scan_code_fields(insert_after: str) -> list[dict]:
	"""The read-only Scan Code custom field shared by every chained document, and its barcode.

	Holds a copy of the code that creates the document's successor, filled by the
	submit hook. ``no_copy`` keeps a duplicate from inheriting another document's code.
	"""
	return [
		{
			"fieldname": "scan_code",
			"module": "ASN Module",
			"fieldtype": "Data",
			"label": "Scan Code",
			"read_only": 1,
			"no_copy": 1,
			"insert_after": insert_after,
		},
		{
			"fieldname": "scan_code_barcode",
			"module": "ASN Module",
			"fieldtype": "HTML",
			"label": "Scan Code Barcode",
			"options": BARCODE_HTML,
			# A cancelled document keeps its code, but the code can no longer be scanned.
			"depends_on": "eval:doc.scan_code && doc.docstatus === 1",
			"print_hide": 1,
			"insert_after": "scan_code",
		},
	]
