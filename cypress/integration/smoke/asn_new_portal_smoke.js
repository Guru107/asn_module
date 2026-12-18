context("ASN New portal smoke", () => {
	let portalUser;
	let portalPassword;
	let purchaseOrders;

	before(() => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_supplier_context").then(
			(seededData) => {
				portalUser = seededData.portal_user;
				portalPassword = seededData.portal_password;
				purchaseOrders = seededData.purchase_orders || [];
			}
		);
	});

	beforeEach(() => {
		cy.login(portalUser, portalPassword);
		cy.request("/api/method/frappe.auth.get_logged_user")
			.its("body.message")
			.should("eq", portalUser);
	});

	it("renders single-mode form without errors", () => {
		cy.visit("/asn_new", { failOnStatusCode: false });
		cy.get(".asn-new-page", { timeout: 20000 }).should("exist");
		cy.get("#single-pane.active form#single-asn-form", { timeout: 20000 }).should("exist");
		cy.get("form#single-asn-form input[name='supplier_invoice_no']", {
			timeout: 20000,
		}).should("exist");
	});

	it("selects items and auto-populates manual rows", () => {
		let poName = purchaseOrders[0].name;

		const setPo = (name) => {
			cy.get("#single-po-input", { timeout: 20000 }).clear().type(name);
			cy.get("#add-po-btn").click();
			cy.get("#single-item-picker", { timeout: 20000 }).should("be.visible");
		};

		cy.visit("/asn_new", { failOnStatusCode: false });
		setPo(poName);
		cy.get("body").then(($body) => {
			const noItems =
				$body.find("#single-item-picker-list .asn-item-picker-empty").length > 0;
			if (noItems && purchaseOrders[1]) {
				poName = purchaseOrders[1].name;
				setPo(poName);
			}
		});
		cy.get("input[name='selected_purchase_orders']", { timeout: 20000 })
			.invoke("val")
			.as("effectivePo");
		cy.get("#single-item-picker-list input[type='checkbox']", { timeout: 20000 }).should(
			"have.length.greaterThan",
			0
		);
		cy.get("#single-item-picker-list input[type='checkbox']").first().check({ force: true });
		cy.get("#single-manual-rows .single-row", { timeout: 20000 }).should("have.length", 1);
		cy.get("@effectivePo").then((effectivePo) => {
			cy.get("#single-manual-rows input[name='single_manual_purchase_order']")
				.first()
				.should("have.value", String(effectivePo));
		});
		cy.get("#single-item-picker-list input[type='checkbox']").first().uncheck({ force: true });
		cy.get("#single-manual-rows .single-row", { timeout: 20000 }).should("have.length", 0);
	});

	[
		[1366, 768],
		[1280, 720],
	].forEach(([width, height]) => {
		it(`keeps the row remove button visible at ${width}x${height}`, () => {
			cy.viewport(width, height);
			cy.visit("/asn_new", { failOnStatusCode: false });
			const tryPo = (index) => {
				cy.get("#single-po-input", { timeout: 20000 })
					.clear()
					.type(purchaseOrders[index].name);
				cy.get("#add-po-btn").click();
				cy.get("#single-item-picker", { timeout: 20000 }).should("be.visible");
				cy.get("#single-item-picker-list").then(($list) => {
					if (
						$list.find("input[type='checkbox']").length === 0 &&
						purchaseOrders[index + 1]
					) {
						tryPo(index + 1);
					}
				});
			};
			tryPo(0);
			cy.get("#single-item-picker-list input[type='checkbox']", { timeout: 20000 })
				.first()
				.check({ force: true });
			cy.get("#single-manual-rows .single-row .remove-row", { timeout: 20000 })
				.first()
				.should("be.visible")
				.then(($btn) => {
					const btn = $btn[0].getBoundingClientRect();
					const box = $btn.closest(".asn-new-manual-rows")[0].getBoundingClientRect();
					expect(btn.right, "button right edge within table").to.be.at.most(box.right);
					expect(btn.left, "button left edge within table").to.be.at.least(box.left);
					expect(btn.right, "button within viewport").to.be.at.most(width);
				});
			cy.get("#single-manual-rows .single-row .remove-row").first().click();
			cy.get("#single-manual-rows .single-row").should("have.length", 0);
		});
	});

	it("renders bulk-mode form without errors", () => {
		cy.visit("/asn_new", { failOnStatusCode: false });
		cy.get(".asn-new-page", { timeout: 20000 }).should("exist");
		cy.get(".nav-link[aria-controls='bulk-pane']", { timeout: 20000 })
			.should("have.attr", "href", "#bulk")
			.click();
		cy.location("hash", { timeout: 20000 }).should("eq", "#bulk");
		cy.get("form#asn-bulk-upload-form", { timeout: 20000 }).should("exist");
		cy.get("form#asn-bulk-upload-form input#asn-bulk-file-input", {
			timeout: 20000,
		}).should("exist");
	});
});
