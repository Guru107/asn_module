// In the desk bundle, not a Client Script: syncing a site's own Gate Pass script must not drop it.
// doctype_js is no option, Frappe skips that hook for a custom DocType such as Gate Pass.

// Submit accepts only the ASN's own lines, and Get Items refills them from the order.
function set_asn_lock(frm) {
	const locked = frm.doc.asn ? 1 : 0;
	frm.set_df_property("get_items", "hidden", locked);
	["items", "item"].forEach((table) => frm.set_df_property(table, "cannot_add_rows", locked));
}

frappe.ui.form.on("Gate Pass", {
	refresh(frm) {
		// Without an ASN, leave what the site's own script set.
		if (frm.doc.asn) set_asn_lock(frm);
	},
	asn: set_asn_lock,
});
