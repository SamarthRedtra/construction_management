# Copyright (c) 2024, Construction Management
# License: MIT

from construction_management.api.purchase_receipt_utils import get_warehouse_project


def resolve_stock_reconciliation_item_project(doc, row):
	"""Resolve project for a line: keep an explicit row value; else warehouse link."""
	if row.get("project"):
		return row.get("project")
	if row.get("warehouse"):
		return get_warehouse_project(row.warehouse, company=doc.company)
	return None


def ensure_item_projects(doc, method=None):
	"""Back-fill line project from warehouse when blank (autofill only; not mandatory)."""
	for row in doc.get("items") or []:
		if row.get("project"):
			continue
		project = resolve_stock_reconciliation_item_project(doc, row)
		if project:
			row.project = project