const route = (path) => {
	const p = path.replace(/^\//, "");
	return `/${Cypress.env("routePrefix")}/${p}`;
};

context("ASN desk", () => {
	beforeEach(() => {
		cy.login();
		// Most tests use orders that do not exist, and the server refuses to total those.
		cy.intercept("POST", "/api/method/*.get_invoice_amount*", { message: {} });
	});

	it("opens ASN list without console errors", () => {
		cy.visit(route("asn"));
		cy.get(".page-head, .standard-list-section, .list-row-head", { timeout: 20000 }).should(
			"exist"
		);
	});

	const open_new_asn = () => {
		cy.visit(route("asn/new"));
		cy.window().its("cur_frm.doctype", { timeout: 20000 }).should("eq", "ASN");
		cy.window().then((win) => {
			if (!win.cur_frm.doc.items?.length) {
				win.cur_frm.add_child("items");
				win.cur_frm.refresh_field("items");
			}
		});
	};
	const set_line = (index, fieldname, value) =>
		cy.window().then((win) => {
			const row = win.cur_frm.doc.items[index];
			return win.frappe.model.set_value(row.doctype, row.name, fieldname, value);
		});
	const amount = () => cy.window().its("cur_frm.doc.supplier_invoice_amount");
	const amount_access = () =>
		cy.window().its("cur_frm.fields_dict.supplier_invoice_amount.disp_status");
	const ticked = () => cy.window().its("cur_frm.doc.calculated_amount");
	const tick = (value) =>
		cy.window().then((win) => win.cur_frm.set_value("calculated_amount", value));
	const set_amount = (value) =>
		cy.window().then((win) => win.cur_frm.set_value("supplier_invoice_amount", value));
	const line = (index) => cy.window().its(`cur_frm.doc.items.${index}`);
	const add_line = () =>
		cy.window().then((win) => {
			win.cur_frm.fields_dict.items.grid.add_new_row();
		});
	// The grid's "Duplicate row".
	const duplicate_line = (index) =>
		cy.window().then((win) => {
			win.cur_frm.fields_dict.items.grid.grid_rows[index].insert(false, true, true);
		});
	const order_line = (purchase_order, order_row, item_code, qty) => ({
		purchase_order,
		purchase_order_item: `line-${order_row}`,
		item_code,
		qty,
		uom: "Nos",
		rate: 10,
		order_row,
	});
	// What the item dropdown of one ASN Line offers, in that line's row form.
	const dropdown_of = (index, items) => {
		const field = '.form-in-grid [data-fieldname="item_code"]';
		const open_row = (show) =>
			cy.window().then((win) => {
				win.cur_frm.fields_dict.items.grid.grid_rows[index].toggle_view(show);
			});
		open_row(true);
		// The row form focuses its first field late; typing before that lands in the order.
		cy.get('.form-in-grid input[data-fieldname="purchase_order"]').should("be.focused");
		cy.get(`${field} input`).click().type("_Test ASN");
		cy.get(`${field} .awesomplete [role="option"]`).should((options) => {
			const offered = [...options]
				.map((option) => option.innerText)
				.filter((text) => text.includes("_Test ASN Item") && !/^Filter/.test(text));
			expect(offered).to.have.length(items.length);
			items.forEach((item) => {
				expect(offered.filter((text) => text.includes(item))).to.have.length(1);
			});
		});
		// Leave no half-typed item behind: it would be validated after the row is closed.
		cy.get(`${field} input`).clear().blur();
		open_row(false);
	};

	it("fills the row when an item of a Subcontracting Order is picked", () => {
		cy.intercept("GET", "/api/method/*.get_subcontracting_order_items*", {
			message: [
				{
					subcontracting_order: "SCO-1",
					subcontracting_order_item: "line-1",
					item_code: "FG-1",
					qty: 7,
					uom: "Nos",
					order_row: 1,
				},
			],
		}).as("order_items");

		open_new_asn();
		set_line(0, "subcontracting_order", "SCO-1");
		cy.wait("@order_items");
		line(0).should((row) => expect(row.item_code || "").to.eq(""));
		set_line(0, "item_code", "FG-1");
		line(0).should("include", {
			subcontracting_order_item: "line-1",
			item_code: "FG-1",
			qty: 7,
			uom: "Nos",
			order_row: 1,
		});

		// Nothing fills the amount of a Job ASN, so the user types it.
		ticked().should("eq", 0);
		amount_access().should("eq", "Write");
		set_amount(500);
		set_line(0, "qty", 3);
		cy.window().then((win) => win.cur_frm.__invoice_amount_request);
		amount().should("eq", 500);
		tick(1);
		ticked().should("eq", 0);
		amount().should("eq", 500);
	});

	it("shows a Job ASN in the currency of the order's company before it is saved", () => {
		cy.intercept("GET", "/api/method/*.get_subcontracting_order_items*", {
			message: [
				{ subcontracting_order_item: "line-1", item_code: "FG-1", qty: 7, rate: 10 },
			],
		});
		cy.intercept("/api/method/frappe.client.get_value*", { message: { company: "USD Co" } });
		open_new_asn();
		cy.window().then((win) => {
			win.locals[":Company"]["USD Co"] = { name: "USD Co", default_currency: "USD" };
		});
		set_line(0, "subcontracting_order", "SCO-1");
		cy.window().its("cur_frm.doc.currency").should("eq", "USD");
		set_line(0, "item_code", "FG-1");
		cy.get('.grid-row[data-idx="1"] [data-fieldname="rate"]').should("contain", "$");
		// Without an order there is no currency to show.
		set_line(0, "subcontracting_order", "");
		cy.window().its("cur_frm.doc.currency").should("eq", "");
	});

	it("adds no lines for a picked order and fills the order line of each picked item", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_po_idx_order_context").then(
			(ctx) => {
				open_new_asn();
				set_line(0, "purchase_order", ctx.purchase_order);
				dropdown_of(0, ctx.item_codes);
				cy.window().its("cur_frm.doc.items.length").should("eq", 1);

				// The rows were created out of order, so Order Row has to come from idx.
				set_line(0, "item_code", ctx.item_codes[2]);
				line(0).should("include", { order_row: 3, qty: 5, rate: 500 });
				line(0).its("uom").should("not.be.empty");
				line(0).its("purchase_order_item").should("not.be.empty");
				cy.contains('.grid-row[data-idx="1"] [data-fieldname="order_row"]', "3");
			}
		);
	});

	it("takes the next order row for a repeated item and clears a row on a new order", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_po_idx_order_context").then(
			(ctx) => {
				const [first, second] = ctx.item_codes;
				// The third item has no Remaining Qty, so the server leaves it out.
				cy.intercept("GET", "/api/method/*.get_purchase_order_items*", {
					message: [
						order_line(ctx.purchase_order, 1, first, 4),
						order_line(ctx.purchase_order, 2, second, 6),
						order_line(ctx.purchase_order, 3, first, 8),
					],
				}).as("order_items");

				open_new_asn();
				set_line(0, "purchase_order", ctx.purchase_order);
				cy.wait("@order_items");
				dropdown_of(0, [first, second]);
				set_line(0, "item_code", first);
				line(0).should("include", { order_row: 1, qty: 4 });

				add_line();
				line(1).should("include", { purchase_order: ctx.purchase_order });
				set_line(1, "item_code", first);
				line(1).should("include", { order_row: 3, qty: 8 });

				add_line();
				set_line(2, "item_code", first);
				cy.contains(".modal.show", `${first} is already on line 1`);
				line(2).should("include", { item_code: "", order_row: null });
				cy.window().its("cur_dialog").should("exist");
				cy.get(".modal.show .btn-modal-close").click();

				set_line(1, "item_code", second);
				line(1).should("include", {
					purchase_order_item: "line-2",
					order_row: 2,
					qty: 6,
				});

				set_line(1, "purchase_order", "");
				line(1).should("include", {
					item_code: "",
					purchase_order_item: "",
					qty: null,
					uom: "",
					rate: null,
					order_row: null,
				});
				cy.window().its("cur_frm.doc.items.length").should("eq", 3);
			}
		);
	});

	it("keeps the read-only invoice amount in step with the lines", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_po_idx_order_context").then(
			(ctx) => {
				cy.intercept("POST", "/api/method/*.get_invoice_amount*", (req) =>
					req.continue()
				).as("invoice_amount");
				open_new_asn();
				set_line(0, "purchase_order", ctx.purchase_order);
				set_line(0, "item_code", ctx.item_codes[2]);
				amount().should("eq", 2500);
				set_line(0, "qty", 4);
				amount().should("eq", 2000);

				ticked().should("eq", 1);
				amount_access().should("eq", "Read");

				// A reopened draft holds an amount this form did not fill.
				set_amount(1234);
				set_line(0, "qty", 3);
				amount().should("eq", 1500);

				tick(0);
				amount_access().should("eq", "Write");
				set_amount(1499.5);
				set_line(0, "qty", 2);
				amount().should("eq", 1499.5);

				// A typed amount and the rates take the currency of the order picked.
				cy.intercept("/api/method/frappe.client.get_value*", {
					message: { currency: "USD" },
				});
				set_line(0, "purchase_order", "");
				set_line(0, "purchase_order", ctx.purchase_order);
				cy.window().its("cur_frm.doc.currency").should("eq", "USD");
				set_line(0, "item_code", ctx.item_codes[2]);
				line(0).should("include", { qty: 5 });
				cy.get('.grid-row[data-idx="1"] [data-fieldname="rate"]').should("contain", "$");
				amount().should("eq", 1499.5);
				set_line(0, "qty", 2);
				tick(1);
				amount().should("eq", 1000);
				amount_access().should("eq", "Read");

				cy.window().then((win) => {
					win.cur_frm.fields_dict.items.grid.delete_all_rows();
				});
				cy.window().its("cur_dialog").should("exist");
				cy.get(".modal.show .btn-modal-primary, .modal.show .btn-primary").click();
				amount().should("eq", 0);
			}
		);
	});

	it("lets the user enter the invoice amount of lines without a rate", () => {
		cy.intercept("GET", "/api/method/*.get_purchase_order_items*", {
			message: [{ ...order_line("PO-1", 1, "FG-1", 10), rate: 0 }],
		});
		// The server may still total such an order, from a flat freight charge for one.
		cy.intercept("POST", "/api/method/*.get_invoice_amount*", { message: { amount: 50 } });
		open_new_asn();
		set_line(0, "purchase_order", "PO-1");
		amount_access().should("not.eq", "Write");
		set_line(0, "item_code", "FG-1");
		amount_access().should("eq", "Write");
		cy.window().then((win) => win.cur_frm.__invoice_amount_request);
		cy.window().should((win) => {
			expect(win.cur_frm.doc.supplier_invoice_amount || 0).to.eq(0);
		});
		set_amount(25);
		set_line(0, "qty", 4);
		cy.window().then((win) => win.cur_frm.__invoice_amount_request);
		amount().should("eq", 25);

		// Picking a line with a rate ticks the box again.
		cy.intercept("GET", "/api/method/*.get_purchase_order_items*", {
			message: [order_line("PO-2", 1, "FG-1", 10)],
		});
		set_line(0, "purchase_order", "PO-2");
		set_line(0, "item_code", "FG-1");
		ticked().should("eq", 1);
		amount().should("eq", 50);

		// A box the user unticked stays unticked.
		tick(0);
		set_amount(33);
		cy.intercept("GET", "/api/method/*.get_subcontracting_order_items*", { message: [] });
		set_line(0, "subcontracting_order", "SCO-1");
		set_line(0, "purchase_order", "PO-2");
		set_line(0, "item_code", "FG-1");
		line(0).should("include", { qty: 10 });
		ticked().should("eq", 0);
		amount().should("eq", 33);

		// Also after they tick and untick a box the form itself had unticked.
		tick(1);
		amount().should("eq", 50);
		set_line(0, "subcontracting_order", "SCO-1");
		ticked().should("eq", 0);
		set_line(0, "purchase_order", "PO-2");
		tick(1);
		tick(0);
		set_amount(44);
		set_line(0, "item_code", "FG-1");
		line(0).should("include", { qty: 10 });
		ticked().should("eq", 0);
		amount().should("eq", 44);
	});

	it("clears the invoice amount when it cannot be calculated", () => {
		cy.intercept("GET", "/api/method/*.get_purchase_order_items*", {
			message: [order_line("PO-1", 1, "FG-1", 10)],
		});
		cy.intercept("POST", "/api/method/*.get_invoice_amount*", {
			message: { amount: 100, currency: "USD" },
		});
		open_new_asn();
		set_line(0, "purchase_order", "PO-1");
		set_line(0, "item_code", "FG-1");
		amount().should("eq", 100);
		cy.get('.grid-row[data-idx="1"] [data-fieldname="rate"]').should("contain", "$");

		cy.intercept("POST", "/api/method/*.get_invoice_amount*", {
			statusCode: 500,
			body: {},
		});
		set_line(0, "qty", 4);
		cy.contains(".modal.show", "Could not calculate the Supplier Invoice Amount");
		amount().should("eq", 0);
	});

	it("saves the calculated amount and drops it for a Subcontracting Order", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_asn_supplier_change_context").then(
			({ asn_name }) => {
				cy.visit(route(`asn/${asn_name}`));
				cy.window().its("cur_frm.doc.name", { timeout: 20000 }).should("eq", asn_name);
				ticked().should("eq", 1);
				// The server calculates it on save, whatever the form holds.
				set_amount(1);
				cy.window().then((win) => win.cur_frm.save());
				cy.window().should((win) => expect(win.cur_frm.is_dirty()).to.not.be.ok);
				amount().should("be.gt", 1);

				set_line(0, "subcontracting_order", "SCO-1");
				ticked().should("eq", 0);
				amount().should("eq", 0);
				amount_access().should("eq", "Write");
			}
		);
	});

	it("keeps a typed amount after a reload and asks before submitting it", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_asn_supplier_change_context").then(
			({ asn_name, other_asn_name }) => {
				const open_asn = () => {
					cy.visit(route(`asn/${asn_name}`));
					cy.window().its("cur_frm.doc.name", { timeout: 20000 }).should("eq", asn_name);
				};
				// Bootstrap ignores a click on a dialog that is still fading in.
				const answer = (question, button) => {
					cy.window().should((win) => {
						expect(win.cur_dialog?.display).to.eq(true);
						expect(win.cur_dialog.$body.text()).to.contain(question);
					});
					cy.contains(".modal.show", question).find(button).click();
				};
				const submit = () => {
					cy.window().then((win) => {
						win.cur_frm.savesubmit();
					});
					answer("Permanently Submit", ".btn-modal-primary");
				};
				const calculates = (response) =>
					cy.intercept("POST", "/api/method/*.get_invoice_amount*", response);
				const mismatch = "does not match the calculated amount";

				open_asn();
				// The calculated amount is submitted without a question.
				cy.window().then((win) => win.cur_frm.script_manager.trigger("before_submit"));

				tick(0);
				set_amount(33);
				set_line(0, "rate", 0);
				// Without a rate the amount can only be typed: no question either.
				cy.window().then((win) => win.cur_frm.script_manager.trigger("before_submit"));
				cy.window().then((win) => win.cur_frm.save());
				cy.window().should((win) => expect(win.cur_frm.is_dirty()).to.not.be.ok);

				open_asn();
				line(0).should("include", { rate: 0 });
				set_line(0, "rate", 5);
				set_line(0, "qty", 1);
				ticked().should("eq", 0);
				amount().should("eq", 33);
				cy.window().then((win) => win.cur_frm.save());
				cy.window().should((win) => expect(win.cur_frm.is_dirty()).to.not.be.ok);

				// The same amount as the calculated one needs no question.
				calculates({ message: { amount: 33.001 } });
				cy.window().then((win) => win.cur_frm.script_manager.trigger("before_submit"));

				calculates({ message: { amount: 5 } });
				submit();
				cy.contains(".modal.show", mismatch)
					.should("contain", "33.00")
					.and("contain", "5.00");
				answer(mismatch, ".btn-modal-secondary");
				cy.get(".modal.show").should("not.exist");
				cy.window().its("frappe.validated").should("eq", false);
				cy.window().its("cur_frm.doc.docstatus").should("eq", 0);

				// Opening another draft before the comparison is done submits neither.
				cy.intercept(
					"POST",
					"/api/method/frappe.desk.form.save.savedocs*",
					cy.spy().as("saved")
				);
				calculates({ delay: 3000, body: { message: { amount: 33 } } }).as("calculation");
				submit();
				cy.window().then((win) => {
					win.frappe.set_route("Form", "ASN", other_asn_name);
				});
				cy.window().its("cur_frm.doc.name").should("eq", other_asn_name);
				cy.wait("@calculation");
				cy.window().its("frappe.validated").should("eq", false);
				cy.get("@saved").should("not.have.been.called");
				open_asn();

				// Not being able to compare does not block the submit.
				calculates({ statusCode: 500, body: { exc_type: "QueryTimeoutError" } });
				submit();
				answer("could not be compared", ".btn-modal-primary");
				cy.window().its("cur_frm.doc.docstatus", { timeout: 20000 }).should("eq", 1);
				amount().should("eq", 33);
			}
		);
	});

	it("splits the order line of an item tracked by batch", () => {
		cy.intercept("GET", "/api/method/*.get_purchase_order_items*", {
			message: [{ ...order_line("PO-1", 1, "FG-1", 10), has_batch_no: true }],
		});

		open_new_asn();
		set_line(0, "purchase_order", "PO-1");
		set_line(0, "item_code", "FG-1");
		set_line(0, "batch_no", "LOT-A");
		set_line(0, "qty", 4);

		duplicate_line(0);
		line(1).should("include", { purchase_order_item: "line-1", qty: 6, batch_no: "" });
	});

	it("gives a duplicated row its own order line", () => {
		cy.intercept("GET", "/api/method/*.get_purchase_order_items*", {
			message: [order_line("PO-1", 1, "FG-1", 4), order_line("PO-1", 2, "FG-1", 8)],
		});

		open_new_asn();
		set_line(0, "purchase_order", "PO-1");
		set_line(0, "item_code", "FG-1");
		line(0).should("include", { purchase_order_item: "line-1" });

		duplicate_line(0);
		line(1).should("include", { purchase_order_item: "line-2", order_row: 2, qty: 8 });

		duplicate_line(1);
		cy.contains(".modal.show", "FG-1 is already on line 1");
		line(2).should("include", {
			purchase_order: "PO-1",
			purchase_order_item: "",
			item_code: "",
		});
	});

	it("shows the order of the line above in the row editor that Add Row opens", () => {
		cy.intercept("GET", "/api/method/*_order_items*", { message: [] });

		open_new_asn();
		set_line(0, "purchase_order", "PO-1");
		// v16's sticky header covers the button wherever Cypress scrolls it.
		cy.get('[data-fieldname="items"] .grid-add-row').click({ force: true });
		cy.get('.form-in-grid input[data-fieldname="purchase_order"]').should(
			"have.value",
			"PO-1"
		);
	});

	it("keeps only the order set last on a row", () => {
		cy.intercept("GET", "/api/method/*_order_items*", { message: [] });

		open_new_asn();
		set_line(0, "purchase_order", "PO-1");
		add_line();
		line(1).should("include", { purchase_order: "PO-1" });
		set_line(1, "subcontracting_order", "SCO-1");
		line(1).should("include", { purchase_order: "", subcontracting_order: "SCO-1" });
		set_line(1, "purchase_order", "PO-1");
		line(1).should("include", { purchase_order: "PO-1", subcontracting_order: "" });
	});

	it("clears the item when the order lines fail to load, so it can be picked again", () => {
		const url = "/api/method/*.get_purchase_order_items*";
		const order = "PO-<b>1</b>";
		cy.intercept("GET", url, { message: [order_line(order, 1, "FG-1", 4)] });
		// Slow enough for the pick to be waiting on this load when it fails.
		cy.intercept({ method: "GET", url, times: 1 }, { statusCode: 500, delay: 1000, body: {} });

		open_new_asn();
		// set_line on the order would wait for the load to end; the pick has to start before that.
		cy.window().then((win) => {
			const row = win.cur_frm.doc.items[0];
			win.frappe.model.set_value(row.doctype, row.name, "purchase_order", order);
		});
		set_line(0, "item_code", "FG-1");
		cy.contains(".modal.show", `Could not load the lines of ${order}`);
		line(0).should("include", { item_code: "" });

		set_line(0, "item_code", "FG-1");
		line(0).should("include", { purchase_order_item: "line-1", qty: 4 });
	});

	it("shows a blank Order Row for a row saved without one", () => {
		open_new_asn();
		cy.window().then((win) => {
			win.cur_frm.doc.items[0].order_row = 0;
			win.cur_frm.refresh_field("items");
		});
		cy.get('.grid-row[data-idx="1"] [data-fieldname="order_row"] .static-area')
			.invoke("text")
			.invoke("trim")
			.should("eq", "");
		cy.window().then((win) => {
			win.cur_frm.fields_dict.items.grid.grid_rows[0].toggle_view(true);
		});
		cy.get('.form-in-grid [data-fieldname="order_row"] .control-value')
			.invoke("text")
			.invoke("trim")
			.should("eq", "");
	});

	it("shows the real status in the list and on the form badge", () => {
		cy.seed_context("asn_module.utils.cypress_helpers.seed_asn_status_context").then(
			(names) => {
				cy.visit(route("asn"));
				["Received", "Closed"].forEach((status) => {
					cy.contains(".list-row", names[status], { timeout: 20000 })
						.find(".indicator-pill, .es-badge")
						.should("contain", status);
				});
				cy.visit(route(`asn/${names.Received}`));
				cy.get(".page-head .indicator-pill, .page-head .es-badge", {
					timeout: 20000,
				}).should("contain", "Received");
				cy.visit(route(`asn/${names.Closed}`));
				cy.get(".page-head .indicator-pill, .page-head .es-badge", {
					timeout: 20000,
				}).should("contain", "Closed");
			}
		);
	});

	it("cancelling a Job ASN deletes its draft Subcontracting Receipt without an error", () => {
		cy.seed_context(
			"asn_module.utils.cypress_helpers.seed_job_asn_draft_receipt_context"
		).then((ctx) => {
			expect(ctx.receipt_doctype).to.eq("Subcontracting Receipt");
			cy.call("frappe.client.get_count", {
				doctype: "Subcontracting Receipt",
				filters: { name: ctx.receipt },
			})
				.its("message")
				.should("eq", 1);

			cy.visit(route(`asn/${ctx.asn_name}`));
			cy.window().its("cur_frm.doc.name", { timeout: 20000 }).should("eq", ctx.asn_name);
			cy.get(".page-actions")
				.contains(/^\s*Cancel\s*$/)
				.click({ force: true });
			cy.contains(".modal.show", "Cancel", { timeout: 10000 });
			cy.window().its("cur_dialog").should("exist");
			cy.get(".modal.show .btn-modal-primary, .modal.show .btn-primary").click();

			cy.get(".page-head .indicator-pill, .page-head .es-badge", { timeout: 20000 }).should(
				"contain",
				"Cancelled"
			);
			cy.get(".msgprint-dialog, .modal.show").should("not.exist");
			cy.call("frappe.client.get_count", {
				doctype: "Subcontracting Receipt",
				filters: { name: ctx.receipt },
			})
				.its("message")
				.should("eq", 0);
		});
	});

	context("changing the supplier", () => {
		let ctx;
		const open_asn = (name, supplier) => {
			cy.visit(route(`asn/${name}`));
			cy.window().its("cur_frm.doc.name", { timeout: 20000 }).should("eq", name);
			wait_for_refresh(supplier);
		};
		// The remembered supplier is set in refresh, which runs after cur_frm.doc is loaded.
		const wait_for_refresh = (supplier) =>
			cy.window().its("cur_frm.__last_supplier").should("eq", supplier);
		const change_supplier = (supplier) =>
			cy.window().then((win) => win.cur_frm.set_value("supplier", supplier));
		const prompt_is_open = () => {
			cy.contains(".modal.show", "Changing supplier will clear all items", {
				timeout: 10000,
			});
			// Bootstrap ignores hide() while the modal is still fading in; cur_dialog is set once shown.
			cy.window().its("cur_dialog").should("exist");
		};

		beforeEach(() => {
			cy.seed_context(
				"asn_module.utils.cypress_helpers.seed_asn_supplier_change_context"
			).then((names) => {
				ctx = names;
			});
		});

		it("asks once and restores the old supplier on No", () => {
			open_asn(ctx.asn_name, ctx.supplier);
			change_supplier(ctx.other_supplier);
			prompt_is_open();
			cy.get(".modal.show").should("have.length", 1);
			cy.get(".modal.show .btn-modal-secondary").click();
			cy.window().its("cur_frm.doc.supplier").should("eq", ctx.supplier);
			cy.get(".modal.show").should("not.exist");
			cy.window().its("cur_frm.doc.items.length").should("be.gt", 0);
		});

		it("restores the opened ASN's own supplier after navigating between ASNs", () => {
			open_asn(ctx.asn_name, ctx.supplier);
			cy.window().then((win) => win.frappe.set_route("Form", "ASN", ctx.other_asn_name));
			cy.window().its("cur_frm.doc.name").should("eq", ctx.other_asn_name);
			wait_for_refresh(ctx.other_supplier);
			change_supplier(ctx.supplier);
			prompt_is_open();
			cy.get(".modal.show .btn-modal-secondary").click();
			cy.window().its("cur_frm.doc.supplier").should("eq", ctx.other_supplier);
			cy.get(".modal.show").should("not.exist");
		});

		it("clears the items and keeps the new supplier on Yes", () => {
			open_asn(ctx.asn_name, ctx.supplier);
			change_supplier(ctx.other_supplier);
			prompt_is_open();
			cy.get(".modal.show .btn-modal-primary, .modal.show .btn-primary").click();
			cy.window().its("cur_frm.doc.items.length").should("eq", 0);
			cy.window().its("cur_frm.doc.supplier").should("eq", ctx.other_supplier);
		});

		it("does not ask on a new ASN with only the blank row", () => {
			cy.visit(route("asn/new"));
			cy.window().its("cur_frm.doctype", { timeout: 20000 }).should("eq", "ASN");
			change_supplier(ctx.other_supplier);
			cy.window().its("cur_frm.doc.supplier").should("eq", ctx.other_supplier);
			cy.get(".modal.show").should("not.exist");
		});
	});
});
