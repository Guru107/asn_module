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

	const openPageWithOneRow = (width, height) => {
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
		cy.get("#single-manual-rows .single-row", { timeout: 20000 }).should("have.length", 1);
	};

	[
		[1280, 720],
		[1400, 800],
		[1920, 1080],
	].forEach(([width, height]) => {
		it(`fits every item column without sideways scroll at ${width}x${height}`, () => {
			openPageWithOneRow(width, height);
			cy.get("#single-manual-rows .remove-row").first().should("be.visible");
			cy.get(".asn-new-manual-rows").then(($table) => {
				const table = $table[0];
				const box = table.getBoundingClientRect();
				expect(table.scrollWidth, "no horizontal scroll").to.be.at.most(table.clientWidth);

				const btn = $table.find(".remove-row")[0].getBoundingClientRect();
				expect(btn.right, "button right edge within table").to.be.at.most(box.right);
				expect(btn.left, "button left edge within table").to.be.at.least(box.left);
				expect(btn.right, "button within viewport").to.be.at.most(width);

				const headCells = $table.find(".asn-new-manual-head > span").toArray();
				const rowCells = $table.find(".single-row").first().children().toArray();
				expect(headCells.length, "header and row column count").to.eq(rowCells.length);
				headCells.forEach((cell, i) => {
					const h = cell.getBoundingClientRect();
					const r = rowCells[i].getBoundingClientRect();
					if (i === headCells.length - 1) {
						// the remove cell is centred in its track, so compare centres
						const centre = (rect) => (rect.left + rect.right) / 2;
						expect(
							Math.abs(centre(h) - centre(r)),
							`column ${i} centre`
						).to.be.at.most(2);
						return;
					}
					expect(Math.abs(h.left - r.left), `column ${i} left`).to.be.at.most(2);
					expect(Math.abs(h.right - r.right), `column ${i} right`).to.be.at.most(2);
				});
			});
			cy.screenshot(`asn-new-${width}`);
			cy.get("#single-manual-rows .remove-row").first().click();
			cy.get("#single-manual-rows .single-row").should("have.length", 0);
		});
	});

	it("keeps the stacked mobile layout below 768px", () => {
		openPageWithOneRow(390, 844);
		cy.get(".asn-new-manual-head").should("not.be.visible");
		cy.get("#single-manual-rows .single-row .asn-new-cell-label").first().should("be.visible");
		cy.get("#single-manual-rows .single-row").then(($row) => {
			expect(getComputedStyle($row[0]).gridTemplateColumns.split(" ").length).to.eq(1);
		});
		cy.screenshot("asn-new-390");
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
