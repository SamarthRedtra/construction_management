# Copyright (c) 2024, Construction Management
# License: MIT

from erpnext.stock.doctype.stock_reconciliation.stock_reconciliation import StockReconciliation

from construction_management.overrides.stock_reconciliation import (
	resolve_stock_reconciliation_item_project,
)


class StockReconciliationOverride(StockReconciliation):
	def get_sle_for_items(self, row, serial_nos=None, current_bundle=True):
		data = super().get_sle_for_items(row, serial_nos=serial_nos, current_bundle=current_bundle)
		data.project = row.get("project") or resolve_stock_reconciliation_item_project(self, row)
		return data