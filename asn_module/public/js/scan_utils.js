/* global asn_module */
frappe.provide("asn_module");

asn_module.parse_scan_input = function (value, copy) {
	const messages = Object.assign(
		{
			empty: __("Please scan or paste a scan code or Scan Station URL."),
			file: __(
				"You pasted an image file URL. Scan the QR or barcode so the scanner sends the code or URL."
			),
			missing_code: __(
				"Scanned URL is missing the code query parameter (expected ...scan-station?code=...)."
			),
		},
		copy || {}
	);
	const input = (value || "").trim();
	if (!input) {
		return { error: messages.empty };
	}

	try {
		const parsed = new URL(input, window.location.origin);
		const code_param = parsed.searchParams.get("code");
		if (code_param) {
			return { code: decodeURIComponent(code_param).trim() };
		}

		if (parsed.pathname && parsed.pathname.startsWith("/files/")) {
			return { error: messages.file };
		}

		if (/^https?:\/\//i.test(input)) {
			return { error: messages.missing_code };
		}
	} catch (e) {
		// Not a URL. Treat as raw scan code.
	}

	return { code: input.replace(/\s/g, "") };
};

// Opens the document a scan returned in a new tab. The browser can block a tab opened after a
// server reply, so the alert always carries the link and says when that happened.
asn_module.open_scanned_document = function ({ url, name, message }) {
	const opened = window.open(url, "_blank");
	const text = [message || __("Document created")];
	if (!opened) {
		text.push(
			__("Your browser blocked the new tab. Allow pop-ups for this site, or use the link:")
		);
	}
	const link = `<a href="${frappe.utils.escape_html(
		url
	)}" target="_blank">${frappe.utils.escape_html(name || url)}</a>`;
	frappe.show_alert(
		{
			message: `${frappe.utils.escape_html(text.join(" "))} ${link}`,
			indicator: opened ? "green" : "orange",
		},
		opened ? 5 : 15
	);
};

asn_module.load_scan_code_length = function (apply_length) {
	frappe.call({
		type: "GET",
		method: "asn_module.qr_engine.scan_codes.get_scan_code_length",
		callback(r) {
			const value = Number(r.message);
			if (Number.isInteger(value) && value > 0) {
				apply_length(value);
			}
		},
		error(err) {
			apply_length(16);
			frappe.msgprint(__("Operation failed. Please retry or contact support."));
			console.error(err);
		},
	});
};
