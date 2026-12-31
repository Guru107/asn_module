context("Portal refuses a fractional qty on a whole-number UOM", () => {
	let seeded;

	before(() => {
		cy.seed_context(
			"asn_module.utils.cypress_helpers.seed_portal_whole_number_uom_context"
		).then((data) => {
			seeded = data;
		});
	});

	beforeEach(() => {
		cy.login(seeded.portal_user, seeded.portal_password);
	});

	const fillAndSubmit = (qty) => {
		cy.intercept("GET", /search_purchase_order_items/).as("poItems");
		cy.visit("/asn_new", { failOnStatusCode: false });
		cy.get("#single-po-input", { timeout: 20000 }).clear().type(seeded.purchase_order);
		cy.get("#add-po-btn").click();
		cy.wait("@poItems", { timeout: 20000 });
		cy.get("#single-item-picker-list input[type='checkbox']", { timeout: 20000 })
			.first()
			.check({ force: true });
		cy.get("form#single-asn-form input[name='supplier_invoice_no']")
			.clear()
			.type(`WHOLE-E2E-${Date.now()}`);
		cy.fill_portal_asn_vehicle();
		cy.get("form#single-asn-form #calculated-amount").uncheck();
		cy.get("form#single-asn-form input[name='supplier_invoice_amount']").clear().type("100");
		cy.get("input[name='single_manual_qty']").first().clear().type(String(qty));
		cy.get("input[name='single_manual_rate']").first().clear().type("100");
		cy.get("button[form='single-asn-form']").click();
	};

	it("refuses 1.5 with the row and quantity", () => {
		fillAndSubmit(1.5);
		cy.get("#single-pane .alert.alert-danger", { timeout: 20000 })
			.should("contain", "1.5")
			.and("contain", "fraction");
	});

	it("accepts a whole quantity", () => {
		fillAndSubmit(2);
		cy.location("pathname", { timeout: 20000 }).should("match", /\/asn-/);
	});
});
