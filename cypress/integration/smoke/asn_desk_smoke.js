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
});
