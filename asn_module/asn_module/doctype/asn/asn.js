frappe.ui.form.on("ASN", {
	setup(frm) {
		frm.set_query("purchase_order", "items", function () {
			return {
				filters: {
					supplier: frm.doc.supplier,
					docstatus: 1,
					status: ["in", ["To Receive and Bill", "To Receive"]],
				},
			};
		});
		frm.set_query("subcontracting_order", "items", function () {
			return {
				filters: {
					supplier: frm.doc.supplier,
					docstatus: 1,
					status: ["not in", ["Completed", "Closed", "Cancelled"]],
				},
			};
		});
	},

	refresh(frm) {
		// frm is reused across records and refresh also fires on field change: reset only per record.
		if (frm.__last_supplier_doc !== frm.doc.name) {
			frm.__last_supplier_doc = frm.doc.name;
			frm.__last_supplier = frm.doc.supplier;
		}
	},

	supplier(frm) {
		if (frm.__restoring_supplier) {
			return;
		}
		// The blank starting row of a new form is not an item.
		const has_items = (frm.doc.items || []).some(
			(row) => row.item_code || row.purchase_order || row.subcontracting_order
		);
		if (!has_items) {
			frm.__last_supplier = frm.doc.supplier;
			return;
		}
		frappe.confirm(
			__("Changing supplier will clear all items. Continue?"),
			function () {
				frm.clear_table("items");
				frm.refresh_field("items");
				frm.__last_supplier = frm.doc.supplier;
			},
			function () {
				// Restoring fires this handler again; skip it so the prompt shows once.
				frm.__restoring_supplier = true;
				frm.set_value("supplier", frm.__last_supplier || "").finally(() => {
					frm.__restoring_supplier = false;
				});
			}
		);
	},
});

// Fills the row with the order's first open line and adds a row for each other open line.
function load_order_items(frm, row, order_field) {
	// Rows generated from order items already carry the order line; skip re-fetch loops.
	if (!row[order_field] || row[`${order_field}_item`] || frm.__is_loading_order_items) {
		return;
	}
	frm.__is_loading_order_items = true;

	frappe.call({
		type: "GET",
		method: `asn_module.asn_module.doctype.asn.asn.get_${order_field}_items`,
		args: { [order_field]: row[order_field], asn_name: frm.doc.name },
		callback(r) {
			try {
				if (!r.message || !r.message.length) {
					return;
				}

				const [first_item, ...remaining_items] = r.message;
				Object.assign(row, first_item);
				remaining_items.forEach((item) => {
					const new_row = frm.add_child("items");
					Object.assign(new_row, item);
				});

				frm.refresh_field("items");
			} finally {
				frm.__is_loading_order_items = false;
			}
		},
		error() {
			frm.__is_loading_order_items = false;
		},
	});
}

frappe.ui.form.on("ASN Item", {
	purchase_order(frm, cdt, cdn) {
		load_order_items(frm, locals[cdt][cdn], "purchase_order");
	},

	subcontracting_order(frm, cdt, cdn) {
		load_order_items(frm, locals[cdt][cdn], "subcontracting_order");
	},

	qty(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row.qty > 0) {
			return;
		}

		frappe.msgprint(__("Quantity must be greater than 0"));
		frappe.model.set_value(cdt, cdn, "qty", 1);
	},
});
