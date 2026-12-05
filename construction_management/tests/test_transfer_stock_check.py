# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from construction_management.api.controlled_procurement import _validate_transfer_stock

POSITION = "construction_management.api.controlled_procurement._transfer_stock_position"
SITE = "1149-Site - MRG"


def _transfer(*rows, posting_date="2026-12-01"):
	items = [
		frappe._dict(item_code=code, item_name=code, s_warehouse=SITE, t_warehouse="Stores - MRG", qty=qty, transfer_qty=qty, conversion_factor=1)
		for code, qty in rows
	]
	return frappe._dict(name="MAT-STE-TEST", posting_date=posting_date, posting_time="14:24:02", items=items)


def _later(qty_after, voucher="MAT-STE-LATER", posting_date="2026-12-03"):
	return frappe._dict(posting_date=posting_date, voucher_type="Stock Entry", voucher_no=voucher, qty_after_transaction=qty_after)


class TestTransferStockCheck(IntegrationTestCase):
	def test_enough_stock_passes(self):
		with patch(POSITION, return_value=(10.0, None)):
			_validate_transfer_stock(_transfer(("PRIMER", 3)))

	def test_zero_stock_at_site_is_refused(self):
		with patch(POSITION, return_value=(0.0, None)):
			with self.assertRaises(frappe.ValidationError) as ctx:
				_validate_transfer_stock(_transfer(("PRIMER", 1)))
		self.assertIn("PRIMER", str(ctx.exception))

	def test_backdated_transfer_that_makes_later_balance_negative_is_refused(self):
		with patch(POSITION, return_value=(10.0, _later(2.0))):
			with self.assertRaises(frappe.ValidationError) as ctx:
				_validate_transfer_stock(_transfer(("BOARD", 5)))
		self.assertIn("MAT-STE-LATER", str(ctx.exception))

	def test_backdated_transfer_within_later_balance_passes(self):
		with patch(POSITION, return_value=(10.0, _later(5.0))):
			_validate_transfer_stock(_transfer(("BOARD", 5)))

	def test_lines_of_the_same_item_are_added_together(self):
		with patch(POSITION, return_value=(4.0, None)):
			with self.assertRaises(frappe.ValidationError):
				_validate_transfer_stock(_transfer(("PAIL", 3), ("PAIL", 2)))

	def test_only_the_short_line_is_reported(self):
		def position(item_code, *_):
			return (0.0, None) if item_code == "PRIMER" else (50.0, None)

		with patch(POSITION, side_effect=position):
			with self.assertRaises(frappe.ValidationError) as ctx:
				_validate_transfer_stock(_transfer(("PRIMER", 1), ("BOARD", 38)))
		self.assertIn("PRIMER", str(ctx.exception))
		self.assertNotIn("BOARD", str(ctx.exception))
