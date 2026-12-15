# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.api.dpr_utils import fold_ledger_qty, sync_ledger_qty


class TestDprLedgerQty(UnitTestCase):
	def test_reconciliation_to_zero_removes_earlier_receipts(self):
		rows = [
			frappe._dict(voucher_type="Purchase Receipt", actual_qty=6, qty_after_transaction=6, is_adjustment_entry=0),
			frappe._dict(
				voucher_type="Stock Reconciliation", actual_qty=0, qty_after_transaction=0, is_adjustment_entry=0
			),
		]

		self.assertEqual(fold_ledger_qty(rows), 0)
		self.assertEqual(rows[1].balance, 0)

	def test_adjustment_reconciliation_adds_actual_qty(self):
		rows = [
			frappe._dict(voucher_type="Purchase Receipt", actual_qty=6, qty_after_transaction=6, is_adjustment_entry=0),
			frappe._dict(
				voucher_type="Stock Reconciliation", actual_qty=-2, qty_after_transaction=9, is_adjustment_entry=1
			),
		]

		self.assertEqual(fold_ledger_qty(rows), 4)

	@patch("construction_management.api.dpr_utils.frappe.db.set_value")
	@patch("construction_management.api.dpr_utils.frappe.db.get_value")
	@patch("construction_management.api.dpr_utils.frappe.db.sql")
	def test_sync_rewrites_stale_qty_and_bin(self, sql, get_value, set_value):
		sql.return_value = [
			frappe._dict(
				name="SLE-RECO",
				item_code="ITEM-1",
				voucher_type="Stock Reconciliation",
				actual_qty=0,
				qty_after_transaction=0,
				is_adjustment_entry=0,
			),
			frappe._dict(
				name="SLE-ISSUE",
				item_code="ITEM-1",
				voucher_type="Stock Entry",
				actual_qty=-1,
				qty_after_transaction=5,
				is_adjustment_entry=0,
			),
		]
		get_value.return_value = frappe._dict(name="BIN-1", actual_qty=5)

		balance = sync_ledger_qty("ITEM-1", "Site - MRG")

		self.assertEqual(balance, -1)
		set_value.assert_any_call(
			"Stock Ledger Entry", "SLE-ISSUE", "qty_after_transaction", -1, update_modified=False
		)
		set_value.assert_any_call("Bin", "BIN-1", "actual_qty", -1, update_modified=False)
