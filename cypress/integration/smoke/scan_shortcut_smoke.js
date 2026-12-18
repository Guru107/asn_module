context("Global scan shortcut", () => {
	beforeEach(() => {
		cy.login();
	});

	it("opens the Scan QR Code dialog on Ctrl+Shift+S", () => {
		cy.visit(`/${Cypress.env("routePrefix")}`);
		cy.window().its("frappe.ui.keys.handlers", { timeout: 20000 });
		cy.get("body").trigger("keydown", { keyCode: 83, ctrlKey: true, shiftKey: true });
		cy.contains(".modal.show .modal-title", "Scan QR Code", { timeout: 10000 }).should(
			"be.visible"
		);
		cy.contains(".modal.show", "Scan or paste code");
	});

	it("opens the dialog on Ctrl+Shift+S while a form field has focus, without stacking", () => {
		cy.visit(`/${Cypress.env("routePrefix")}/asn/new`);
		cy.window().its("cur_frm.doctype", { timeout: 20000 }).should("eq", "ASN");
		cy.get(".frappe-control[data-fieldtype='Data'] input:visible", { timeout: 10000 })
			.first()
			.focus()
			.trigger("keydown", { keyCode: 83, ctrlKey: true, shiftKey: true });
		cy.contains(".modal.show .modal-title", "Scan QR Code", { timeout: 10000 }).should(
			"be.visible"
		);
		cy.get(".modal.show input:visible")
			.first()
			.trigger("keydown", { keyCode: 83, ctrlKey: true, shiftKey: true });
		cy.get(".modal.show").should("have.length", 1);
	});
});
