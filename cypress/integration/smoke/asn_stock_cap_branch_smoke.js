context("ASN Stock Cap Settings as Stock Manager", () => {
	it("picks a Branch and saves without a Branch permission error", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_stock_manager_context").then(
			(seeded) => {
				cy.login(seeded.user, seeded.password);
				const prefix = Cypress.env("routePrefix") || "app";
				cy.visit(`/${prefix}/asn-stock-cap-settings/new`);
				cy.fill_field("branch", seeded.branch, "Link");
				cy.get("body").type("{ctrl}s");
				cy.url({ timeout: 20000 }).should("include", encodeURIComponent(seeded.branch));
				cy.get(".msgprint").should("not.exist");
			}
		);
	});
});
