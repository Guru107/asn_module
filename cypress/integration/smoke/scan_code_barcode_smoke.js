const route = (path) => `/${Cypress.env("routePrefix")}/${path}`;

const expectBarcode = (code) =>
	cy
		.get('.frappe-control[data-fieldname="scan_code_barcode"] img', { timeout: 20000 })
		.scrollIntoView()
		.should(($img) => {
			expect($img.attr("src")).to.contain(`code=${code}&kind=barcode`);
			expect($img[0].naturalWidth, "the image loaded").to.be.greaterThan(0);
		});

context("Scan Code barcode on desk forms", () => {
	beforeEach(() => {
		cy.login();
	});

	it("shows on a submitted ASN and not on a new one", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_minimal_asn").then(
			({ asn_name }) => {
				cy.visit(route(`asn/${asn_name}`));
				cy.window()
					.its("cur_frm.doc.scan_code_label", { timeout: 20000 })
					.should("have.length", 16)
					.then(expectBarcode);
			}
		);
		cy.visit(route("asn/new"));
		cy.window().its("cur_frm.doc.docstatus", { timeout: 20000 }).should("eq", 0);
		cy.get('.frappe-control[data-fieldname="scan_code_barcode"]').should("not.be.visible");
	});

	["purchase-receipt", "subcontracting-receipt"].forEach((doctype) => {
		it(`shows on a ${doctype} that has a code`, () => {
			const code = "23456789ABCDEFGH";
			cy.visit(route(`${doctype}/new`));
			cy.window()
				.its("cur_frm.fields_dict.scan_code_barcode", { timeout: 20000 })
				.should("exist");
			cy.window().then((win) => {
				win.cur_frm.doc.scan_code = code;
				win.cur_frm.refresh_fields();
				win.cur_frm.layout.refresh_dependency();
			});
			expectBarcode(code);
		});
	});
});
