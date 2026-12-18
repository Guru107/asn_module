context("ASN Item Rate Difference as Accounts User", () => {
	it("shows the rate-difference row without a Purchase Order permission error", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_rate_difference_context").then(
			(seeded) => {
				cy.login(seeded.user, seeded.password);
				cy.intercept("POST", /query_report\.run/).as("run");
				const prefix = Cypress.env("routePrefix") || "app";
				cy.visit(
					`/${prefix}/query-report/ASN Item Rate Difference?asn=${seeded.asn_name}`
				);
				cy.wait("@run", { timeout: 30000 }).its("response.statusCode").should("eq", 200);
				cy.get(".dt-row", { timeout: 20000 }).should("contain", seeded.asn_name);
				cy.get(".msgprint").should("not.exist");
			}
		);
	});
});
