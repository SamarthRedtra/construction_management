# Copyright (c) 2026, Construction Management
# License: MIT

"""Several DPRs for the same BOQ item, site and day, entered through Bulk DPR Entry."""

import unittest
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, today

from construction_management.api.boq_tree import get_item_actual_costs
from construction_management.construction_management.doctype.daily_progress_record.daily_progress_record import (
	MAX_DPRS_PER_DAY,
)
from construction_management.construction_management.page.bulk_dpr_entry.bulk_dpr_entry import cancel_bulk_dpr, save_bulk_dpr

COMPANY = "M R G INSULATION WORKS L.L.C"
DPR = "Daily Progress Record"


class TestMultipleDPRsPerDay(IntegrationTestCase):
	"""Nothing is committed: each test is undone at its end."""

	def setUp(self):
		root = frappe.db.get_value("Warehouse", {"company": COMPANY, "is_group": 1, "parent_warehouse": ["is", "not set"]})
		self.item = frappe.db.get_value(
			"Item", {"is_stock_item": 1, "disabled": 0, "is_fixed_asset": 0, "has_batch_no": 0, "has_serial_no": 0, "has_variants": 0}
		)
		if not root or not self.item:
			raise unittest.SkipTest("Needs MRG and a stock item")
		for target in ("frappe.enqueue", "frappe.db.commit"):
			patcher = patch(target)
			patcher.start()
			self.addCleanup(patcher.stop)
		self.addCleanup(frappe.db.rollback)
		key = frappe.generate_hash(length=6)
		self.warehouse = self._new("Warehouse", warehouse_name=f"TEST-MULTI-{key}", company=COMPANY, parent_warehouse=root)
		self.project = self._new("Project", project_name=f"TEST-MULTI-{key}", company=COMPANY, site_location=self.warehouse)
		self.sites = [self._new("Project Sites", project=self.project, site_name=f"V-{n}") for n in (56, 58)]
		boq = self._new("Project BOQ", project=self.project, company=COMPANY, boq_name=key)
		bill = self._new("BOQ Bill", project_boq=boq, project=self.project, bill_no="1", label="Roof")
		self.boq_item = self._new(
			"BOQ Item", parent_bill=bill, project_boq=boq, project=self.project, label="Roof", description="Roof",
			unit="Nos", total_qty=1000, rate=50,
		)  # fmt: skip
		stock = frappe.get_doc(
			{
				"doctype": "Stock Entry", "stock_entry_type": "Material Receipt", "company": COMPANY,
				"items": [{"item_code": self.item, "qty": 100, "t_warehouse": self.warehouse, "basic_rate": 10}],
			}
		)  # fmt: skip
		stock.insert(ignore_permissions=True, ignore_mandatory=True)
		stock.submit()

	def _new(self, doctype, **values):
		return frappe.get_doc({"doctype": doctype, **values}).insert(ignore_permissions=True, ignore_mandatory=True).name

	def _row(self, area, qty, remarks="", site=0):
		return {
			"boq_item": self.boq_item, "site": self.sites[site], "area_covered": area, "remarks": remarks,
			"materials": [{"item_code": self.item, "qty": qty, "rate": 10}],
		}  # fmt: skip

	def _submit(self, *rows):
		return save_bulk_dpr(self.project, today(), list(rows), submit=True)

	def _count(self):
		return frappe.db.count(DPR, {"project": self.project, "docstatus": 1})

	def test_three_activities_submit_together_and_add_up(self):
		drafts = save_bulk_dpr(
			self.project, today(), [self._row(114, 2, "primer"), self._row(206, 3, "first coat"), self._row(50, 1, "top coat")]
		)["saved_names"]
		rows = [{**self._row(a, q, r), "name": n} for n, (a, q, r) in zip(drafts, ((114, 2, "primer"), (206, 3, "first coat"), (50, 1, "top coat")), strict=True)]
		out = self._submit(*rows)
		self.assertEqual((sorted(out["saved_names"]), out["errors"]), (sorted(drafts), []))
		self.assertEqual(self._count(), 3)
		self.assertEqual(flt(frappe.db.get_value("Bin", {"item_code": self.item, "warehouse": self.warehouse}, "actual_qty")), 94)
		self.assertEqual(get_item_actual_costs(self.boq_item)["material"], 60)  # 6 pieces at 10

	def test_the_limit_is_per_item_site_and_day(self):
		names = self._submit(*[self._row(n, 1) for n in range(1, MAX_DPRS_PER_DAY + 1)])["saved_names"]
		with self.assertRaisesRegex(frappe.ValidationError, "limit is 3 per day"):
			save_bulk_dpr(self.project, today(), [self._row(9, 1)])
		self.assertEqual(self._submit(self._row(1, 1, site=1))["errors"], [])  # another site has its own count
		cancel_bulk_dpr(names[:1])
		self.assertEqual(self._submit(self._row(9, 1))["errors"], [])  # a cancelled one frees its place

	def test_an_exact_copy_is_refused(self):
		self._submit(self._row(114, 2, "Primer"))
		with self.assertRaisesRegex(frappe.ValidationError, "exact copy"):
			save_bulk_dpr(self.project, today(), [self._row(114, 2, " primer ")])
		self.assertEqual(self._submit(self._row(114, 2, "Second coat"))["errors"], [])
		self.assertEqual(self._count(), 2)
