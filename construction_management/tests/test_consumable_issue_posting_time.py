# Copyright (c) 2026, Construction Management
# License: MIT

import unittest

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, flt, get_time, getdate, nowtime, today

from construction_management.api.consumable_receipt import TRANSFER_LINK

MRG = "M R G INSULATION WORKS L.L.C"
# Later in the day than any time the test can run at, like a draft created late and submitted early.
LATE_TIME = "23:59:59.900000"


class TestConsumableIssuePostingTime(IntegrationTestCase):
	"""The auto Material Issue of a backdated controlled transfer posts right after the transfer."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Company", MRG):
			raise unittest.SkipTest(f"{MRG} is not on this site")
		suffix = frappe.generate_hash(length=6)
		cls.project = _project(f"TEST-CONSUMABLE-ISSUE-{suffix}")
		cls.store = _warehouse(f"Consumable Issue Store {suffix}")
		cls.site = _warehouse(f"Consumable Issue Site {suffix}", cls.project)
		cls.item = _consumable(f"TEST-CONSUMABLE-{suffix}")
		frappe.db.set_value("BOQ Settings", MRG, "auto_consume_consumables_at_site", 1)
		cls.posting_date = add_days(today(), -2)
		_receive(cls.item, cls.store, 10, add_days(cls.posting_date, -1))

	def test_issue_posts_after_backdated_transfer_into_empty_site(self):
		self.assertGreater(get_time(LATE_TIME), get_time(nowtime()))
		self.assertEqual(_balance(self.item, self.site), 0)

		transfer = _transfer(self.item, self.store, self.site, 2, self.posting_date, LATE_TIME)
		transfer.submit()

		issue = frappe.get_doc("Stock Entry", {TRANSFER_LINK: transfer.name, "docstatus": 1})
		self.assertEqual(issue.stock_entry_type, "Material Issue")
		self.assertEqual(getdate(issue.posting_date), getdate(transfer.posting_date))
		self.assertEqual(get_time(issue.posting_time), get_time(LATE_TIME))

		ledger = frappe.get_all(
			"Stock Ledger Entry",
			filters={"item_code": self.item, "warehouse": self.site, "is_cancelled": 0},
			fields=["voucher_no", "actual_qty", "qty_after_transaction"],
			order_by="posting_datetime asc, creation asc",
		)
		self.assertEqual(
			[(row.voucher_no, flt(row.actual_qty), flt(row.qty_after_transaction)) for row in ledger],
			[(transfer.name, 2, 2), (issue.name, -2, 0)],
		)

		transfer.reload()
		transfer.flags.controlled_procurement_api = True
		transfer.cancel()
		self.assertEqual(frappe.db.get_value("Stock Entry", issue.name, "docstatus"), 2)
		self.assertEqual(_balance(self.item, self.site), 0)


def _project(name):
	project = frappe.new_doc("Project")
	project.project_name = name
	project.company = MRG
	project.insert(ignore_permissions=True)
	return project.name


def _warehouse(name, project=None):
	warehouse = frappe.new_doc("Warehouse")
	warehouse.warehouse_name = name
	warehouse.company = MRG
	warehouse.custom_project = project
	warehouse.insert(ignore_permissions=True)
	return warehouse.name


def _consumable(item_code):
	item = frappe.new_doc("Item")
	item.update({
		"item_code": item_code,
		"item_name": item_code,
		"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
		"stock_uom": "Nos",
		"is_stock_item": 1,
		"controlled_procurement_catalog": 1,
		"controlled_item_type": "Consumable",
	})
	item.flags.controlled_procurement_api = True
	item.insert(ignore_permissions=True)
	return item.name


def _receive(item_code, warehouse, qty, posting_date):
	entry = frappe.new_doc("Stock Entry")
	entry.update({
		"stock_entry_type": "Material Receipt",
		"company": MRG,
		"set_posting_time": 1,
		"posting_date": posting_date,
		"posting_time": "00:00:00",
	})
	entry.append("items", {"item_code": item_code, "t_warehouse": warehouse, "qty": qty, "basic_rate": 10})
	entry.insert(ignore_permissions=True)
	entry.submit()


def _transfer(item_code, source, target, qty, posting_date, posting_time):
	entry = frappe.new_doc("Stock Entry")
	entry.update({
		"stock_entry_type": frappe.db.get_value(
			"Stock Entry Type", {"purpose": "Material Transfer"}, "name", order_by="is_standard desc"
		),
		"company": MRG,
		"controlled_procurement": 1,
		"from_warehouse": source,
		"to_warehouse": target,
		"set_posting_time": 1,
		"posting_date": posting_date,
		"posting_time": posting_time,
	})
	entry.append("items", {
		"item_code": item_code, "s_warehouse": source, "t_warehouse": target, "qty": qty,
		"uom": "Nos", "stock_uom": "Nos", "conversion_factor": 1,
	})
	entry.flags.controlled_procurement_api = True
	entry.insert(ignore_permissions=True)
	return entry


def _balance(item_code, warehouse):
	return flt(frappe.db.get_value("Bin", {"item_code": item_code, "warehouse": warehouse}, "actual_qty"))
