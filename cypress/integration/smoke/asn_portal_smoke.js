context("ASN portal smoke", () => {
	let portalUser;
	let portalPassword;

	before(() => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_supplier_asn_context").then(
			(seededData) => {
				portalUser = seededData.portal_user;
				portalPassword = seededData.portal_password;
			}
		);
	});

	beforeEach(() => {
		cy.login(portalUser, portalPassword);
		cy.request("/api/method/frappe.auth.get_logged_user")
			.its("body.message")
			.should("eq", portalUser);
	});

	it("portal user sees their ASN list with at least one row", () => {
		cy.visit("/asn", { failOnStatusCode: false });
		cy.get(".list-group .list-group-item", { timeout: 20000 }).should(
			"have.length.greaterThan",
			0
		);
	});
});

context("ASN portal draft delete", () => {
	it("deletes the supplier's own draft from the list", () => {
		cy.seed_context(
			"asn_module.utils.cypress_helpers.seed_portal_draft_remaining_context"
		).then((seeded) => {
			cy.login(seeded.portal_user, seeded.portal_password);
			cy.visit("/asn", { failOnStatusCode: false });
			const button = (name) => `.asn-portal-delete-btn[data-asn-name="${name}"]`;
			cy.contains(".list-group-item", seeded.submitted_asn_name, { timeout: 20000 });
			cy.get(button(seeded.submitted_asn_name)).should("not.exist");

			cy.intercept("POST", /delete_portal_asn/).as("deleteDraft");
			// Cypress accepts window.confirm by default.
			cy.get(button(seeded.draft_name)).click();
			cy.wait("@deleteDraft").its("response.statusCode").should("eq", 200);
			cy.contains(".list-group-item", seeded.submitted_asn_name, { timeout: 20000 });
			cy.contains(".list-group-item", seeded.draft_name).should("not.exist");
		});
	});
});
