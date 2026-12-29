from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from asn_module.custom_fields.scan_code import scan_code_fields


def setup():
	"""Link a Subcontracting Receipt back to the Job ASN that opened it."""
	custom_fields = {
		"Subcontracting Receipt": [
			{
				"fieldname": "asn",
				"module": "ASN Module",
				"fieldtype": "Link",
				"label": "ASN",
				"options": "ASN",
				"insert_after": "supplier",
				"read_only": 1,
				"in_standard_filter": 1,
				# A Duplicate must not book the same ASN a second time.
				"no_copy": 1,
				"search_index": 1,
			},
			*scan_code_fields("asn"),
			{
				"fieldname": "asn_items",
				"module": "ASN Module",
				"fieldtype": "JSON",
				"label": "ASN Items Mapping",
				"hidden": 1,
				# Hidden, so placed after the barcode to keep the Scan Code directly below the ASN link.
				"insert_after": "scan_code_barcode",
				# Row names belong to one inserted document; an amend or return must not carry it.
				"no_copy": 1,
			},
		]
	}

	create_custom_fields(custom_fields)
