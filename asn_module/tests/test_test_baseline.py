from unittest.mock import patch

import frappe

from asn_module.tests.compat import IntegrationTestCase
from asn_module.utils.test_setup import before_tests


class TestTestBaseline(IntegrationTestCase):
	def test_before_tests_does_not_commit_when_the_baseline_exists(self):
		before_tests()  # a fresh site builds its baseline here, and that commit is intended

		with patch.object(frappe.db, "commit") as commit:
			before_tests()

		commit.assert_not_called()
