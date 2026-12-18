# Copyright (c) 2026, Construction Management
# License: MIT

"""Release purchase orders and catalog requests that were waiting on Accounts or the CEO."""

import frappe

from construction_management.api.controlled_procurement import _apply_catalog_request_now
from construction_management.patches.approve_pending_catalog_prices import _approve_pending_orders


def execute():
	prices = _approve_pending_orders()
	submitted, reopened = _release_manual_lpos()
	catalogs = _release_catalog_requests()
	print(
		f"Released {prices} purchase-order price proposals, submitted {submitted} Manual LPOs, "
		f"reopened {reopened} Manual LPOs, and applied {catalogs} catalog requests."
	)


def _release_manual_lpos():
	submitted = 0
	reopened = 0
	names = frappe.get_all(
		"Purchase Order",
		filters={
			"docstatus": 0,
			"controlled_procurement": 1,
			"custom_lpo_type": "Manual",
			"custom_lpo_approval_status": ["in", ["Pending Accounts", "Pending CEO", "Approved", "Needs Correction"]],
		},
		pluck="name",
	)
	for name in names:
		doc = frappe.get_doc("Purchase Order", name)
		if doc.docstatus != 0:
			continue
		if doc.custom_lpo_approval_status == "Needs Correction":
			_set_lpo_status(doc, "Draft")
			reopened += 1
			continue
		if doc.custom_lpo_approval_status != "Approved":
			_set_lpo_status(doc, "Approved")
		try:
			doc.reload()
			doc.flags.controlled_procurement_api = True
			doc.flags.lpo_workflow_transition = True
			doc.flags.ignore_permissions = True
			doc.submit()
			submitted += 1
		except Exception:
			frappe.log_error(title=f"Manual LPO {name} was not submitted")
	for name in frappe.get_all(
		"Purchase Order",
		filters={
			"docstatus": 1,
			"custom_lpo_type": "Manual",
			"custom_lpo_approval_status": ["in", ["Pending Accounts", "Pending CEO"]],
		},
		pluck="name",
	):
		frappe.db.set_value("Purchase Order", name, "custom_lpo_approval_status", "Approved", update_modified=False)
	return submitted, reopened


def _set_lpo_status(doc, status):
	doc.custom_lpo_approval_status = status
	doc.flags.controlled_procurement_api = True
	doc.flags.lpo_workflow_transition = True
	doc.flags.ignore_permissions = True
	doc.save(ignore_permissions=True)


def _release_catalog_requests():
	applied = 0
	names = frappe.get_all(
		"Controlled Catalog Request",
		filters={"status": ["in", ["Pending Accounts", "Pending CEO"]]},
		pluck="name",
	)
	for name in names:
		doc = frappe.get_doc("Controlled Catalog Request", name)
		if doc.status not in {"Pending Accounts", "Pending CEO"}:
			continue
		try:
			if _apply_catalog_request_now(doc) == "Approved":
				applied += 1
		except Exception:
			frappe.log_error(title=f"Catalog request {name} was not applied")
	return applied
