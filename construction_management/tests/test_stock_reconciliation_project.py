# Copyright (c) 2024, Construction Management
# License: MIT

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import nowdate, nowtime

from construction_management.overrides.stock_reconciliation import (
	ensure_item_projects,
	resolve_stock_reconciliation_item_project,
)


class TestStockReconciliationProject(FrappeTestCase):
	def setUp(self):
		self.company = frappe.db.get_single_value("Global Defaults", "default_company") or frappe.db.get_value(
			"Company", {}, "name"
		)
		if not self.company:
			self.skipTest("No company available for tests")
		self.project = self._ensure_project("SR-PROJ-TEST")
		self.item = self._ensure_item("SR-ITEM-TEST-PROJ")
		self.warehouse_linked = self._ensure_warehouse("SR Wh Linked", self.project)
		self.warehouse_plain = self._ensure_warehouse("SR Wh Plain", None)

	def test_resolve_prefers_explicit_row_project(self):
		doc = frappe._dict(company=self.company)
		row = frappe._dict(warehouse=self.warehouse_linked, project="OTHER-PROJ")
		self.assertEqual(resolve_stock_reconciliation_item_project(doc, row), "OTHER-PROJ")

	def test_resolve_from_warehouse_when_row_blank(self):
		doc = frappe._dict(company=self.company)
		row = frappe._dict(warehouse=self.warehouse_linked)
		self.assertEqual(resolve_stock_reconciliation_item_project(doc, row), self.project)

	def test_ensure_fills_blank_line_project(self):
		sr = frappe.new_doc("Stock Reconciliation")
		sr.company = self.company
		sr.append("items", {"item_code": self.item, "warehouse": self.warehouse_linked, "qty": 1, "valuation_rate": 10})
		ensure_item_projects(sr)
		self.assertEqual(sr.items[0].project, self.project)

	def test_submit_posts_project_on_sle_and_gl(self):
		if not frappe.db.get_value("Company", self.company, "enable_perpetual_inventory"):
			self.skipTest("Perpetual inventory disabled")

		expense_account = frappe.db.get_value(
			"Account",
			{"company": self.company, "account_type": "Stock Adjustment", "is_group": 0, "disabled": 0},
			"name",
		) or frappe.db.get_value(
			"Account",
			{"company": self.company, "account_name": "Stock Adjustment", "is_group": 0, "disabled": 0},
			"name",
		)
		cost_center = frappe.get_cached_value("Company", self.company, "cost_center")
		if not expense_account or not cost_center:
			self.skipTest("Stock adjustment account or cost center missing")

		sr = frappe.new_doc("Stock Reconciliation")
		sr.company = self.company
		sr.purpose = "Stock Reconciliation"
		sr.posting_date = nowdate()
		sr.posting_time = nowtime()
		sr.set_posting_time = 1
		sr.expense_account = expense_account
		sr.cost_center = cost_center
		sr.append(
			"items",
			{
				"item_code": self.item,
				"warehouse": self.warehouse_linked,
				"qty": 5,
				"valuation_rate": 12,
			},
		)
		sr.insert(ignore_permissions=True)
		self.assertEqual(sr.items[0].project, self.project)
		sr.submit()

		sle_projects = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_type": "Stock Reconciliation", "voucher_no": sr.name, "is_cancelled": 0},
			pluck="project",
		)
		self.assertTrue(sle_projects)
		self.assertTrue(all(p == self.project for p in sle_projects if p))

		gl_projects = frappe.get_all(
			"GL Entry",
			filters={"voucher_type": "Stock Reconciliation", "voucher_no": sr.name, "is_cancelled": 0},
			pluck="project",
		)
		self.assertTrue(gl_projects)
		self.assertTrue(all(p == self.project for p in gl_projects if p))

	def test_submit_without_warehouse_project_leaves_sle_untagged(self):
		expense_account = frappe.db.get_value(
			"Account",
			{"company": self.company, "account_type": "Stock Adjustment", "is_group": 0, "disabled": 0},
			"name",
		)
		cost_center = frappe.get_cached_value("Company", self.company, "cost_center")
		if not expense_account or not cost_center:
			self.skipTest("Stock adjustment account or cost center missing")

		sr = frappe.new_doc("Stock Reconciliation")
		sr.company = self.company
		sr.purpose = "Stock Reconciliation"
		sr.posting_date = nowdate()
		sr.posting_time = nowtime()
		sr.set_posting_time = 1
		sr.expense_account = expense_account
		sr.cost_center = cost_center
		sr.append(
			"items",
			{
				"item_code": self.item,
				"warehouse": self.warehouse_plain,
				"qty": 3,
				"valuation_rate": 8,
			},
		)
		sr.insert(ignore_permissions=True)
		sr.submit()

		sle_projects = frappe.get_all(
			"Stock Ledger Entry",
			filters={"voucher_type": "Stock Reconciliation", "voucher_no": sr.name, "is_cancelled": 0},
			pluck="project",
		)
		self.assertTrue(sle_projects)
		self.assertTrue(all(not p for p in sle_projects))

	def _ensure_project(self, name):
		if frappe.db.exists("Project", name):
			return name
		doc = frappe.new_doc("Project")
		doc.project_name = name
		doc.company = self.company
		doc.insert(ignore_permissions=True)
		return doc.name

	def _ensure_item(self, item_code):
		if frappe.db.exists("Item", item_code):
			return item_code
		item = frappe.new_doc("Item")
		item.item_code = item_code
		item.item_name = item_code
		item.item_group = frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "Products"
		item.stock_uom = "Nos"
		item.is_stock_item = 1
		item.valuation_rate = 10
		item.insert(ignore_permissions=True)
		return item.name

	def _ensure_warehouse(self, wh_name, project):
		full_name = f"{wh_name} - {self.company}"
		if frappe.db.exists("Warehouse", full_name):
			if project and frappe.db.has_column("Warehouse", "custom_project"):
				frappe.db.set_value("Warehouse", full_name, "custom_project", project)
			elif project:
				frappe.db.set_value("Warehouse", full_name, "project", project)
			return full_name

		wh = frappe.new_doc("Warehouse")
		wh.warehouse_name = wh_name
		wh.company = self.company
		if project:
			if frappe.db.has_column("Warehouse", "custom_project"):
				wh.custom_project = project
			elif frappe.db.has_column("Warehouse", "project"):
				wh.project = project
		wh.insert(ignore_permissions=True)
		return wh.name