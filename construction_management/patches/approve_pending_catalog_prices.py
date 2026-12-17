# Copyright (c) 2026, Construction Management
# License: MIT

"""Approve catalog price requests that were waiting for the CEO.

The buying rate is written when the live Item Price is still the one on the
request. A price that moved in the meantime stays Needs Correction.
"""

import json

import frappe
from frappe.utils import cint, flt

from construction_management.api import po_price_approvals as approvals
from construction_management.api.controlled_price_requests import _approve


COMMENT = "Approved when catalog price approval was removed."


def execute():
	standalone = _approve_standalone_requests()
	orders = _approve_pending_orders()
	print(f"Approved {standalone} catalog price requests and {orders} purchase-order price proposals.")


def _approve_standalone_requests():
	names = frappe.get_all(
		"Controlled Buying Price Request",
		filters={"status": "Pending CEO", "purchase_order": ["is", "not set"]},
		pluck="name",
	)
	approved = 0
	for name in names:
		doc = frappe.get_doc("Controlled Buying Price Request", name)
		if doc.purchase_order or doc.status != "Pending CEO":
			continue
		_approve(doc, COMMENT)
		if doc.status == "Approved":
			approved += 1
	return approved


def _approve_pending_orders():
	names = frappe.get_all(
		"Purchase Order",
		filters={"custom_po_price_status": ["in", ["Pending CEO", "Pending Accounts"]]},
		pluck="name",
	)
	approved = 0
	for name in names:
		if _approve_order(name) == "Approved":
			approved += 1
	return approved


def _approve_order(name):
	doc = frappe.get_doc("Purchase Order", name)
	if doc.get("custom_po_price_status") not in {"Pending CEO", "Pending Accounts"}:
		return doc.get("custom_po_price_status")
	proposal = json.loads(doc.get("custom_po_price_proposal") or "{}")
	if _catalog_requests_blocked(proposal):
		_set_price_status(doc, "Needs Correction", "A buying price changed before this proposal could be applied.")
		return "Needs Correction"
	try:
		_write_order_rates(doc, proposal)
	except Exception:
		frappe.log_error(title=f"Could not apply pending price proposal {name}")
		_set_price_status(doc, "Needs Correction", "The proposed buying rate could not be saved on the order.")
		return "Needs Correction"
	_set_price_status(doc, "Approved", COMMENT)
	_submit_if_requested(doc, proposal)
	return "Approved"


def _catalog_requests_blocked(proposal):
	blocked = False
	for request_name in proposal.get("requests") or []:
		request = frappe.get_doc("Controlled Buying Price Request", request_name)
		if request.status == "Pending CEO":
			_approve(request, COMMENT)
		if request.status != "Approved":
			blocked = True
	return blocked


def _write_order_rates(doc, proposal):
	frappe.flags.controlled_po_price_apply = True
	try:
		if proposal.get("submitted_items") is not None:
			from construction_management.api.controlled_procurement import _erpnext_update_child_qty_rate

			_erpnext_update_child_qty_rate()(
				"Purchase Order", json.dumps(proposal["submitted_items"]), doc.name,
			)
			return
		doc.reload()
		changed = False
		for change in proposal.get("changes") or []:
			index = change.get("index")
			if index is None or index >= len(doc.items) or doc.items[index].item_code != change.get("item_code"):
				continue
			if flt(doc.items[index].rate) == flt(change.get("rate")):
				continue
			doc.items[index].rate = flt(change.get("rate"))
			changed = True
		if not changed:
			return
		doc.flags.controlled_procurement_api = True
		doc.flags.lpo_workflow_transition = True
		doc.save(ignore_permissions=True)
	finally:
		frappe.flags.controlled_po_price_apply = False


def _set_price_status(doc, status, comment):
	frappe.db.set_value("Purchase Order", doc.name, {
		"custom_po_price_status": status,
		"custom_po_price_history": approvals._history(doc, status, comment),
		"custom_po_price_proposal": None,
	}, update_modified=False)


def _submit_if_requested(doc, proposal):
	if not proposal.get("submit_on_approval") or cint(doc.docstatus) != 0:
		return
	try:
		doc.reload()
		doc.flags.controlled_procurement_api = True
		doc.flags.ignore_permissions = True
		doc.submit()
	except Exception:
		frappe.log_error(title=f"Price approved but {doc.name} was not submitted")
