const route = (path) => {
	const p = path.replace(/^\//, "");
	return `/${Cypress.env("routePrefix")}/${p}`;
};

context("ASN desk", () => {
	beforeEach(() => {
		cy.login();
	});

	it("opens ASN list without console errors", () => {
		cy.visit(route("asn"));
		cy.get(".page-head, .standard-list-section, .list-row-head", { timeout: 20000 }).should(
			"exist"
		);
	});

	const open_new_asn = () => {
		cy.visit(route("asn/new"));
		cy.window().its("cur_frm.doctype", { timeout: 20000 }).should("eq", "ASN");
		cy.window().then((win) => {
			if (!win.cur_frm.doc.items?.length) {
				win.cur_frm.add_child("items");
				win.cur_frm.refresh_field("items");
			}
		});
	};
	const set_line = (index, fieldname, value) =>
		cy.window().then((win) => {
			const row = win.cur_frm.doc.items[index];
			return win.frappe.model.set_value(row.doctype, row.name, fieldname, value);
		});
	const line = (index) => cy.window().its(`cur_frm.doc.items.${index}`);
	const add_line = () =>
		cy.window().then((win) => {
			win.cur_frm.fields_dict.items.grid.add_new_row();
		});
	// What the item dropdown of one ASN Line offers, in that line's row form.
	const dropdown_of = (index, items) => {
		const field = '.form-in-grid [data-fieldname="item_code"]';
		const open_row = (show) =>
			cy.window().then((win) => {
				win.cur_frm.fields_dict.items.grid.grid_rows[index].toggle_view(show);
			});
		open_row(true);
		// The row form focuses its first field late; typing before that lands in the order.
		cy.get('.form-in-grid input[data-fieldname="purchase_order"]').should("be.focused");
		cy.get(`${field} input`).click().type("_Test ASN");
		cy.get(`${field} .awesomplete [role="option"]`).should((options) => {
			const offered = [...options]
				.map((option) => option.innerText)
				.filter((text) => text.includes("_Test ASN Item") && !/^Filter/.test(text));
			expect(offered).to.have.length(items.length);
			items.forEach((item) => {
				expect(offered.filter((text) => text.includes(item))).to.have.length(1);
			});
		});
		// Leave no half-typed item behind: it would be validated after the row is closed.
		cy.get(`${field} input`).clear().blur();
		open_row(false);
	};

	it("fills the row when an item of a Subcontracting Order is picked", () => {
		cy.intercept("GET", "/api/method/*.get_subcontracting_order_items*", {
			message: [
				{
					subcontracting_order: "SCO-1",
					subcontracting_order_item: "line-1",
					item_code: "FG-1",
					qty: 7,
					uom: "Nos",
					order_row: 1,
				},
			],
		}).as("order_items");

		open_new_asn();
		set_line(0, "subcontracting_order", "SCO-1");
		cy.wait("@order_items");
		line(0).should((row) => expect(row.item_code || "").to.eq(""));
		set_line(0, "item_code", "FG-1");
		line(0).should("include", {
			subcontracting_order_item: "line-1",
			item_code: "FG-1",
			qty: 7,
			uom: "Nos",
			order_row: 1,
		});
	});

	it("adds no lines for a picked order and fills the order line of each picked item", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_po_idx_order_context").then(
			(ctx) => {
				open_new_asn();
				set_line(0, "purchase_order", ctx.purchase_order);
				dropdown_of(0, ctx.item_codes);
				cy.window().its("cur_frm.doc.items.length").should("eq", 1);

				// The rows were created out of order, so Order Row has to come from idx.
				set_line(0, "item_code", ctx.item_codes[2]);
				line(0).should("include", { order_row: 3, qty: 5, rate: 500 });
				line(0).its("uom").should("not.be.empty");
				line(0).its("purchase_order_item").should("not.be.empty");
				cy.contains('.grid-row[data-idx="1"] [data-fieldname="order_row"]', "3");
			}
		);
	});

	it("takes the next order row for a repeated item and clears a row on a new order", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_po_idx_order_context").then(
			(ctx) => {
				const [first, second] = ctx.item_codes;
				const order_line = (order_row, item_code, qty) => ({
					purchase_order: ctx.purchase_order,
					purchase_order_item: `line-${order_row}`,
					item_code,
					qty,
					uom: "Nos",
					rate: 10,
					order_row,
				});
				// The third item has no Remaining Qty, so the server leaves it out.
				cy.intercept("GET", "/api/method/*.get_purchase_order_items*", {
					message: [
						order_line(1, first, 4),
						order_line(2, second, 6),
						order_line(3, first, 8),
					],
				}).as("order_items");

				open_new_asn();
				set_line(0, "purchase_order", ctx.purchase_order);
				cy.wait("@order_items");
				dropdown_of(0, [first, second]);
				set_line(0, "item_code", first);
				line(0).should("include", { order_row: 1, qty: 4 });

				add_line();
				line(1).should("include", { purchase_order: ctx.purchase_order });
				set_line(1, "item_code", first);
				line(1).should("include", { order_row: 3, qty: 8 });

				add_line();
				set_line(2, "item_code", first);
				cy.contains(".modal.show", `${first} is already on line 1`);
				line(2).should("include", { item_code: "", order_row: null });
				cy.window().its("cur_dialog").should("exist");
				cy.get(".modal.show .btn-modal-close").click();

				set_line(1, "item_code", second);
				line(1).should("include", {
					purchase_order_item: "line-2",
					order_row: 2,
					qty: 6,
				});

				set_line(1, "purchase_order", "");
				line(1).should("include", {
					item_code: "",
					purchase_order_item: "",
					qty: null,
					uom: "",
					rate: null,
					order_row: null,
				});
				cy.window().its("cur_frm.doc.items.length").should("eq", 3);
			}
		);
	});

	it("shows the real status in the list and on the form badge", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_asn_status_context").then(
			(names) => {
				cy.visit(route("asn"));
				["Received", "Closed"].forEach((status) => {
					cy.contains(".list-row", names[status], { timeout: 20000 })
						.find(".indicator-pill, .es-badge")
						.should("contain", status);
				});
				cy.visit(route(`asn/${names.Received}`));
				cy.get(".page-head .indicator-pill, .page-head .es-badge", {
					timeout: 20000,
				}).should("contain", "Received");
				cy.visit(route(`asn/${names.Closed}`));
				cy.get(".page-head .indicator-pill, .page-head .es-badge", {
					timeout: 20000,
				}).should("contain", "Closed");
			}
		);
	});

	it("cancelling a Job ASN deletes its draft Subcontracting Receipt without an error", () => {
		cy.seed_context(
			"asn_module.utils.cypress_helpers.seed_job_asn_draft_receipt_context"
		).then((ctx) => {
			expect(ctx.receipt_doctype).to.eq("Subcontracting Receipt");
			cy.call("frappe.client.get_count", {
				doctype: "Subcontracting Receipt",
				filters: { name: ctx.receipt },
			})
				.its("message")
				.should("eq", 1);

			cy.visit(route(`asn/${ctx.asn_name}`));
			cy.window().its("cur_frm.doc.name", { timeout: 20000 }).should("eq", ctx.asn_name);
			cy.get(".page-actions")
				.contains(/^\s*Cancel\s*$/)
				.click({ force: true });
			cy.contains(".modal.show", "Cancel", { timeout: 10000 });
			cy.window().its("cur_dialog").should("exist");
			cy.get(".modal.show .btn-modal-primary, .modal.show .btn-primary").click();

			cy.get(".page-head .indicator-pill, .page-head .es-badge", { timeout: 20000 }).should(
				"contain",
				"Cancelled"
			);
			cy.get(".msgprint-dialog, .modal.show").should("not.exist");
			cy.call("frappe.client.get_count", {
				doctype: "Subcontracting Receipt",
				filters: { name: ctx.receipt },
			})
				.its("message")
				.should("eq", 0);
		});
	});

	context("changing the supplier", () => {
		let ctx;
		const open_asn = (name, supplier) => {
			cy.visit(route(`asn/${name}`));
			cy.window().its("cur_frm.doc.name", { timeout: 20000 }).should("eq", name);
			wait_for_refresh(supplier);
		};
		// The remembered supplier is set in refresh, which runs after cur_frm.doc is loaded.
		const wait_for_refresh = (supplier) =>
			cy.window().its("cur_frm.__last_supplier").should("eq", supplier);
		const change_supplier = (supplier) =>
			cy.window().then((win) => win.cur_frm.set_value("supplier", supplier));
		const prompt_is_open = () => {
			cy.contains(".modal.show", "Changing supplier will clear all items", {
				timeout: 10000,
			});
			// Bootstrap ignores hide() while the modal is still fading in; cur_dialog is set once shown.
			cy.window().its("cur_dialog").should("exist");
		};

		beforeEach(() => {
			cy.seed_context(
				"asn_module.utils.cypress_helpers.seed_asn_supplier_change_context"
			).then((names) => {
				ctx = names;
			});
		});

		it("asks once and restores the old supplier on No", () => {
			open_asn(ctx.asn_name, ctx.supplier);
			change_supplier(ctx.other_supplier);
			prompt_is_open();
			cy.get(".modal.show").should("have.length", 1);
			cy.get(".modal.show .btn-modal-secondary").click();
			cy.window().its("cur_frm.doc.supplier").should("eq", ctx.supplier);
			cy.get(".modal.show").should("not.exist");
			cy.window().its("cur_frm.doc.items.length").should("be.gt", 0);
		});

		it("restores the opened ASN's own supplier after navigating between ASNs", () => {
			open_asn(ctx.asn_name, ctx.supplier);
			cy.window().then((win) => win.frappe.set_route("Form", "ASN", ctx.other_asn_name));
			cy.window().its("cur_frm.doc.name").should("eq", ctx.other_asn_name);
			wait_for_refresh(ctx.other_supplier);
			change_supplier(ctx.supplier);
			prompt_is_open();
			cy.get(".modal.show .btn-modal-secondary").click();
			cy.window().its("cur_frm.doc.supplier").should("eq", ctx.other_supplier);
			cy.get(".modal.show").should("not.exist");
		});

		it("clears the items and keeps the new supplier on Yes", () => {
			open_asn(ctx.asn_name, ctx.supplier);
			change_supplier(ctx.other_supplier);
			prompt_is_open();
			cy.get(".modal.show .btn-modal-primary, .modal.show .btn-primary").click();
			cy.window().its("cur_frm.doc.items.length").should("eq", 0);
			cy.window().its("cur_frm.doc.supplier").should("eq", ctx.other_supplier);
		});

		it("does not ask on a new ASN with only the blank row", () => {
			cy.visit(route("asn/new"));
			cy.window().its("cur_frm.doctype", { timeout: 20000 }).should("eq", "ASN");
			change_supplier(ctx.other_supplier);
			cy.window().its("cur_frm.doc.supplier").should("eq", ctx.other_supplier);
			cy.get(".modal.show").should("not.exist");
		});
	});
});
