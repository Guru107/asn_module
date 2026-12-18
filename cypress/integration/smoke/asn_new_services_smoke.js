context("ASN New Services smoke", () => {
	let seeded;

	before(() => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_supplier_context").then((data) => {
			seeded = data;
		});
	});

	beforeEach(() => {
		cy.login(seeded.portal_user, seeded.portal_password);
		cy.request("/api/method/frappe.auth.get_logged_user")
			.its("body.message")
			.should("eq", seeded.portal_user);
	});

	it("asn-new page renders without errors", () => {
		cy.visit("/asn_new", { failOnStatusCode: false });
		cy.get(".asn-new-page", { timeout: 20000 }).should("exist");
		cy.get("#single-tab", { timeout: 20000 })
			.should("be.visible")
			.and("have.attr", "href", "#single");
		cy.get("#bulk-tab", { timeout: 20000 })
			.should("be.visible")
			.and("have.attr", "href", "#bulk");
		cy.get("form#single-asn-form input[name='mode'][value='single']", {
			timeout: 20000,
		}).should("exist");
		cy.get("form#asn-bulk-upload-form input[name='mode'][value='bulk']", {
			timeout: 20000,
		}).should("exist");
	});

	it("bulk upload refuses a blank vehicle number with its row and invoice", () => {
		const csv = [
			"supplier_invoice_no,supplier_invoice_date,expected_delivery_date,lr_no,lr_date,transporter_name,vehicle_number,driver_contact,supplier_invoice_amount,purchase_order,sr_no,item_code,qty,rate",
			"BLANKVEH-1,2026-04-01,2026-04-10,,,Transporter,,,100,PO-X,1,ITEM-X,1,100",
		].join("\n");
		cy.visit("/asn_new", { failOnStatusCode: false });
		cy.get("#bulk-tab", { timeout: 20000 }).click();
		cy.get("#asn-bulk-file-input").selectFile(
			{ contents: Cypress.Buffer.from(csv), fileName: "blank.csv", mimeType: "text/csv" },
			{ force: true }
		);
		cy.get("form#asn-bulk-upload-form button[type='submit']").click();
		cy.get("#bulk-pane .alert.alert-danger", { timeout: 15000 })
			.should("contain", "BLANKVEH-1")
			.and("contain", "Row 2")
			.and("contain", "vehicle_number");
	});

	it("bulk upload names text in a number column and creates nothing", () => {
		const header =
			"supplier_invoice_no,supplier_invoice_date,expected_delivery_date,lr_no,lr_date,transporter_name,vehicle_number,driver_contact,supplier_invoice_amount,purchase_order,sr_no,item_code,qty,rate";
		const csv = [
			header,
			"NONNUM-1,2026-04-01,2026-04-10,,,Transporter,MH12AB1234,,100,PO-X,1,ITEM-X,1,x",
			"NONNUM-2,2026-04-01,2026-04-10,,,Transporter,MH12AB1234,,abc,PO-X,1,ITEM-X,1,100",
		].join("\n");
		cy.visit("/asn_new", { failOnStatusCode: false });
		cy.get("#bulk-tab", { timeout: 20000 }).click();
		cy.get("#asn-bulk-file-input").selectFile(
			{ contents: Cypress.Buffer.from(csv), fileName: "nonnum.csv", mimeType: "text/csv" },
			{ force: true }
		);
		cy.get("form#asn-bulk-upload-form button[type='submit']").click();
		cy.get("#bulk-pane .alert.alert-danger", { timeout: 15000 })
			.should("contain", "Row 2: rate is not a number")
			.and("contain", "Row 3: supplier_invoice_amount is not a number");
		// The portal user cannot read ASNs over REST; count as Administrator.
		cy.login();
		cy.call("frappe.client.get_count", {
			doctype: "ASN",
			filters: [["supplier_invoice_no", "like", "NONNUM-%"]],
		})
			.its("message")
			.should("eq", 0);
	});
});

context("ASN New portal PO item order", () => {
	it("lists the picked purchase order's items in idx order", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_po_idx_order_context").then(
			(ctx) => {
				cy.login(ctx.portal_user, ctx.portal_password);
				cy.visit("/asn_new", { failOnStatusCode: false });
				cy.get("#single-po-input", { timeout: 20000 }).clear().type(ctx.purchase_order);
				cy.get("#add-po-btn").click();
				cy.get("#single-item-picker-list .asn-item-picker-title", {
					timeout: 20000,
				}).should(($titles) => {
					expect($titles.toArray().map((el) => el.textContent)).to.deep.equal(
						ctx.item_codes
					);
				});
			}
		);
	});
});
