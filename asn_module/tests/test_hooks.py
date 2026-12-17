from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import asn_module.custom_fields.gate_pass as gate_pass_fields
import asn_module.custom_fields.purchase_invoice as purchase_invoice_fields
import asn_module.custom_fields.purchase_receipt as purchase_receipt_fields
import asn_module.custom_fields.subcontracting_receipt as subcontracting_receipt_fields
import asn_module.hooks as hooks
import asn_module.setup as setup_module
from asn_module.tests.compat import IntegrationTestCase

APP_DIR = Path(__file__).resolve().parents[1]


class TestHooks(IntegrationTestCase):
	def test_app_include_js_registers_hashed_desk_bundle(self):
		# A bare *.bundle.js name makes bundled_asset() emit a content-hashed URL per build.
		self.assertEqual(hooks.app_include_js, "asn_module.bundle.js")

	def test_bundle_entry_points_import_their_sources_in_load_order(self):
		public_js_dir = APP_DIR / "public" / "js"

		desk = (public_js_dir / "asn_module.bundle.js").read_text()
		order = [desk.index(f'"./{name}"') for name in ("scan_utils.js", "scan_dialog.js", "asn_module.js")]
		self.assertEqual(order, sorted(order))
		self.assertIn('"./asn_portal.js"', (public_js_dir / "asn_portal.bundle.js").read_text())

	def test_portal_templates_load_hashed_portal_bundle(self):
		for template in (
			APP_DIR / "templates" / "pages" / "asn.html",
			APP_DIR / "asn_module" / "doctype" / "asn" / "templates" / "asn.html",
		):
			html = template.read_text()
			self.assertIn('include_script("asn_portal.bundle.js")', html, template)
			self.assertNotIn("/assets/asn_module/js/", html, template)

	@patch("asn_module.setup.setup_pi_fields")
	@patch("asn_module.setup.setup_scr_fields")
	@patch("asn_module.setup.setup_pr_fields")
	@patch("asn_module.setup.create_notifications")
	def test_after_install_sets_up_fields_and_notifications(
		self,
		create_notifications,
		setup_pr_fields,
		setup_scr_fields,
		setup_pi_fields,
	):
		call_order = []
		setup_pr_fields.side_effect = lambda: call_order.append("pr")
		setup_scr_fields.side_effect = lambda: call_order.append("scr")
		setup_pi_fields.side_effect = lambda: call_order.append("pi")
		create_notifications.side_effect = lambda: call_order.append("notif")

		setup_module.after_install()

		setup_pr_fields.assert_called_once_with()
		setup_scr_fields.assert_called_once_with()
		setup_pi_fields.assert_called_once_with()
		create_notifications.assert_called_once_with()
		self.assertEqual(call_order, ["pr", "scr", "pi", "notif"])

	@patch("asn_module.setup.setup_pi_fields")
	@patch("asn_module.setup.setup_scr_fields")
	@patch("asn_module.setup.setup_pr_fields")
	@patch("asn_module.setup.create_notifications")
	def test_after_migrate_sets_up_fields_and_notifications(
		self,
		create_notifications,
		setup_pr_fields,
		setup_scr_fields,
		setup_pi_fields,
	):
		setup_module.after_migrate()

		setup_pr_fields.assert_called_once_with()
		setup_scr_fields.assert_called_once_with()
		setup_pi_fields.assert_called_once_with()
		create_notifications.assert_called_once_with()

	def test_after_migrate_hook_is_registered(self):
		# Creation is idempotent by name, so migrate repairs sites that predate the templates.
		self.assertEqual(hooks.after_migrate, "asn_module.setup.after_migrate")

	def test_purchase_receipt_custom_fields_define_asn_link_and_item_mapping(self):
		with patch("asn_module.custom_fields.purchase_receipt.create_custom_fields") as create_custom_fields:
			purchase_receipt_fields.setup()

		fields = create_custom_fields.call_args.args[0]["Purchase Receipt"]
		self.assertEqual(fields[0]["fieldname"], "asn")
		self.assertEqual(fields[0]["options"], "ASN")
		self.assertEqual(fields[1]["fieldname"], "asn_items")
		self.assertEqual(fields[1]["fieldtype"], "JSON")
		# A duplicate carries new row names; the old map must not follow it.
		self.assertEqual(fields[1]["no_copy"], 1)

	def test_item_max_stock_removal_patch_is_registered_for_post_model_sync(self):
		patches = (Path(__file__).resolve().parents[1] / "patches.txt").read_text()
		post_sync = patches.split("[post_model_sync]", 1)[1]

		self.assertIn("asn_module.patches.remove_item_max_stock_field", post_sync)
		self.assertNotIn("asn_module.patches.create_item_max_stock_field", post_sync)

	def test_subcontracting_receipt_custom_fields_define_asn_link(self):
		with patch(
			"asn_module.custom_fields.subcontracting_receipt.create_custom_fields"
		) as create_custom_fields:
			subcontracting_receipt_fields.setup()

		fields = create_custom_fields.call_args.args[0]["Subcontracting Receipt"]
		self.assertEqual(fields[0]["fieldname"], "asn")
		self.assertEqual(fields[0]["options"], "ASN")

	def test_purchase_invoice_custom_fields_define_asn_link(self):
		with patch("asn_module.custom_fields.purchase_invoice.create_custom_fields") as create_custom_fields:
			purchase_invoice_fields.setup()

		fields = create_custom_fields.call_args.args[0]["Purchase Invoice"]
		self.assertEqual(fields[0]["fieldname"], "asn")
		self.assertEqual(fields[0]["options"], "ASN")

	def test_every_custom_field_carries_the_module_so_an_uninstall_removes_it(self):
		meta = SimpleNamespace(get_field=lambda _name: None)
		untagged, seen = [], 0
		for source in (
			gate_pass_fields,
			purchase_invoice_fields,
			purchase_receipt_fields,
			subcontracting_receipt_fields,
		):
			with (
				patch("frappe.db.exists", return_value=True),
				patch("frappe.get_meta", return_value=meta),
				patch.object(source, "create_custom_fields") as create_custom_fields,
			):
				source.setup()
			for doctype, fields in create_custom_fields.call_args.args[0].items():
				seen += len(fields)
				untagged += [(doctype, f["fieldname"]) for f in fields if f.get("module") != "ASN Module"]

		self.assertEqual(untagged, [])
		self.assertEqual(seen, 10)

	def test_global_on_trash_purges_scan_registry_for_draft_and_cancelled_documents(self):
		wildcard = hooks.doc_events.get("*")
		self.assertIsNotNone(wildcard)
		self.assertEqual(
			wildcard["on_trash"],
			"asn_module.qr_engine.scan_codes.purge_scan_registry_on_trash",
		)

	def test_subcontracting_receipt_before_submit_runs_the_stock_cap(self):
		self.assertEqual(
			hooks.doc_events["Subcontracting Receipt"]["before_submit"],
			"asn_module.handlers.subcontracting.on_subcontracting_receipt_before_submit",
		)

	def test_purchase_receipt_doc_events_registers_all_handlers(self):
		pr_events = hooks.doc_events.get("Purchase Receipt")
		self.assertIsNotNone(pr_events, "Purchase Receipt entry missing from doc_events")

		self.assertIn("before_submit", pr_events)
		self.assertEqual(
			pr_events["before_submit"],
			"asn_module.handlers.purchase_receipt.on_purchase_receipt_before_submit",
		)

		self.assertIn("on_submit", pr_events)
		self.assertEqual(
			pr_events["on_submit"],
			"asn_module.handlers.purchase_receipt.on_purchase_receipt_submit",
		)

		self.assertIn("on_cancel", pr_events)
		self.assertEqual(
			pr_events["on_cancel"],
			"asn_module.handlers.purchase_receipt.on_purchase_receipt_cancel",
		)
