# Copyright (c) 2026, Construction Management
# License: MIT

import frappe
from frappe.tests import IntegrationTestCase

from construction_management.api import receipt_billing_check as billing


class TestReceiptBillingCheck(IntegrationTestCase):
	"""One GRN line with quantity 4. Rows are written directly and rolled back."""

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.savepoint("receipt_billing")
		self.key = frappe.generate_hash(length=8)
		self.line = f"TEST-LINE-{self.key}"
		frappe.get_doc(
			doctype="Purchase Receipt Item", name=self.line, parent=f"TEST-GRN-{self.key}", parenttype="Purchase Receipt",
			parentfield="items", item_code="TEST <b>DRUM</b>", qty=4, uom="Nos", docstatus=1,
		).db_insert()

	def tearDown(self):
		frappe.db.rollback(save_point="receipt_billing")

	def invoice(self, qty, docstatus=1, is_return=0):
		name = f"TEST-PI-{frappe.generate_hash(length=8)}"
		frappe.get_doc(doctype="Purchase Invoice", name=name, docstatus=docstatus, is_return=is_return, posting_date="2026-12-01").db_insert()
		frappe.get_doc(
			doctype="Purchase Invoice Item", name=frappe.generate_hash(length=10), parent=name, parenttype="Purchase Invoice",
			parentfield="items", pr_detail=self.line, qty=qty, docstatus=docstatus,
		).db_insert()
		return name

	def submit(self, *quantities, is_return=0, name="NEW"):
		billing.before_submit(
			frappe._dict(name=name, is_return=is_return, items=[frappe._dict(pr_detail=self.line, qty=q) for q in quantities])
		)

	def assertBlocked(self, *quantities, **kwargs):
		with self.assertRaises(frappe.ValidationError) as stopped:
			self.submit(*quantities, **kwargs)
		return str(stopped.exception)

	def test_first_invoice(self):
		self.submit(4)
		self.assertBlocked(5)

	def test_second_full_invoice_is_blocked_and_names_the_first(self):
		first = self.invoice(4)
		text = self.assertBlocked(4)
		self.assertIn(first, text)
		self.assertIn(f"TEST-GRN-{self.key}", text)
		self.assertNotIn("<b>DRUM</b>", text)

	def test_part_invoices(self):
		self.invoice(2)
		self.submit(2)
		self.assertBlocked(2.5)

	def test_same_line_twice_in_one_invoice(self):
		self.submit(2, 2)
		self.assertBlocked(3, 2)

	def test_drafts_and_cancelled_invoices_do_not_count(self):
		self.invoice(4, docstatus=0)
		self.invoice(4, docstatus=2)
		self.submit(4)

	def test_the_invoice_itself_does_not_count(self):
		self.submit(4, name=self.invoice(4))

	def test_debit_note(self):
		self.invoice(4)
		self.submit(-4, is_return=1)
		self.invoice(-4, is_return=1)
		self.submit(4)

	def test_rows_without_a_receipt(self):
		billing.before_submit(frappe._dict(name="NEW", is_return=0, items=[frappe._dict(item_code="X", qty=9)]))

	def test_form_gets_the_reason(self):
		rows = [{"pr_detail": self.line, "qty": 4}]
		self.assertIsNone(billing.check(rows, "NEW"))
		first = self.invoice(4)
		self.assertIn(first, billing.check(frappe.as_json(rows), "NEW"))

	def test_hook_is_connected(self):
		hooks = frappe.get_doc_hooks().get("Purchase Invoice", {}).get("before_submit", [])
		self.assertIn("construction_management.api.receipt_billing_check.before_submit", hooks)
