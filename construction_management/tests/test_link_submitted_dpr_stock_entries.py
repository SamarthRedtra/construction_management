# Copyright (c) 2026, Construction Management
# License: MIT

from frappe.tests import UnitTestCase

from construction_management.patches.link_submitted_dpr_stock_entries import choose_stock_entry


class TestLinkSubmittedDprStockEntries(UnitTestCase):
	def test_one_unused_candidate_is_chosen(self):
		self.assertEqual(choose_stock_entry(["MAT-STE-1", "MAT-STE-1"], set()), "MAT-STE-1")

	def test_already_linked_and_ambiguous_candidates_are_left_alone(self):
		self.assertIsNone(choose_stock_entry(["MAT-STE-1"], {"MAT-STE-1"}))
		self.assertIsNone(choose_stock_entry(["MAT-STE-1", "MAT-STE-2"], set()))
