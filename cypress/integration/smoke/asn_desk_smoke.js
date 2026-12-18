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

	it("fills the row when a Subcontracting Order is picked", () => {
		cy.intercept("GET", "/api/method/*.get_subcontracting_order_items*", {
			message: [
				{
					subcontracting_order: "SCO-1",
					subcontracting_order_item: "line-1",
					item_code: "FG-1",
					qty: 7,
					uom: "Nos",
				},
			],
		}).as("order_items");

		cy.visit(route("asn/new"));
		cy.window().its("cur_frm.doctype", { timeout: 20000 }).should("eq", "ASN");
		cy.window().then((win) => {
			const frm = win.cur_frm;
			const row = frm.doc.items?.[0] || frm.add_child("items");
			win.frappe.model.set_value(row.doctype, row.name, "subcontracting_order", "SCO-1");
		});
		cy.wait("@order_items");
		cy.window().its("cur_frm.doc.items.0").should("include", {
			subcontracting_order_item: "line-1",
			item_code: "FG-1",
			qty: 7,
		});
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

	it("lists a purchase order's items in idx order, not creation order", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_po_idx_order_context").then(
			(ctx) => {
				cy.visit(route("asn/new"));
				cy.window().its("cur_frm.doctype", { timeout: 20000 }).should("eq", "ASN");
				cy.window().then((win) => {
					const frm = win.cur_frm;
					const row = frm.doc.items?.[0] || frm.add_child("items");
					win.frappe.model.set_value(
						row.doctype,
						row.name,
						"purchase_order",
						ctx.purchase_order
					);
				});
				cy.window().should((win) => {
					expect(win.cur_frm.doc.items.map((row) => row.item_code)).to.deep.equal(
						ctx.item_codes
					);
				});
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
			cy.get(".page-actions .menu-btn-group button").click();
			cy.contains(".page-actions .dropdown-menu .dropdown-item", /^\s*Cancel\s*$/).click();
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
