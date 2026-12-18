/* global asn_module */

$(document).ready(function () {
	// Global scan shortcut: Ctrl+Shift+S. frappe.ui.keys.get_key names it "shift+ctrl+s".
	frappe.ui.keys.add_shortcut({
		shortcut: "shift+ctrl+s",
		ignore_inputs: true,
		action: function () {
			if (!asn_module._scan_dialog) {
				asn_module._scan_dialog = new asn_module.ScanDialog();
			}
			asn_module._scan_dialog.show();
		},
		description: __("Open QR Scan Dialog"),
	});
});
