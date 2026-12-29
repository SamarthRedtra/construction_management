# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.api import supplier_invoice_check as check


def invoice(name, number, total=100, date="2026-12-01", company="SKADA"):
	return frappe._dict(
		name=name, company=company, posting_date=date, grand_total=total, currency="AED",
		status="Unpaid", docstatus=1, custom_supplier_invoice_no=number,
	)


class TestSupplierInvoiceCheck(UnitTestCase):
	def find(self, rows, number, **kwargs):
		with patch.object(check.frappe, "get_all", side_effect=lambda *a, **k: [frappe._dict(row) for row in rows]) as get_all:
			found = check.find_duplicates("SUP", number, **kwargs)
		self.filters = get_all.call_args.kwargs["filters"] if get_all.called else None
		return [row.name for row in found]

	def test_same_number_written_differently(self):
		rows = [invoice("A", "INV-001"), invoice("B", "inv 001 "), invoice("C", "INV-002")]
		self.assertEqual(self.find(rows, "INV/001"), ["A", "B"])

	def test_other_company_is_included(self):
		self.assertEqual(self.find([invoice("A", "26", company="MRG")], "26"), ["A"])

	def test_ignores_itself_cancelled_and_returns(self):
		self.find([], "26", name="ME")
		self.assertEqual(self.filters["name"], ["!=", "ME"])
		self.assertEqual(self.filters["docstatus"], ["<", 2])
		self.assertEqual(self.filters["is_return"], 0)
		self.assertEqual(self.filters["supplier"], "SUP")

	def test_nothing_to_check(self):
		for number in (None, "", "  ", "-"):
			self.assertEqual(self.find([invoice("A", "-")], number), [])

	def test_voucher_needs_same_date_and_amount(self):
		rows = [invoice("A", "VOUCHER", 500), invoice("B", "Voucher", 700), invoice("C", "voucher", 500, "2026-12-02")]
		self.assertEqual(self.find(rows, "Voucher", grand_total=500, posting_date="2026-12-01"), ["A"])
		self.assertEqual(self.find(rows, "Voucher"), [])

	def test_same_amount_is_marked(self):
		with patch.object(check.frappe, "get_all", return_value=[invoice("A", "7", 100), invoice("B", "7", 90)]):
			rows = check.find_duplicates("SUP", "7", grand_total="100.00")
		self.assertEqual([row.same_amount for row in rows], [True, False])

	def test_details_hidden_without_access(self):
		def allowed(doctype, ptype, doc=None):
			return doc is None

		with (
			patch.object(check.frappe, "get_all", return_value=[invoice("A", "7")]),
			patch.object(check.frappe, "has_permission", side_effect=allowed),
		):
			rows = check.get_duplicates("SUP", "7", grand_total=100)
		self.assertIsNone(rows[0].grand_total)
		self.assertFalse(rows[0].same_amount)
