// The Link value reaches frm.doc only after a server check (validate_link), so a save sent
// straight after typing can see the field empty. Commit it and wait for the form to hold it.
const fill_link = (fieldname, value) => {
	cy.fill_field(fieldname, value, "Link");
	cy.get(`[data-fieldname="${fieldname}"] input`).first().focus().blur();
	cy.window().its(`cur_frm.doc.${fieldname}`, { timeout: 15000 }).should("eq", value);
};

context("Stock Cap setup as Stock Manager", () => {
	it("picks a Branch on Stock Cap Settings and on an Item Branch Cap", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_stock_manager_context").then(
			(seeded) => {
				cy.login(seeded.user, seeded.password);
				const prefix = Cypress.env("routePrefix") || "app";

				cy.visit(`/${prefix}/asn-stock-cap-settings/new`);
				fill_link("branch", seeded.branch);
				cy.get("body").type("{ctrl}s");
				cy.url({ timeout: 20000 }).should("include", encodeURIComponent(seeded.branch));
				cy.get(".msgprint").should("not.exist");

				cy.visit(`/${prefix}/asn-item-branch-cap/new`);
				fill_link("item", seeded.item);
				fill_link("branch", seeded.branch);
				cy.get("body").type("{ctrl}s");
				cy.url({ timeout: 20000 }).should("include", encodeURIComponent(seeded.item));
				cy.get(".msgprint").should("not.exist");
			}
		);
	});
});
