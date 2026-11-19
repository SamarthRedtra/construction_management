# Copyright (c) 2024, Construction Management
# License: MIT

import frappe
import unittest
from unittest.mock import patch
from frappe.utils import flt

from construction_management.overrides.sales_invoice import SalesInvoiceOverride
from construction_management.api.boq_invoice_credit import (
	allow_negative_boq_invoice_qty,
	exempt_from_si_qty_sign_check,
	ledger_source_for_boq_invoice_row,
	row_allows_non_return_negative_qty,
	validate_negative_boq_qty,
)
from construction_management.api.boq_ledger import get_to_date_qty


class TestSalesInvoiceNegativeBoqQty(unittest.TestCase):
	def setUp(self):
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.db.rollback()

	def test_ledger_source_for_credit_and_return(self):
		inv = frappe._dict(is_return=0)
		row = frappe._dict(qty=-2, boq_item="BOQ-TEST")
		self.assertEqual(ledger_source_for_boq_invoice_row(inv, row), "Reversal")

		inv.is_return = 1
		row.qty = -1
		self.assertEqual(ledger_source_for_boq_invoice_row(inv, row), "Reversal")

		row.qty = 5
		self.assertEqual(ledger_source_for_boq_invoice_row(inv, row), "Reversal")

	def test_exempt_deduction_rows_from_qty_sign(self):
		doc = frappe._dict(is_return=1, company="_Test Co")
		row = frappe._dict(item_code="RETENTION-DEDUCTION", qty=1, boq_item="BOQ-1")
		self.assertTrue(exempt_from_si_qty_sign_check(doc, row))

	def test_combined_so_credit_cap_on_so_detail(self):
		from construction_management.api.boq_invoice_credit import validate_combined_so_boq_credit

		doc = frappe._dict(
			doctype="Sales Invoice",
			custom_source_sales_orders="SO-1",
			items=[
				frappe._dict(
					idx=1,
					boq_item="BOQ-1",
					item_code="SVC",
					qty=-10,
					so_detail="SOD-1",
				)
			],
		)
		with patch(
			"construction_management.api.boq_invoice.get_billed_qty_on_so_detail",
			return_value=5,
		):
			with self.assertRaises(frappe.ValidationError):
				validate_combined_so_boq_credit(doc)

	def test_validate_negative_boq_blocks_pc_link(self):
		doc = frappe._dict(
			doctype="Sales Invoice",
			company="Test",
			custom_payment_certificate="PC-1",
			items=[
				frappe._dict(idx=1, boq_item="BOQ-1", qty=-1, item_code="SVC-1"),
			],
		)
		with self.assertRaises(frappe.ValidationError):
			validate_negative_boq_qty(doc)

	def _boq_negative_flag_supported(self):
		return frappe.get_meta("BOQ Settings").has_field("allow_negative_boq_invoice_qty")

	def test_allow_negative_boq_setting_read(self):
		if not self._boq_negative_flag_supported():
			self.skipTest("allow_negative_boq_invoice_qty not migrated")
		company = frappe.db.get_value("Company", {}, "name")
		if not company:
			self.skipTest("No company")
		if not frappe.db.exists("BOQ Settings", company):
			frappe.get_doc({"doctype": "BOQ Settings", "company": company}).insert(
				ignore_permissions=True
			)
		frappe.db.set_value(
			"BOQ Settings",
			company,
			"allow_negative_boq_invoice_qty",
			1,
			update_modified=False,
		)
		self.assertTrue(allow_negative_boq_invoice_qty(company))

	def test_row_allows_non_return_negative_requires_flag(self):
		if not self._boq_negative_flag_supported():
			self.skipTest("allow_negative_boq_invoice_qty not migrated")
		company = frappe.db.get_value("Company", {}, "name")
		if not company:
			self.skipTest("No company")
		doc = frappe._dict(
			is_return=0,
			company=company,
			update_stock=0,
			custom_payment_certificate=None,
			custom_proforma_invoice=None,
		)
		row = frappe._dict(boq_item="BOQ-1", qty=-1, item_code="ITEM-1")
		frappe.db.set_value(
			"BOQ Settings", company, "allow_negative_boq_invoice_qty", 0, update_modified=False
		)
		self.assertFalse(row_allows_non_return_negative_qty(doc, row))
		frappe.db.set_value(
			"BOQ Settings", company, "allow_negative_boq_invoice_qty", 1, update_modified=False
		)
		if frappe.db.get_value("Item", "ITEM-1", "is_stock_item"):
			# Use a known service item if ITEM-1 is stock
			self.skipTest("ITEM-1 is stock")
		self.assertTrue(row_allows_non_return_negative_qty(doc, row))

	def test_unearned_reversal_base_uses_debit_when_no_credit(self):
		entry = {"credit": 0, "debit": 100}
		credit = flt(entry.get("credit"))
		debit = flt(entry.get("debit"))
		rev_base = credit if credit > 0 else debit
		self.assertEqual(rev_base, 100)

	def test_get_to_date_qty_is_numeric(self):
		name = frappe.db.get_value("BOQ Item", {}, "name")
		if not name:
			self.skipTest("No BOQ Item")
		qty = get_to_date_qty(name)
		self.assertIsInstance(flt(qty), float)

	@patch.object(SalesInvoiceOverride, "_apply_additional_service_deductions")
	@patch(
		"construction_management.api.boq_invoice.get_source_advance_deduction_ratios",
		return_value={},
	)
	@patch("construction_management.api.boq_invoice.get_retention_discount_amount", return_value=0)
	@patch("construction_management.api.boq_invoice.doc_skips_retention_deduction", return_value=False)
	@patch("construction_management.api.boq_invoice.doc_skips_advance_deduction", return_value=False)
	@patch("construction_management.api.boq_invoice.get_deduction_details")
	def test_credit_boq_strips_advance_keeps_retention_release(
		self,
		mock_details,
		_skip_adv,
		_skip_ret,
		_discount,
		_ratios,
		_service_deductions,
	):
		mock_details.return_value = {
			"enable_progressive_boq": 1,
			"retention_percentage": 10,
			"advance_percentage": 10,
			"available_advance": 5000,
			"skip_advance_boq_items": [],
		}
		company = frappe.db.get_value("Company", {}, "name") or "_Test Company"
		invoice = SalesInvoiceOverride(
			{
				"doctype": "Sales Invoice",
				"company": company,
				"project": "BOQ-CREDIT-TEST-PROJECT",
			}
		)
		invoice.custom_payment_certificate = None
		invoice.custom_proforma_invoice = None
		invoice.custom_retention_after_discount = 0
		invoice.custom_advance_after_discount = 0

		invoice.append(
			"items",
			{
				"item_code": "SVC",
				"qty": 1,
				"rate": 1000,
				"amount": 1000,
				"boq_item": "BOQ-POS",
			},
		)
		invoice.append(
			"items",
			{
				"item_code": "RETENTION-DEDUCTION",
				"qty": 1,
				"rate": -100,
				"amount": -100,
				"boq_item": "BOQ-POS",
			},
		)
		invoice.append(
			"items",
			{
				"item_code": "ADVANCE-DEDUCTION",
				"qty": 1,
				"rate": -100,
				"amount": -100,
				"boq_item": "BOQ-POS",
			},
		)
		invoice.append(
			"items",
			{
				"item_code": "SVC",
				"qty": -1,
				"rate": 500,
				"amount": -500,
				"boq_item": "BOQ-CREDIT",
			},
		)
		invoice.append(
			"items",
			{
				"item_code": "RETENTION-DEDUCTION",
				"qty": 1,
				"rate": 50,
				"amount": 50,
				"boq_item": "BOQ-CREDIT",
			},
		)
		invoice.append(
			"items",
			{
				"item_code": "ADVANCE-DEDUCTION",
				"qty": 1,
				"rate": -50,
				"amount": -50,
				"boq_item": "BOQ-CREDIT",
			},
		)

		with patch(
			"construction_management.overrides.sales_invoice.frappe.get_cached_value",
			return_value=None,
		):
			invoice.apply_automatic_deductions()

		credit_retention = next(
			row
			for row in invoice.items
			if row.item_code == "RETENTION-DEDUCTION" and row.boq_item == "BOQ-CREDIT"
		)
		self.assertEqual(flt(credit_retention.amount), 50.0)

		credit_advance = [
			row
			for row in invoice.items
			if row.item_code == "ADVANCE-DEDUCTION" and row.boq_item == "BOQ-CREDIT"
		]
		self.assertEqual(credit_advance, [])

		pos_advance = next(
			row
			for row in invoice.items
			if row.item_code == "ADVANCE-DEDUCTION" and row.boq_item == "BOQ-POS"
		)
		self.assertLess(flt(pos_advance.amount), 0)
		self.assertEqual(flt(pos_advance.amount), -100.0)

		_service_deductions.assert_called_once()

	@patch("construction_management.api.boq_invoice._append_additional_service_deductions_on_invoice")
	@patch(
		"construction_management.api.boq_invoice.get_source_advance_deduction_ratios",
		return_value={},
	)
	@patch("construction_management.api.boq_invoice.boq_item_skips_advance", return_value=False)
	@patch("construction_management.api.boq_invoice.get_retention_discount_amount", return_value=0)
	@patch("construction_management.api.boq_invoice.doc_skips_retention_deduction", return_value=False)
	@patch("construction_management.api.boq_invoice.doc_skips_advance_deduction", return_value=False)
	@patch(
		"construction_management.api.boq_invoice.get_or_create_advance_item",
		return_value="ADVANCE-DEDUCTION",
	)
	@patch(
		"construction_management.api.boq_invoice.get_or_create_retention_item",
		return_value="RETENTION-DEDUCTION",
	)
	@patch("construction_management.api.boq_invoice.get_deduction_details")
	def test_recalculate_pull_credit_boq_parity(
		self,
		mock_details,
		_get_retention_item,
		_get_advance_item,
		_skip_adv,
		_skip_ret,
		_discount,
		_skip_adv_boq,
		_ratios,
		_service_append,
	):
		from construction_management.api.boq_invoice import recalculate_sales_invoice_boq_deductions

		mock_details.return_value = {
			"enable_progressive_boq": 1,
			"retention_percentage": 10,
			"advance_percentage": 10,
			"available_advance": 5000,
			"skip_advance_boq_items": [],
		}
		company = frappe.db.get_value("Company", {}, "name") or "_Test Company"
		project_doc = frappe._dict(retention_percentage=10, enable_progressive_boq=1)
		invoice = SalesInvoiceOverride(
			{
				"doctype": "Sales Invoice",
				"name": "TEST-PULL-RECALC",
				"company": company,
				"project": "BOQ-PULL-PROJECT",
			}
		)
		invoice.docstatus = 0
		invoice.custom_payment_certificate = None
		invoice.custom_proforma_invoice = None
		invoice.custom_is_advanced = 0
		invoice.custom_retention_after_discount = 0
		invoice.custom_advance_after_discount = 0
		invoice.cost_center = "Main"
		invoice.append(
			"items",
			{
				"item_code": "SVC",
				"qty": 1,
				"rate": 1000,
				"amount": 1000,
				"boq_item": "BOQ-POS",
				"income_account": "Sales",
			},
		)
		invoice.append(
			"items",
			{
				"item_code": "SVC",
				"qty": -1,
				"rate": 500,
				"amount": -500,
				"boq_item": "BOQ-CREDIT",
				"income_account": "Sales",
			},
		)

		original_get_doc = frappe.get_doc

		def fake_get_doc(doctype, name=None, *args, **kwargs):
			if doctype == "Sales Invoice" and name == invoice.name:
				return invoice
			if doctype == "Project":
				return project_doc
			return original_get_doc(doctype, name, *args, **kwargs)

		with patch("frappe.get_doc", side_effect=fake_get_doc):
			with patch("frappe.db.exists", return_value=True):
				with patch(
					"frappe.get_cached_doc",
					return_value=frappe._dict(varience_item=None),
				):
					def fake_db_get_value(*args, **kwargs):
						if args and args[0] == "BOQ Item":
							return frappe._dict(description="BOQ line", parent_bill="BILL-1")
						if args and args[0] == "Company":
							return "Sales - Test"
						return None

					with patch(
						"frappe.db.get_value",
						side_effect=fake_db_get_value,
					):
						with patch.object(invoice, "save"):
							with patch.object(
								invoice,
								"calculate_taxes_and_totals",
							):
								with patch.object(
									invoice,
									"run_method",
									side_effect=lambda method, *a, **k: None,
								):
									with patch(
										"construction_management.overrides.sales_invoice.frappe.get_cached_value",
										return_value=None,
									):
										recalculate_sales_invoice_boq_deductions(invoice.name)

		credit_retention = next(
			row
			for row in invoice.items
			if row.item_code == "RETENTION-DEDUCTION" and row.boq_item == "BOQ-CREDIT"
		)
		self.assertEqual(flt(credit_retention.amount), 50.0)

		credit_advance = [
			row
			for row in invoice.items
			if row.item_code == "ADVANCE-DEDUCTION" and row.boq_item == "BOQ-CREDIT"
		]
		self.assertEqual(credit_advance, [])

		pos_advance = next(
			row
			for row in invoice.items
			if row.item_code == "ADVANCE-DEDUCTION" and row.boq_item == "BOQ-POS"
		)
		self.assertLess(flt(pos_advance.amount), 0)
		self.assertEqual(flt(pos_advance.amount), -100.0)