from unittest.mock import patch

import frappe

from asn_module.notifications import setup as notifications_setup
from asn_module.patches.set_module_on_notifications import execute as set_module_on_notifications
from asn_module.tests.compat import IntegrationTestCase


class _FakeNotificationDoc:
	def __init__(self):
		self.values = {}
		self.recipients = []
		self.inserted = False
		self.saved = False

	def set(self, key, value):
		if key == "recipients":
			self.recipients = list(value)
			return
		self.values[key] = value

	def append(self, fieldname, row):
		if fieldname == "recipients":
			self.recipients.append(dict(row))

	def insert(self, ignore_permissions=False):
		self.inserted = True
		return self

	def save(self, ignore_permissions=False):
		self.saved = True
		return self


class TestNotificationSetup(IntegrationTestCase):
	def setUp(self):
		# `exists` is mocked truthy in several tests; never delete real Notifications.
		self.delete_doc = patch("asn_module.notifications.setup.frappe.delete_doc").start()
		self.addCleanup(patch.stopall)

	def test_create_notifications_called_twice_does_not_recreate(self):
		# First run creates every template; a second run (install then migrate) creates none.
		new_doc = _FakeNotificationDoc()
		with patch("asn_module.notifications.setup.frappe.db.exists", return_value=False):
			with patch("asn_module.notifications.setup.frappe.get_doc", return_value=new_doc) as get_doc:
				notifications_setup.create_notifications()
		self.assertEqual(get_doc.call_count, len(notifications_setup.NOTIFICATION_TEMPLATES))

		with patch("asn_module.notifications.setup.frappe.db.exists", return_value="ASN Submitted"):
			with patch("asn_module.notifications.setup.frappe.get_doc", return_value=new_doc) as get_doc:
				notifications_setup.create_notifications()
		get_doc.assert_not_called()

	def test_create_notifications_is_idempotent_by_default(self):
		with patch("asn_module.notifications.setup.frappe.db.exists", return_value="ASN Submitted"):
			with patch("asn_module.notifications.setup.frappe.get_doc") as get_doc:
				notifications_setup.create_notifications()
				get_doc.assert_not_called()

	def test_create_notifications_reconciles_existing_when_enabled(self):
		existing = _FakeNotificationDoc()
		with patch("asn_module.notifications.setup.frappe.db.exists", return_value="ASN Submitted"):
			with patch("asn_module.notifications.setup.frappe.get_doc", return_value=existing):
				notifications_setup.create_notifications(update_existing=True)

		self.assertTrue(existing.saved)
		self.assertFalse(existing.inserted)
		self.assertGreater(len(existing.recipients), 0)

	def test_create_notifications_inserts_new_docs_with_recipients(self):
		new_doc = _FakeNotificationDoc()
		with patch("asn_module.notifications.setup.frappe.db.exists", return_value=False):
			with patch("asn_module.notifications.setup.frappe.get_doc", return_value=new_doc):
				notifications_setup.create_notifications()

		self.assertTrue(new_doc.inserted)
		self.assertFalse(new_doc.saved)
		self.assertGreater(len(new_doc.recipients), 0)

	def test_missing_recipient_configuration_throws_validation_error(self):
		template = {
			"name": "Template Missing Recipients",
			"document_type": "ASN",
			"event": "Submit",
			"channel": "Email",
		}
		with patch.object(
			notifications_setup,
			"NOTIFICATION_TEMPLATES",
			[*notifications_setup.NOTIFICATION_TEMPLATES, template],
		):
			with patch("asn_module.notifications.setup.frappe.db.exists", return_value=False):
				with patch(
					"asn_module.notifications.setup.frappe.get_doc", return_value=_FakeNotificationDoc()
				):
					with self.assertRaises(Exception):
						notifications_setup.create_notifications()

	def test_retired_notifications_are_deleted_and_not_recreated(self):
		names = [t["name"] for t in notifications_setup.NOTIFICATION_TEMPLATES]
		for retired in notifications_setup.RETIRED_NOTIFICATIONS:
			self.assertNotIn(retired, names)

		with patch("asn_module.notifications.setup.frappe.db.exists", return_value=True):
			with patch("asn_module.notifications.setup.frappe.get_doc"):
				notifications_setup.create_notifications()
		deleted = [c.args[1] for c in self.delete_doc.call_args_list]
		self.assertEqual(deleted, list(notifications_setup.RETIRED_NOTIFICATIONS))

	def test_new_notifications_carry_the_module_so_an_uninstall_removes_them(self):
		for template in notifications_setup.NOTIFICATION_TEMPLATES:
			self.assertEqual(template["module"], "ASN Module", template["name"])

	def test_patch_tags_existing_notifications_and_keeps_site_edits(self):
		notifications_setup.create_notifications()
		names = [t["name"] for t in notifications_setup.NOTIFICATION_TEMPLATES]
		for name in names:
			frappe.db.set_value("Notification", name, {"module": None, "subject": "Edited", "enabled": 0})

		set_module_on_notifications()
		set_module_on_notifications()

		for name in names:
			self.assertEqual(
				frappe.db.get_value("Notification", name, ["module", "subject", "enabled"]),
				("ASN Module", "Edited", 0),
			)
