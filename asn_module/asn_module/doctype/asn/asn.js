// A row saved before Order Row existed holds 0. Set on load: v15 grids copy the docfield before `setup`.
// The blank is a space: on "" the v16 grid formats the value again without this formatter.
frappe.meta.get_docfield("ASN Item", "order_row").formatter = (value, df, options) =>
	value ? frappe.form.formatters.Int(value, df, options) : " ";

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
		frm.set_query("item_code", "items", function (doc, cdt, cdn) {
			const row = locals[cdt][cdn];
			const order_field = order_field_of(row);
			const lines = order_field ? order_lines(frm, order_field, row[order_field]).lines : [];
			const items = [...new Set(lines.map((line) => line.item_code))];
			return { filters: { name: ["in", items.length ? items : [""]] } };
		});
	},

	refresh(frm) {
		// frm is reused across records and refresh also fires on field change: reset only per record.
		if (frm.__last_supplier_doc !== frm.doc.name) {
			frm.__last_supplier_doc = frm.doc.name;
			frm.__last_supplier = frm.doc.supplier;
			frm.__order_lines = {};
			frm.__invoice_amount_request = null;
			// A saved untick may be the user's: only the form's own, since the ASN was opened, is undone.
			frm.__unticked_itself = false;
		}
		// Load ahead: the item dropdown's query cannot wait for the server.
		if (frm.doc.docstatus === 0) {
			(frm.doc.items || []).forEach((row) => {
				const order_field = order_field_of(row);
				if (order_field) {
					order_lines(frm, order_field, row[order_field]);
				}
			});
		}
	},

	async validate(frm) {
		await frm.__invoice_amount_request;
		// The server calculates the amount again on save; a missing one would stop the save here.
		if (frm.doc.calculated_amount && !frm.doc.supplier_invoice_amount) {
			frm.doc.supplier_invoice_amount = 0;
		}
	},

	// Runs after the user confirms the submit.
	async before_submit(frm) {
		const doc = frm.doc;
		if (doc.calculated_amount || nothing_to_calculate(doc)) {
			return;
		}
		const { amount } = await calculate_invoice_amount(doc);
		// The form is shared: it would submit the ASN opened meanwhile.
		if (frm.doc.name !== doc.name) {
			frappe.validated = false;
			return;
		}
		const digits = precision("supplier_invoice_amount", doc);
		if (flt(amount, digits) === flt(doc.supplier_invoice_amount, digits)) {
			return;
		}
		const entered = format_currency(doc.supplier_invoice_amount, doc.currency);
		const question =
			amount === undefined
				? __(
						"The entered Supplier Invoice Amount of {0} could not be compared with the calculated amount. Do you want to continue?",
						[entered]
				  )
				: __(
						"The entered Supplier Invoice Amount of {0} does not match the calculated amount of {1}. Do you want to continue?",
						[entered, format_currency(amount, doc.currency)]
				  );
		await new Promise((resolve) => {
			frappe.confirm(question, resolve, () => {
				frappe.validated = false;
				resolve();
			});
		});
	},

	calculated_amount(frm) {
		if (frm.doc.calculated_amount && nothing_to_calculate(frm.doc)) {
			frappe.show_alert(
				__("There is no Purchase Order rate to calculate from. Enter the amount.")
			);
			frm.set_value("calculated_amount", 0);
			return;
		}
		prefill_invoice_amount(frm);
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
				prefill_invoice_amount(frm);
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

const ORDER_FIELDS = ["purchase_order", "subcontracting_order"];
// What a row takes from its order line.
const EMPTY_LINE = {
	purchase_order_item: "",
	subcontracting_order_item: "",
	item_name: "",
	qty: null,
	uom: "",
	rate: null,
	order_row: null,
	batch_no: "",
};

function order_field_of(row) {
	return ORDER_FIELDS.find((field) => row[field]);
}

// An order's open lines, fetched once while the ASN is open. `lines` is empty until `loaded` resolves,
// and `loaded` resolves to nothing when the fetch fails.
function order_lines(frm, order_field, order) {
	const key = `${order_field}:${order}`;
	frm.__order_lines = frm.__order_lines || {};
	if (!frm.__order_lines[key]) {
		const entry = (frm.__order_lines[key] = { lines: [] });
		entry.loaded = new Promise((resolve) => {
			frappe.call({
				type: "GET",
				method: `asn_module.asn_module.doctype.asn.asn.get_${order_field}_items`,
				args: { [order_field]: order, asn_name: frm.doc.name },
				callback(r) {
					entry.lines = r.message || [];
					resolve(entry.lines);
				},
				error() {
					delete frm.__order_lines[key];
					frappe.msgprint(
						__("Could not load the lines of {0}. Pick the item again.", [
							frappe.utils.escape_html(order),
						])
					);
					resolve();
				},
			});
		});
	}
	return frm.__order_lines[key];
}

function change_order(frm, cdt, cdn, order_field) {
	const row = locals[cdt][cdn];
	Object.assign(row, EMPTY_LINE, { item_code: "" });
	if (row[order_field]) {
		// A row has one order: a leftover one would decide which items the dropdown lists.
		row[ORDER_FIELDS.find((field) => field !== order_field)] = "";
		order_lines(frm, order_field, row[order_field]);
	}
	frm.refresh_field("items");
	prefill_invoice_amount(frm);
	set_currency(frm, row);
}

// The currency of the order's rates, as on save.
async function order_currency(order_field, order) {
	if (order_field === "purchase_order") {
		const { message } = await frappe.db.get_value("Purchase Order", order, "currency");
		return message?.currency || "";
	}
	// ERPNext keeps Subcontracting Order rates in company currency.
	const { message } = await frappe.db.get_value("Subcontracting Order", order, "company");
	return message?.company ? erpnext.get_currency(message.company) : "";
}

// A typed amount needs the order's currency before the save sets it.
async function set_currency(frm, row) {
	const order_field = order_field_of(row);
	const order = row[order_field];
	const currency = order ? await order_currency(order_field, order) : "";
	// The row may have another order by now, or the form another ASN.
	if (
		frm.doc.name === row.parent &&
		order_field_of(row) === order_field &&
		row[order_field] === order &&
		locals[row.doctype]?.[row.name] === row
	) {
		await frm.set_value("currency", currency);
		frm.refresh_field("items");
	}
}

// A Subcontracting Order has no taxes, and Purchase Order lines may have no rate: the user enters the amount.
function nothing_to_calculate(doc) {
	const rows = doc.items || [];
	const lines = rows.filter((row) => row.purchase_order_item);
	return (
		rows.some((row) => row.subcontracting_order) ||
		(lines.length > 0 && lines.every((row) => !flt(row.rate)))
	);
}

async function set_invoice_amount(frm, amount, currency) {
	const currency_changed = currency !== (frm.doc.currency || "");
	await frm.set_value({ currency, supplier_invoice_amount: amount });
	// The row rates are in this currency too.
	if (currency_changed) {
		frm.refresh_field("items");
	}
}

function shipped_rows(doc) {
	return (doc.items || []).filter((row) => row.purchase_order_item && row.qty > 0);
}

// Resolves to the server's `amount` and `currency`, or without an amount when there is none.
function calculate_invoice_amount(doc) {
	const rows = shipped_rows(doc);
	return new Promise((resolve) => {
		// An ASN has one order; the save refuses more.
		if (new Set(rows.map((row) => row.purchase_order)).size !== 1) {
			resolve({});
			return;
		}
		frappe
			.call({
				method: "asn_module.asn_module.doctype.asn.asn.get_invoice_amount",
				args: {
					purchase_order: rows[0].purchase_order,
					rows: rows.map(({ purchase_order_item, qty, rate }) => ({
						purchase_order_item,
						qty,
						rate,
					})),
				},
				callback: (r) => resolve(r.message || {}),
			})
			// Frappe skips `error` on a query timeout or deadlock.
			.catch(() => resolve({ failed: true }));
	});
}

// Shows the amount the server will save while Calculated Amount is ticked.
function prefill_invoice_amount(frm) {
	if (nothing_to_calculate(frm.doc)) {
		frm.__invoice_amount_request = null;
		if (frm.doc.calculated_amount) {
			frm.__unticked_itself = true;
			// The amount was for other rows.
			frm.set_value("calculated_amount", 0);
			frm.set_value("supplier_invoice_amount", 0);
		}
		return;
	}
	const name = frm.doc.name;
	const rows = shipped_rows(frm.doc);
	// A box the user unticked stays unticked: ticked here means any earlier untick by the form is over.
	if (frm.doc.calculated_amount) {
		frm.__unticked_itself = false;
	}
	if (frm.__unticked_itself && rows.length) {
		frm.__unticked_itself = false;
		// Its handler comes back here.
		frm.set_value("calculated_amount", 1);
		return;
	}
	if (!frm.doc.calculated_amount) {
		frm.__invoice_amount_request = null;
		return;
	}
	const request = calculate_invoice_amount(frm.doc).then(
		async ({ amount, currency, failed }) => {
			// Only the last edit counts, and only while its ASN is open.
			if (frm.__invoice_amount_request !== request || frm.doc.name !== name) {
				return;
			}
			if (failed) {
				frappe.msgprint(
					__("Could not calculate the Supplier Invoice Amount. Save to try again.")
				);
			}
			// A blank amount is better than one for other rows.
			await set_invoice_amount(frm, flt(amount), currency || "");
		}
	);
	frm.__invoice_amount_request = request;
}

// Rows may share a Purchase Order line only by batch: the new row takes what the others leave of it.
function line_to_split(item_lines, others, row) {
	const lines = item_lines
		.filter((line) => line.has_batch_no)
		.map((line) => {
			const taken = others
				.filter((other) => other.purchase_order_item === line.purchase_order_item)
				.reduce((total, other) => total + flt(other.qty), 0);
			const left = flt(line.qty - taken, precision("qty", row));
			return { ...line, qty: left > 0 ? left : null };
		});
	return lines.find((line) => line.qty) || lines[0];
}

// Puts the row on the item's first open order line, by Order Row, that no other row uses.
// When all are used, an item tracked by batch splits one of them.
async function pick_order_line(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	const item_code = row.item_code;
	const order_field = order_field_of(row);
	const order = row[order_field];
	Object.assign(row, EMPTY_LINE);
	frm.refresh_field("items");
	if (!item_code || !order) {
		return;
	}

	const lines = await order_lines(frm, order_field, order).loaded;
	// The row moved on to another item or order while the lines were loading.
	if (row.item_code !== item_code || row[order_field] !== order) {
		return;
	}
	if (!lines) {
		row.item_code = "";
		frm.refresh_field("items");
		return;
	}

	const line_field = `${order_field}_item`;
	const item_lines = lines.filter((line) => line.item_code === item_code);
	const others = frm.doc.items.filter((other) => other.name !== row.name);
	const free =
		item_lines.find(
			(line) => !others.some((other) => other[line_field] === line[line_field])
		) || line_to_split(item_lines, others, row);
	if (free) {
		Object.assign(row, free);
	} else {
		const taken = others.find((other) =>
			item_lines.some((line) => line[line_field] === other[line_field])
		);
		const item = frappe.utils.escape_html(item_code);
		frappe.msgprint(
			taken
				? __("{0} is already on line {1}", [item, taken.idx])
				: __("{0} has no open line on {1}", [item, frappe.utils.escape_html(order)])
		);
		row.item_code = "";
	}
	frm.refresh_field("items");
}

async function pick_item(frm, cdt, cdn) {
	await pick_order_line(frm, cdt, cdn);
	prefill_invoice_amount(frm);
}

frappe.ui.form.on("ASN Item", {
	items_remove: prefill_invoice_amount,
	// "Delete all rows" fires only this one.
	items_delete: prefill_invoice_amount,

	items_add(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		// Only a duplicated row arrives with an item: it must not share the original's order line.
		if (row.item_code && order_field_of(row)) {
			pick_item(frm, cdt, cdn);
			return;
		}
		const above = frm.doc.items[row.idx - 2];
		const order_field = above && order_field_of(above);
		// A duplicated row may already have its order.
		if (order_field && !order_field_of(row)) {
			row[order_field] = above[order_field];
			// Add Row renders the row editor before this handler runs.
			frm.refresh_field("items");
		}
	},

	purchase_order(frm, cdt, cdn) {
		change_order(frm, cdt, cdn, "purchase_order");
	},

	subcontracting_order(frm, cdt, cdn) {
		change_order(frm, cdt, cdn, "subcontracting_order");
	},

	item_code: pick_item,

	qty(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row.qty > 0) {
			prefill_invoice_amount(frm);
			return;
		}

		frappe.msgprint(__("Quantity must be greater than 0"));
		frappe.model.set_value(cdt, cdn, "qty", 1);
	},
});
