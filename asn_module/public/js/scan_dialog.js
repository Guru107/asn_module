/* global asn_module */

frappe.provide("asn_module");

asn_module.ScanDialog = class ScanDialog {
	constructor() {
		this.is_processing = false;
		this.dialog = new frappe.ui.Dialog({
			title: __("Scan QR Code"),
			fields: [
				{
					fieldname: "scan_input",
					fieldtype: "Data",
					label: __("Scan or paste code"),
					description: __(
						"Scan the QR/barcode or paste the Scan Station URL (code=) or raw short code"
					),
				},
			],
			primary_action_label: __("Process"),
			primary_action: (values) => {
				this.process_scan(values.scan_input);
			},
		});

		// Auto-submit on Enter in the input
		this.dialog.$wrapper.find('input[data-fieldname="scan_input"]').on("keydown", (e) => {
			if (e.key === "Enter") {
				e.preventDefault();
				this.dialog.get_primary_btn().trigger("click");
			}
		});
	}

	show() {
		this.dialog.show();
		this.dialog.set_value("scan_input", "");
		setTimeout(() => {
			this.dialog.$wrapper.find('input[data-fieldname="scan_input"]').focus();
		}, 100);
	}

	process_scan(value) {
		if (this.is_processing || !value || !value.trim()) return;

		const parsed = asn_module.parse_scan_input(value);
		if (parsed.error) {
			frappe.show_alert(
				{
					message: parsed.error,
					indicator: "orange",
				},
				6
			);
			return;
		}
		this.is_processing = true;
		const code = parsed.code;

		this.dialog.hide();

		frappe.call({
			method: "asn_module.qr_engine.dispatch.dispatch",
			args: { code: code, device_info: "Desktop" },
			callback: (r) => {
				this.is_processing = false;
				if (r.message && r.message.success) {
					// The browser can block a tab opened after a server reply,
					// so the alert says when that happened.
					const opened = window.open(r.message.url, "_blank");
					asn_module.show_scan_result(r.message, !opened);
				}
			},
			error: () => {
				this.is_processing = false;
				frappe.show_alert(
					{
						message: __("Scan failed. Check Scan Log for details."),
						indicator: "red",
					},
					5
				);
			},
		});
	}
};
