# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import cint, flt

from redtra_customisation.override.purchase_invoice import CustomPurchaseInvoice

from construction_management.api.purchase_retention_release import (
	available_retention,
	get_retention_release_balance,
	prepare_retention_release_invoice,
)
from construction_management.overrides.purchase_invoice import (
	PurchaseInvoiceOverride,
	apply_purchase_deductions,
)


class TestPurchaseRetentionRelease(IntegrationTestCase):
	def test_available_is_opening_plus_deducted_minus_released(self):
		self.assertEqual(available_retention(10000, 2500, 4000), 8500)
		self.assertEqual(available_retention(1000, 0.5, 0.25), 1000.25)
		self.assertEqual(available_retention(0, 500, 500), 0)
		self.assertEqual(available_retention(0, 0, 25), -25)

	def test_opening_retention_increases_the_held_balance(self):
		po = self._subcontract_po()
		if not po:
			self.skipTest("No submitted subcontractor Purchase Order on this site")

		before = get_retention_release_balance(po.name)
		frappe.db.set_value(
			"Purchase Order",
			po.name,
			"custom_opening_retention",
			flt(before["opening"]) + 1234.56,
		)
		after = get_retention_release_balance(po.name)

		self.assertAlmostEqual(after["opening"], before["opening"] + 1234.56, places=2)
		self.assertAlmostEqual(after["deducted"], before["deducted"], places=2)
		self.assertAlmostEqual(after["released"], before["released"], places=2)
		self.assertAlmostEqual(after["available"], before["available"] + 1234.56, places=2)

	def test_release_cannot_exceed_the_held_balance(self):
		po = self._subcontract_po()
		if not po:
			self.skipTest("No submitted subcontractor Purchase Order on this site")

		doc = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": po.company,
				"supplier": po.supplier,
				"currency": po.currency or "AED",
				"custom_is_retention_release": 1,
				"items": [
					{
						"item_code": "RETENTION-RELEASE",
						"qty": 1,
						"rate": 999999999,
						"amount": 999999999,
						"purchase_order": po.name,
					}
				],
			}
		)
		self.assertRaises(frappe.ValidationError, prepare_retention_release_invoice, doc)

	@patch("construction_management.api.purchase_receipt_utils.get_purchase_billable_amounts")
	def test_release_invoice_does_not_deduct_retention_again(self, mock_billable):
		doc = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"custom_is_retention_release": 1,
				"project": "SKD-46",
				"items": [
					{
						"item_code": "RETENTION-RELEASE",
						"qty": 1,
						"rate": 1000,
						"amount": 1000,
						"purchase_order": "SKD-LPO-00220",
					}
				],
			}
		)
		apply_purchase_deductions(doc)
		mock_billable.assert_not_called()
		self.assertFalse(any(row.item_code == "RETENTION-DEDUCTION" for row in doc.items))

	@patch.object(CustomPurchaseInvoice, "get_gl_entries")
	def test_release_ledger_debits_retention_and_vat(self, mock_super_gl):
		po = self._subcontract_po()
		if not po:
			self.skipTest("No submitted subcontractor Purchase Order on this site")

		retention = frappe.db.get_value("BOQ Settings", po.company, "purchase_retention_account")
		expense = frappe.db.get_value("Company", po.company, "default_expense_account")
		payable = frappe.db.get_value("Company", po.company, "default_payable_account")
		vat = frappe.db.get_value(
			"Account",
			{"company": po.company, "account_type": "Tax", "is_group": 0},
			"name",
		)
		if not (retention and expense and payable and vat) or expense == retention:
			self.skipTest("Retention, expense, VAT, or payable account is missing")

		pi = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": po.company,
				"supplier": po.supplier,
				"project": po.project,
				"currency": po.currency or "AED",
				"conversion_rate": 1,
				"custom_is_retention_release": 1,
				"items": [
					{
						"item_code": "RETENTION-RELEASE",
						"qty": 1,
						"rate": 1000,
						"amount": 1000,
						"base_amount": 1000,
						"expense_account": expense,
						"purchase_order": po.name,
						"project": po.project,
					}
				],
				"taxes": [
					{
						"account_head": vat,
						"charge_type": "On Net Total",
						"rate": 5,
						"tax_amount": 50,
						"description": "VAT",
					}
				],
			}
		)
		mock_super_gl.return_value = [
			{"account": expense, "debit": 1000, "credit": 0, "account_currency": "AED"},
			{"account": vat, "debit": 50, "credit": 0},
			{"account": payable, "debit": 0, "credit": 1050},
		]

		gl = PurchaseInvoiceOverride.get_gl_entries(pi)
		retention_debit = sum(flt(row.get("debit")) for row in gl if row.get("account") == retention)
		retention_credit = sum(flt(row.get("credit")) for row in gl if row.get("account") == retention)
		vat_debit = sum(flt(row.get("debit")) for row in gl if row.get("account") == vat)
		payable_credit = sum(flt(row.get("credit")) for row in gl if row.get("account") == payable)
		expense_debit = sum(flt(row.get("debit")) for row in gl if row.get("account") == expense)

		self.assertAlmostEqual(retention_debit, 1000, places=2)
		self.assertAlmostEqual(retention_credit, 0, places=2)
		self.assertAlmostEqual(vat_debit, 50, places=2)
		self.assertAlmostEqual(payable_credit, 1050, places=2)
		self.assertAlmostEqual(expense_debit, 0, places=2)
		self.assertAlmostEqual(
			sum(flt(row.get("debit")) for row in gl),
			sum(flt(row.get("credit")) for row in gl),
			places=2,
		)

	def test_draft_release_invoice_posts_retention_vat_and_payable(self):
		po = self._subcontract_po()
		if not po:
			self.skipTest("No submitted subcontractor Purchase Order on this site")
		if not frappe.db.get_value("BOQ Settings", po.company, "purchase_retention_account"):
			self.skipTest("Purchase retention account is not configured")
		from construction_management.api.purchase_retention_release import (
			_purchase_tax_template,
			make_retention_release_invoice,
		)

		try:
			_purchase_tax_template(po)
		except Exception:
			self.skipTest("No purchase tax template for this order")

		before = get_retention_release_balance(po.name)
		frappe.db.set_value(
			"Purchase Order",
			po.name,
			"custom_opening_retention",
			flt(before["opening"]) + 1000,
		)
		name = make_retention_release_invoice(po.name, 1000)
		pi = frappe.get_doc("Purchase Invoice", name)

		self.assertEqual(pi.docstatus, 0)
		self.assertEqual(cint(pi.custom_is_retention_release), 1)
		self.assertAlmostEqual(flt(pi.net_total), 1000, places=2)
		self.assertGreater(flt(pi.total_taxes_and_charges), 0)
		self.assertEqual(len(pi.items), 1)
		self.assertEqual(pi.items[0].item_code, "RETENTION-RELEASE")
		self.assertEqual(
			pi.items[0].expense_account,
			frappe.db.get_value("BOQ Settings", po.company, "purchase_retention_account"),
		)

		gl = PurchaseInvoiceOverride.get_gl_entries(pi)
		retention = pi.items[0].expense_account
		self.assertAlmostEqual(
			sum(flt(row.get("debit")) for row in gl if row.get("account") == retention),
			1000,
			places=2,
		)
		self.assertGreater(
			sum(flt(row.get("debit")) for row in gl if row.get("account") != retention and flt(row.get("debit"))),
			0,
		)
		self.assertAlmostEqual(
			sum(flt(row.get("debit")) for row in gl),
			sum(flt(row.get("credit")) for row in gl),
			places=2,
		)

	def _subcontract_po(self):
		names = frappe.get_all(
			"Purchase Order",
			filters={"docstatus": 1, "custom_suppliersubcontractor": "Subcontractor"},
			pluck="name",
			order_by="modified desc",
			limit=1,
		)
		if not names:
			return None
		return frappe.get_doc("Purchase Order", names[0])
