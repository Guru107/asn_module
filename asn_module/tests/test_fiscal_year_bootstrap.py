from datetime import date
from unittest import TestCase

from asn_module.utils.test_setup import _fiscal_year_bounds


class TestFiscalYearBootstrap(TestCase):
	def test_the_fiscal_year_contains_the_date_it_is_built_for(self):
		for on, expected in (
			(date(2026, 12, 31), ("2026-04-01", "2027-03-31")),
			(date(2027, 1, 1), ("2026-04-01", "2027-03-31")),
			(date(2027, 3, 31), ("2026-04-01", "2027-03-31")),
			(date(2027, 4, 1), ("2027-04-01", "2028-03-31")),
		):
			with self.subTest(on=on):
				self.assertEqual(_fiscal_year_bounds(on), expected)
