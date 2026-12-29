const route = (path) => {
	const p = path.replace(/^\//, "");
	return `/${Cypress.env("routePrefix")}/${p}`;
};

context("ASN scan station", () => {
	let seededData;

	before(() => {
		cy.login();
		cy.seed_context("asn_module.utils.cypress_helpers.seed_scan_station_context").then(
			(result) => {
				seededData = result;
			}
		);
	});

	beforeEach(() => {
		// Cypress test isolation clears the session between tests.
		cy.login();
		cy.stub_new_tab();
	});

	it("renders scan input and rejects URLs without code query parameter", () => {
		cy.visit(route("scan-station"));
		cy.get(".scan-input", { timeout: 20000 }).should("be.visible");
		cy.get(".scan-input").clear();
		cy.get(".scan-input").type("https://example.com/api?token=old{enter}");
		cy.get(".scan-error", { timeout: 15000 }).should("be.visible");
		cy.get(".scan-error").should("contain", "missing the code query parameter");
	});

	it("successful scan stays on the station and lists the created document by name", () => {
		cy.visit(route("scan-station"));
		cy.get(".scan-input", { timeout: 20000 }).should("be.visible");
		cy.get(".scan-input").clear();
		cy.get(".scan-input").type(seededData.scan_code);
		cy.location("pathname", { timeout: 20000 }).should("include", "scan-station");
		// v15 renders show_alert as .alert.desk-alert; v16 renders a toast.
		// The created-document link is the version-neutral target.
		// Look inside the alert: Recent Scans links to receipts of earlier scans.
		cy.contains(/Purchase Receipt .* created from ASN/, { timeout: 20000 })
			.find('a[href*="/purchase-receipt/"]')
			.should("be.visible")
			.and("have.attr", "href")
			.and("include", "/purchase-receipt/");
		cy.get("@openTab").should("not.have.been.called");
		cy.get(".scan-input").should("be.focused");
		// Gate Pass Mode is off: the receipt is a Material receipt, not the site's "Job" default.
		cy.contains(/Purchase Receipt .* created from ASN/)
			.find('a[href*="/purchase-receipt/"]')
			.invoke("attr", "href")
			.then((href) => {
				const name = decodeURIComponent(href.split("/purchase-receipt/")[1]);
				cy.request(`/api/resource/Purchase Receipt/${encodeURIComponent(name)}`)
					.its("body.data.custom_purchase_receipt_type")
					.should("eq", "Material");
				// The newest entry names the document and opens it in a new tab.
				cy.get(".scan-history-list .list-group-item")
					.first()
					.should("contain", `Purchase Receipt ${name}`)
					.and("have.attr", "target", "_blank")
					.and("have.attr", "href")
					// The desk is /app on v15 and /desk on v16.
					.and("be.oneOf", [
						`/app/purchase-receipt/${encodeURIComponent(name)}`,
						`/desk/purchase-receipt/${encodeURIComponent(name)}`,
					]);
			});
	});

	it("second scan of the same code opens the existing document instead of failing", () => {
		cy.visit(route("scan-station"));
		cy.get(".scan-input", { timeout: 20000 }).should("be.visible");
		cy.get(".scan-input").clear();
		cy.get(".scan-input").type(seededData.scan_code);
		cy.contains(/Existing .*Purchase Receipt/, { timeout: 20000 })
			.find('a[href*="/purchase-receipt/"]')
			.should("be.visible");
		cy.get("@openTab").should("not.have.been.called");
		cy.get(".scan-error").should("not.be.visible");
	});

	it("a failed scan names the scanned document and is not a link", () => {
		const log = { scan_timestamp: "2026-01-01 10:00:00", action: "create_purchase_receipt" };
		cy.intercept("**/api/method/frappe.client.get_list*", (req) => {
			if (!/Scan(\+|%20| )Log/.test(JSON.stringify(req.body))) return;
			req.reply({
				message: [
					{
						...log,
						name: "SCAN-1",
						result: "Failure",
						source_doctype: "ASN",
						source_name: "ASN-<b>1</b>",
						error_message: "Not allowed",
					},
					// What dispatch logs for a code it does not know.
					{
						...log,
						name: "SCAN-2",
						action: "unknown",
						result: "Failure",
						source_doctype: "User",
						source_name: "Administrator",
						error_message: "Unknown code",
					},
				],
			});
		});
		cy.visit(route("scan-station"));
		cy.get(".scan-history-list .list-group-item", { timeout: 20000 })
			.should("have.length", 2)
			.and("not.have.attr", "href");
		cy.get(".scan-history-list").should("contain", "ASN ASN-<b>1</b>");
		cy.get(".scan-history-list").should("not.contain", "Administrator");
	});

	it("takes the focus back when the user returns to the station's tab, but not from a dialog", () => {
		cy.visit(route("scan-station"));
		cy.get(".scan-input", { timeout: 20000 }).should("be.focused").blur();
		cy.window().trigger("focus");
		cy.get(".scan-input").should("be.focused");

		cy.get("body").trigger("keydown", { keyCode: 83, ctrlKey: true, shiftKey: true });
		cy.get('.modal.show input[data-fieldname="scan_input"]', { timeout: 10000 }).should(
			"be.focused"
		);
		cy.window().trigger("focus");
		cy.get('.modal.show input[data-fieldname="scan_input"]').should("be.focused");
	});

	it("two simultaneous scans of one fresh code both succeed and make one draft receipt", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_scan_race_context").then(
			({ asns }) => {
				cy.visit(route("scan-station"));
				cy.get(".scan-input", { timeout: 20000 }).should("be.visible");
				// Same POST the station sends. Each ASN is raced separately to raise the chance of a collision.
				cy.window().then(async (win) => {
					const post = (code) =>
						win
							.fetch("/api/method/asn_module.qr_engine.dispatch.dispatch", {
								method: "POST",
								headers: {
									"Content-Type": "application/x-www-form-urlencoded",
									"X-Frappe-CSRF-Token": win.frappe.csrf_token,
									Accept: "application/json",
								},
								body: new win.URLSearchParams({ code, device_info: "Desktop" }),
							})
							.then(async (response) => ({
								ok: response.ok,
								body: await response.json(),
							}));
					// dispatch answers a lost lock race (deadlock, or MariaDB snapshot isolation on
					// Frappe 16) with "Scan it again": nothing saved, the rescan finds the winner's
					// draft. That is the station's documented recovery, so scan once more.
					let rescans = 0;
					const scan = async (code) => {
						let result = await post(code);
						if (JSON.stringify(result.body).includes("Scan it again")) {
							rescans += 1;
							result = await post(code);
						}
						return result;
					};
					for (const { scan_code } of asns) {
						const results = await Promise.all([scan(scan_code), scan(scan_code)]);
						results.forEach(({ ok, body }) => {
							expect(ok, JSON.stringify(body)).to.eq(true);
							expect(body.message.success, JSON.stringify(body)).to.eq(true);
							expect(body.message.name).to.be.a("string").and.not.empty;
						});
					}
					cy.log(`rescans after a lost lock race: ${rescans}`);
				});
				asns.forEach(({ asn_name }) => {
					cy.call("frappe.client.get_count", {
						doctype: "Purchase Receipt",
						filters: { asn: asn_name, docstatus: 0 },
					})
						.its("message")
						.should("eq", 1);
				});
			}
		);
	});
});
