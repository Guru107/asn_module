import subprocess
import sys

from asn_module.tests.compat import IntegrationTestCase


class TestDispatchImport(IntegrationTestCase):
	def test_dispatch_imports_in_a_fresh_interpreter(self):
		# A background worker imports dispatch before anything has loaded frappe.model; in the
		# test process it is always loaded already, so only a new interpreter shows the failure.
		result = subprocess.run(
			[sys.executable, "-c", "import frappe, asn_module.qr_engine.dispatch"],
			capture_output=True,
			text=True,
			timeout=120,
		)
		self.assertEqual(result.returncode, 0, result.stderr[-2000:])
