context("Portal draft restore when the picker hides the fully shipped PO line", () => {
	let seeded;

	before(() => {
		cy.seed_context(
			"asn_module.utils.cypress_helpers.seed_portal_draft_hidden_line_context"
		).then((data) => {
			seeded = data;
		});
	});

	beforeEach(() => {
		cy.login(seeded.portal_user, seeded.portal_password);
	});

	it("renders the stored row and surfaces the over-qty error on Save", () => {
		cy.intercept("GET", /search_purchase_order_items/).as("poItems");
		cy.visit(`/asn_new?asn_name=${encodeURIComponent(seeded.draft_name)}`, {
			failOnStatusCode: false,
		});
		cy.get("form#single-asn-form", { timeout: 20000 }).should("exist");
		cy.get("form#single-asn-form input[name='asn_name']").should(
			"have.value",
			seeded.draft_name
		);
		cy.wait("@poItems");

		// The picker omits the line (Remaining Qty 0 after the other notice shipped all
		// 10). The stored draft row must still render instead of being dropped.
		cy.get("#single-item-picker-list .asn-item-picker-empty", { timeout: 20000 }).should(
			"contain",
			"No items found"
		);
		cy.get("#single-manual-rows .single-row", { timeout: 20000 }).should("have.length", 1);
		cy.get("#single-manual-rows input[name='single_manual_purchase_order']")
			.first()
			.should("have.value", seeded.purchase_order);
		cy.get("#single-manual-rows input[name='single_manual_sr_no']")
			.first()
			.should("have.value", "1");

		// Saving over the shipped line must surface the server's per-row over-qty error
		// and keep the row, not delete it silently.
		cy.get("#single-manual-rows input[name='single_manual_qty']").first().clear().type("6");
		cy.fill_portal_asn_vehicle();
		cy.get("button[form='single-asn-form']").click();
		cy.get("#single-pane .alert.alert-danger", { timeout: 20000 }).should(
			"contain",
			"exceeds remaining"
		);
		cy.get("#single-manual-rows .single-row", { timeout: 20000 }).should("have.length", 1);
	});

	it("locks the invoice amount while Calculated amount is ticked", () => {
		cy.visit(`/asn_new?asn_name=${encodeURIComponent(seeded.draft_name)}`, {
			failOnStatusCode: false,
		});
		cy.get("#single-manual-rows .single-row", { timeout: 20000 }).should("have.length", 1);
		cy.get("#calculated-amount").should("be.checked");
		cy.get("#supplier-invoice-amount").should("have.attr", "readonly");

		cy.get("#calculated-amount").uncheck();
		cy.get("#supplier-invoice-amount").clear().type("123");
		cy.get("#calculated-amount").check();
		cy.get("#supplier-invoice-amount").should("have.attr", "readonly");

		// Rows without a rate leave nothing to calculate from.
		const rate = () => cy.get("#single-manual-rows input[name='single_manual_rate']").first();
		rate().clear().type("0").blur();
		cy.get("#calculated-amount").should("not.be.checked");
		cy.get("#supplier-invoice-amount").should("not.have.attr", "readonly");
		cy.get("#supplier-invoice-amount").should("have.value", "");
		cy.get("#calculated-amount").click().should("not.be.checked");
		rate().clear().type("5").blur();
		cy.get("#calculated-amount").should("be.checked");

		// A box the supplier unticked stays unticked, with the amount they typed.
		cy.get("#calculated-amount").uncheck();
		cy.get("#supplier-invoice-amount").clear().type("99");
		rate().clear().type("0").blur();
		rate().clear().type("5").blur();
		cy.get("#calculated-amount").should("not.be.checked");
		cy.get("#supplier-invoice-amount").should("have.value", "99");
	});

	it("keeps a typed amount after a reload", () => {
		const draft_url = `/asn_new?asn_name=${encodeURIComponent(seeded.draft_name)}`;
		const rate = () => cy.get("#single-manual-rows input[name='single_manual_rate']").first();
		cy.visit(draft_url, { failOnStatusCode: false });
		cy.get("#single-manual-rows .single-row", { timeout: 20000 }).should("have.length", 1);
		rate().clear().type("0").blur();
		cy.get("#calculated-amount").should("not.be.checked");
		cy.get("#supplier-invoice-amount").clear().type("99");
		// The line is fully shipped, so the save is refused and the page comes back as posted.
		cy.get("#single-manual-rows input[name='single_manual_qty']").first().clear().type("6");
		cy.get("button[form='single-asn-form']").click();
		cy.get("#single-pane .alert.alert-danger", { timeout: 20000 }).should("exist");
		cy.get("#single-manual-rows .single-row", { timeout: 20000 }).should("have.length", 1);
		rate().clear().type("5").blur();
		cy.get("#calculated-amount").should("not.be.checked");
		cy.get("#supplier-invoice-amount").should("have.value", "99");
	});

	it("warns about a typed amount before submitting", () => {
		const asked = cy.stub().returns(false);
		cy.on("window:confirm", asked);
		const submit = () => {
			cy.visit(`/asn/${seeded.draft_name.toLowerCase()}`);
			cy.get("#asn-portal-submit-detail", { timeout: 20000 }).click();
		};
		submit();
		cy.wrap(asked).should("have.been.calledOnce");
		cy.wrap(asked).should("not.have.been.calledWithMatch", "does not match");

		cy.seed_context("frappe.client.set_value", {
			doctype: "ASN",
			name: seeded.draft_name,
			fieldname: { calculated_amount: 0, supplier_invoice_amount: 99 },
		});
		cy.login(seeded.portal_user, seeded.portal_password);
		submit();
		cy.wrap(asked).should(
			"have.been.calledWithMatch",
			/99.* does not match the calculated amount of .*\d/
		);
	});

	it("lets a Job ASN's amount be typed before any item is ticked", () => {
		cy.intercept("GET", /search_open_subcontracting_orders/, {
			message: [{ value: "SCO-1", label: "SCO-1", name: "SCO-1" }],
		});
		cy.visit("/asn_new", { failOnStatusCode: false });
		cy.get("#calculated-amount", { timeout: 20000 }).should("be.checked");
		cy.get("#single-sco-input").click().type("SCO-1");
		cy.get("#asn-sco-suggestions button", { timeout: 20000 }).first().trigger("mousedown");
		cy.get("#calculated-amount").should("not.be.checked");
		cy.get("#supplier-invoice-amount").type("75").should("have.value", "75");
	});
});
