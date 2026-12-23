# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.dpr_bot import api


class TestSiteReportBoqWork(UnitTestCase):
	@patch("construction_management.dpr_bot.api.frappe.get_all")
	def test_lists_project_boq_items_with_saved_qty(self, get_all):
		get_all.return_value = [
			frappe._dict(
				name="BOQI-1",
				label="Roof Combo Waterproofing System 120-125 mm",
				description="",
				unit="M2",
				balance_qty=4841.274,
			)
		]
		report = frappe._dict(project="1001", work_items=[frappe._dict(boq_item="BOQI-1", label="Roof", qty=12, unit="M2")])

		result = api.project_boq_work(report)

		get_all.assert_called_once()
		self.assertEqual(get_all.call_args.kwargs["filters"], {"project": "1001"})
		self.assertEqual(result["boq_items"][0]["label"], "Roof Combo Waterproofing System 120-125 mm")
		self.assertEqual(result["boq_items"][0]["qty"], 12)
		self.assertEqual(result["boq_items"][0]["balance_qty"], 4841.274)

	@patch("construction_management.dpr_bot.api.frappe.get_all")
	def test_saved_work_writes_the_boq_quantity_into_work_done(self, get_all):
		get_all.return_value = [
			frappe._dict(name="BOQI-1", label="Roof Combo 120-125 mm", description="", unit="M2"),
			frappe._dict(name="BOQI-2", label="Roof Combo 72-75 mm", description="", unit="M2"),
		]
		report = frappe._dict(project="1001", work_done="", work_items=[])
		report.set = lambda field, rows: setattr(report, field, [frappe._dict(row) for row in rows])
		report.get = lambda field: getattr(report, field, None)

		api._apply_work_items(
			report,
			[{"boq_item": "BOQI-1", "qty": 12}, {"boq_item": "BOQI-2", "qty": 0}, {"boq_item": "OTHER", "qty": 5}],
		)

		self.assertEqual(len(report.work_items), 1)
		self.assertEqual(report.work_items[0].boq_item, "BOQI-1")
		self.assertEqual(report.work_done, "Roof Combo 120-125 mm: 12.0 M2")

	@patch("construction_management.dpr_bot.api.frappe.get_all")
	def test_empty_boq_qty_keeps_an_earlier_work_done_note(self, get_all):
		get_all.return_value = [
			frappe._dict(name="BOQI-1", label="Roof Combo 120-125 mm", description="", unit="M2"),
		]
		report = frappe._dict(project="1001", work_done="13", work_items=[])
		report.set = lambda field, rows: setattr(report, field, [frappe._dict(row) for row in rows])
		report.get = lambda field: getattr(report, field, None)

		api._apply_work_items(report, [{"boq_item": "BOQI-1", "qty": 0}])

		self.assertEqual(report.work_items, [])
		self.assertEqual(report.work_done, "13")
