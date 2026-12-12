# Copyright (c) 2026, Construction Management
# License: MIT

import unittest
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import add_days, flt, get_time, today

from construction_management.api import controlled_procurement as procurement

MRG = "M R G INSULATION WORKS L.L.C"
GET_ALL = "construction_management.api.controlled_procurement.frappe.get_all"


def _receipt(workspace=True, is_return=0, warehouse="Stores - MRG", posting_time="15:42:10"):
	doc = frappe._dict(
		posting_date="2026-12-10",
		posting_time=posting_time,
		set_posting_time=0,
		is_return=is_return,
		docstatus=0,
		flags=frappe._dict(controlled_procurement_api=workspace),
		items=[frappe._dict(item_code="BOARD", warehouse=warehouse, rejected_warehouse=None)],
	)
	return doc


class TestReceiptPostingTimeRule(UnitTestCase):
	def test_workspace_receipt_posts_at_start_of_day(self):
		doc = _receipt()
		with patch(GET_ALL, return_value=[]):
			procurement.set_receipt_posting_time(doc)
		self.assertEqual((doc.posting_time, doc.set_posting_time), ("00:00:00", 1))

	def test_returns_and_desk_receipts_keep_their_time(self):
		for doc in (_receipt(workspace=False), _receipt(is_return=1)):
			procurement.set_receipt_posting_time(doc)
			self.assertEqual(doc.posting_time, "15:42:10")

	def test_receipt_comes_after_a_same_day_stock_count(self):
		counts = [
			frappe._dict(item_code="BOARD", warehouse="Stores - MRG", posting_time=timedelta(hours=10, seconds=30, microseconds=5)),
			# a later count in another warehouse does not matter
			frappe._dict(item_code="BOARD", warehouse="Site - MRG", posting_time=timedelta(hours=18)),
		]
		doc = _receipt()
		with patch(GET_ALL, return_value=counts):
			procurement.set_receipt_posting_time(doc)
		self.assertEqual(doc.posting_time, "10:00:30.000005")


class TestReceiptStockIsThereAllDay(IntegrationTestCase):
	"""A transfer posted early in the day finds stock from a Receive Note saved later that day."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Company", MRG):
			raise unittest.SkipTest(f"{MRG} is not on this site")
		suffix = frappe.generate_hash(length=6)
		project = frappe.get_doc({"doctype": "Project", "project_name": f"TEST-RECEIPT-TIME-{suffix}", "company": MRG})
		project.insert(ignore_permissions=True)
		cls.store = _warehouse(f"Receipt Time Store {suffix}", project.name)
		cls.site = _warehouse(f"Receipt Time Site {suffix}", project.name)
		cls.item = _stock_item(f"TEST-RECEIPT-TIME-{suffix}")
		cls.supplier = frappe.db.get_value("Supplier", {"disabled": 0}, "name")
		if not cls.supplier:
			raise unittest.SkipTest("No supplier on this site")
		# The check only means something when stock may not go negative (as on production).
		cls.negative_stock = frappe.db.get_single_value("Stock Settings", "allow_negative_stock")
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)

	@classmethod
	def tearDownClass(cls):
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", cls.negative_stock or 0)
		super().tearDownClass()

	def test_early_transfer_finds_stock_received_that_day(self):
		receipt = self._receive(add_days(today(), -1))
		self.assertEqual(get_time(receipt.posting_time), get_time("00:00:00"))
		self._transfer(receipt.posting_date).submit()
		balance = frappe.db.get_value("Bin", {"item_code": self.item, "warehouse": self.store}, "actual_qty")
		self.assertEqual(flt(balance), 2)

	def test_without_the_rule_the_early_transfer_fails(self):
		with patch.object(procurement, "set_receipt_posting_time"):
			receipt = self._receive(add_days(today(), -3))
		self.assertEqual(get_time(receipt.posting_time), get_time("16:45:00"))
		with self.assertRaises(frappe.ValidationError):
			self._transfer(receipt.posting_date).submit()

	def _receive(self, day):
		receipt = frappe.new_doc("Purchase Receipt")
		receipt.update({
			"company": MRG, "supplier": self.supplier, "posting_date": day,
			"set_posting_time": 1, "posting_time": "16:45:00",
			"supplier_delivery_note": f"DO-TEST-{frappe.generate_hash(length=8)}",
		})
		receipt.append("items", {
			"item_code": self.item, "qty": 5, "received_qty": 5, "rate": 10, "warehouse": self.store,
			"uom": "Nos", "stock_uom": "Nos", "conversion_factor": 1,
		})
		receipt.flags.controlled_procurement_api = True
		receipt.insert(ignore_permissions=True)
		receipt.submit()
		return receipt

	def _transfer(self, day):
		transfer = frappe.new_doc("Stock Entry")
		transfer.update({
			"stock_entry_type": "Material Transfer", "company": MRG,
			"set_posting_time": 1, "posting_date": day, "posting_time": "08:00:00",
		})
		transfer.append("items", {
			"item_code": self.item, "s_warehouse": self.store, "t_warehouse": self.site, "qty": 3,
			"uom": "Nos", "stock_uom": "Nos", "conversion_factor": 1,
		})
		transfer.insert(ignore_permissions=True)
		return transfer


def _warehouse(name, project):
	warehouse = frappe.new_doc("Warehouse")
	warehouse.warehouse_name = name
	warehouse.company = MRG
	warehouse.custom_project = project
	warehouse.insert(ignore_permissions=True)
	return warehouse.name


def _stock_item(item_code):
	item = frappe.new_doc("Item")
	item.update({
		"item_code": item_code, "item_name": item_code, "stock_uom": "Nos", "is_stock_item": 1,
		"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name"),
	})
	item.insert(ignore_permissions=True)
	return item.name
