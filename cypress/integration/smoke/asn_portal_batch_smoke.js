context("Portal single ASN splits an order line by batch", () => {
	let seeded;

	before(() => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_portal_batch_context").then(
			(data) => {
				seeded = data;
			}
		);
	});

	beforeEach(() => {
		cy.login(seeded.portal_user, seeded.portal_password);
	});

	const field = (name, row) => cy.get(`#single-manual-rows input[name='${name}']`).eq(row);
	const rows = () => cy.get("#single-manual-rows .single-row", { timeout: 20000 });

	it("saves two batches, restores both on Edit and removes only one of them", () => {
		cy.intercept("GET", /search_purchase_order_items/).as("poItems");
		cy.visit("/asn_new", { failOnStatusCode: false });
		cy.get("#single-po-input", { timeout: 20000 }).clear().type(seeded.purchase_order);
		cy.get("#add-po-btn").click();
		cy.wait("@poItems", { timeout: 20000 });
		cy.get("#single-item-picker-list input[type='checkbox']", { timeout: 20000 })
			.first()
			.check({ force: true });

		field("single_manual_batch_no", 0).type("LOT-A");
		field("single_manual_qty", 0).clear().type("4");
		field("single_manual_rate", 0).clear().type("123");
		cy.get("#single-manual-rows .add-batch-row").click();
		rows().should("have.length", 2);
		field("single_manual_rate", 1).should("have.value", "123");
		field("single_manual_batch_no", 1).type("LOT-B");
		field("single_manual_qty", 1).clear().type("6");

		// No vehicle number or amount: the unfinished draft reopens in the form.
		cy.get("form#single-asn-form input[name='supplier_invoice_no']").type(
			`BATCH-E2E-${Date.now()}`
		);
		cy.get("button[form='single-asn-form']").click();
		cy.location("search", { timeout: 20000 }).should("contain", "asn_name=");

		rows().should("have.length", 2);
		field("single_manual_batch_no", 0).should("have.value", "LOT-A");
		field("single_manual_qty", 0).should("have.value", "4");
		field("single_manual_batch_no", 1).should("have.value", "LOT-B");
		field("single_manual_qty", 1).should("have.value", "6");

		cy.get("#single-manual-rows .remove-row").first().click();
		rows().should("have.length", 1);
		field("single_manual_batch_no", 0).should("have.value", "LOT-B");
		cy.get("#single-item-picker-list input[type='checkbox']").first().should("be.checked");
	});
});
