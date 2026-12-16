// In the desk bundle, not a Client Script: syncing a site's own Gate Pass script must not drop it.
// doctype_js is no option, Frappe skips that hook for a custom DocType such as Gate Pass.
frappe.ui.form.on("Gate Pass", {
	refresh(frm) {
		if (!frm.doc.asn) return;
		// Submit accepts only the ASN's own lines, and Get Items refills them from the order.
		frm.set_df_property("get_items", "hidden", 1);
		["items", "item"].forEach((table) => frm.set_df_property(table, "cannot_add_rows", 1));
	},
});
