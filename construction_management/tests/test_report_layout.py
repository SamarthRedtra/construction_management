# Copyright (c) 2026, Construction Management
# License: MIT

import json
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.overrides import report_layout as rl


def cols(*names):
	return [{"fieldname": name, "label": name, "width": 100} for name in names]


def names(columns, shown=True):
	return [c["fieldname"] for c in columns if bool(c.get("hidden")) != shown]


class TestReportLayout(UnitTestCase):
	def test_order_width_and_hidden(self):
		layout = {"columns": [{"fieldname": "c", "width": 250}, {"fieldname": "a"}], "hidden": ["b"]}
		result = rl.arrange(cols("a", "b", "c"), layout)
		self.assertEqual(names(result), ["c", "a"])
		self.assertEqual(names(result, shown=False), ["b"])
		self.assertEqual([c["width"] for c in result[:2]], [250, 100])

	def test_new_column_is_shown_after_its_neighbour(self):
		layout = {"columns": cols("c", "a"), "hidden": ["b"]}
		self.assertEqual(names(rl.arrange(cols("a", "remarks", "b", "c", "last"), layout)), ["c", "last", "a", "remarks"])

	def test_total_row_moves_with_the_columns(self):
		def standard(*args):
			return {"columns": [*cols("date", "debit", "credit"), *cols("bill_no", "bill_no")],
				"result": [{"date": "d", "debit": 5, "credit": 3}, ["", 5, 3, "", ""]]}

		layout = {"columns": cols("credit", "bill_no", "debit"), "hidden": ["date"]}
		with patch.object(rl, "_layout_for", return_value=layout), patch.object(rl, "_generate_report_result", side_effect=standard):
			result = rl.generate_report_result(frappe._dict(name="General Ledger"))
		self.assertEqual([c["fieldname"] for c in result["columns"]], ["credit", "bill_no", "debit", "date"])
		self.assertEqual(result["result"][1], [3, "", 5, ""])

	def test_column_no_longer_in_report(self):
		self.assertEqual(names(rl.arrange(cols("a"), {"columns": cols("gone", "a")})), ["a"])
		self.assertEqual(names(rl.arrange(cols("a"), {"columns": cols("gone")})), ["a"])

	def test_only_report_page_uses_the_layout(self):
		report = frappe._dict(name="General Ledger")
		with patch.object(rl, "get_saved_layout", return_value={"columns": cols("a")}):
			for cmd, expected in ((rl.PAGE_CALLS[0], True), (rl.PAGE_CALLS[1], True), ("other", False), (None, False)):
				with patch.object(frappe.local, "form_dict", frappe._dict(cmd=cmd)):
					self.assertEqual(bool(rl._layout_for(report)), expected)
			with patch.object(frappe.local, "form_dict", frappe._dict(cmd=rl.PAGE_CALLS[0])):
				self.assertIsNone(rl._layout_for(frappe._dict(name="Trial Balance")))
				self.assertIsNone(rl._layout_for(frappe._dict(name="General Ledger", custom_report="SOA")))

	def test_unreadable_layout_opens_the_standard_report(self):
		with (
			patch.object(frappe.local, "form_dict", frappe._dict(cmd=rl.PAGE_CALLS[0])),
			patch.object(rl, "get_saved_layout", side_effect=json.JSONDecodeError("x", "", 0)),
			patch.object(frappe, "log_error") as log_error,
		):
			self.assertIsNone(rl._layout_for(frappe._dict(name="General Ledger")))
		log_error.assert_called_once()

	def test_clean_keeps_only_what_is_needed(self):
		column = {"fieldname": "x", "label": "X", "width": 99999, "junk": 1, "doctype": "Journal Entry",
			"link_field": {"fieldname": "voucher_no", "names": ["JV-1"]}}
		self.assertEqual(rl._clean(column), {"fieldname": "x", "label": "X", "width": 1000,
			"doctype": "Journal Entry", "link_field": {"fieldname": "voucher_no"}})

	def test_other_reports_are_refused(self):
		self.assertRaises(frappe.ValidationError, rl.save_layout, "Trial Balance", "[]")
