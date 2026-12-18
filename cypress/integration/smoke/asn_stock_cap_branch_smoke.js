context("Stock Cap setup as Stock Manager", () => {
	it("picks a Branch on Stock Cap Settings and on an Item Branch Cap", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_stock_manager_context").then(
			(seeded) => {
				cy.login(seeded.user, seeded.password);
				const prefix = Cypress.env("routePrefix") || "app";

				cy.visit(`/${prefix}/asn-stock-cap-settings/new`);
				cy.fill_field("branch", seeded.branch, "Link");
				cy.get("body").type("{ctrl}s");
				cy.url({ timeout: 20000 }).should("include", encodeURIComponent(seeded.branch));
				cy.get(".msgprint").should("not.exist");

				cy.visit(`/${prefix}/asn-item-branch-cap/new`);
				cy.fill_field("item", seeded.item, "Link");
				cy.fill_field("branch", seeded.branch, "Link");
				cy.get("body").type("{ctrl}s");
				cy.url({ timeout: 20000 }).should("include", encodeURIComponent(seeded.item));
				cy.get(".msgprint").should("not.exist");
			}
		);
	});
});
