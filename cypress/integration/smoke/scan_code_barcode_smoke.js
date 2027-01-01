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

	const BARCODE = '.frappe-control[data-fieldname="scan_code_barcode"]';
	const openWithCode = (doctype, code, docstatus) => {
		cy.visit(route(`${doctype}/new`));
		cy.window()
			.its("cur_frm.fields_dict.scan_code_barcode", { timeout: 20000 })
			.should("exist");
		cy.window().then((win) => {
			const { cur_frm: frm } = win;
			frm.doc[doctype === "asn" ? "scan_code_label" : "scan_code"] = code;
			frm.doc.docstatus = docstatus;
			frm.refresh_fields();
			frm.layout.refresh_dependency();
		});
	};

	["purchase-receipt", "subcontracting-receipt"].forEach((doctype) => {
		it(`shows on a submitted ${doctype} and not on a cancelled one`, () => {
			const code = "23456789ABCDEFGH";
			openWithCode(doctype, code, 1);
			expectBarcode(code);
			openWithCode(doctype, code, 2);
			cy.get(BARCODE).should("not.be.visible");
		});
	});

	// The API accepts any text in a read-only field, so a code is not always one of ours.
	["asn", "purchase-receipt"].forEach((doctype) => {
		it(`does not run script from a crafted code on ${doctype}`, () => {
			openWithCode(doctype, 'x" onerror="window.crafted_code_ran=1//', 1);
			cy.get(`${BARCODE} img`).should(($img) => {
				expect($img[0].hasAttribute("onerror"), "has an onerror handler").to.eq(false);
				expect($img[0].getAttribute("src")).to.contain("%22%20onerror");
			});
			cy.window().should("not.have.property", "crafted_code_ran");
		});
	});

	it("refuses the image to a guest", () => {
		cy.clearCookies();
		cy.request({
			url: "/api/method/asn_module.qr_engine.generate.scan_image?code=23456789ABCDEFGH&kind=barcode",
			failOnStatusCode: false,
		})
			.its("status")
			.should("eq", 403);
	});
});
