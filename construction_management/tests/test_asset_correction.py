# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.api import asset_correction
from construction_management.scripts import correct_asset_stock_flags as correction

ROW = {"item": "X", "qty": 0, "open_orders": [], "unbilled": [], "drafts": [], "result": "Stock item, type Stockable"}


class TestAssetCorrectionAPI(UnitTestCase):
	def setUp(self):
		self.enterContext(patch.object(correction, "_affected", return_value=["X"]))
		self.correct = self.enterContext(patch.object(correction, "_correct", return_value=dict(ROW)))
		self.totals = self.enterContext(patch.object(correction, "_totals", return_value={"GL": 1}))
		self.commit = self.enterContext(patch.object(frappe.db, "commit"))
		self.rollback = self.enterContext(patch.object(frappe.db, "rollback"))

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_check_saves_nothing(self):
		out = asset_correction.check()
		self.assertTrue(out["can_apply"])
		self.assertFalse(out["applied"])
		self.commit.assert_not_called()
		self.rollback.assert_called()

	def test_apply_needs_the_checked_list(self):
		check_id = asset_correction.check()["check_id"]
		self.assertRaises(frappe.ValidationError, asset_correction.apply, "")
		self.assertFalse(asset_correction.apply("something-else")["applied"])
		self.correct.return_value = {**ROW, "qty": 5}
		self.assertFalse(asset_correction.apply(check_id)["applied"])
		self.commit.assert_not_called()
		self.correct.return_value = dict(ROW)
		self.assertTrue(asset_correction.apply(check_id)["applied"])
		self.commit.assert_called_once()

	def test_error_or_moved_totals_are_not_applied(self):
		self.correct.return_value = {**ROW, "result": "ERROR: no"}
		out = asset_correction.check()
		self.assertFalse(out["can_apply"])
		self.assertFalse(asset_correction.apply(out["check_id"])["applied"])
		self.correct.return_value = dict(ROW)
		check_id = asset_correction.check()["check_id"]
		self.totals.side_effect = [{"GL": 1}, {"GL": 2}]
		self.assertFalse(asset_correction.apply(check_id)["applied"])
		self.commit.assert_not_called()

	def test_only_system_manager(self):
		frappe.set_user("Guest")
		self.assertRaises(frappe.PermissionError, asset_correction.check)
		self.assertRaises(frappe.PermissionError, asset_correction.apply, "x")
		self.correct.assert_not_called()
