# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.dpr_bot import api


class TestSiteReportWarehouse(UnitTestCase):
	@patch("construction_management.dpr_bot.api.frappe.db.sql")
	@patch("construction_management.dpr_bot.api.frappe.db.get_value", return_value="1133-SOBHA MAL")
	def test_lists_positive_bin_qty_for_the_project_warehouse(self, get_value, sql):
		sql.return_value = [
			frappe._dict(item_code="CEMENT", item_name="Cement", stock_uom="BAGS", actual_qty=4),
			frappe._dict(item_code="PIPE", item_name="Pipe", stock_uom="Nos", actual_qty=2.5),
		]

		result = api.warehouse_materials("1133", "2026-07-03")

		get_value.assert_called_once_with("Project", "1133", "site_location")
		self.assertEqual(sql.call_args.args[1], "1133-SOBHA MAL")
		self.assertIn("b.actual_qty > 0", sql.call_args.args[0])
		self.assertEqual(result["warehouse"], "1133-SOBHA MAL")
		self.assertEqual([row["item_code"] for row in result["warehouse_items"]], ["CEMENT", "PIPE"])
		self.assertEqual(result["warehouse_items"][0]["available_qty"], 4)
		self.assertEqual(result["warehouse_items"][1]["uom"], "Nos")

	@patch("construction_management.dpr_bot.api.frappe.db.sql")
	@patch("construction_management.dpr_bot.api.frappe.db.get_value", return_value=None)
	def test_project_without_a_warehouse_has_no_stock_list(self, _get_value, sql):
		result = api.warehouse_materials("1133", "2026-07-03")

		sql.assert_not_called()
		self.assertEqual(result, {"warehouse": "", "warehouse_items": []})
