"""Catalog buying rates are saved immediately. Consumable and Service rates on a Standard or Open order still wait for one CEO decision."""

from __future__ import annotations

import json
import math

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from construction_management.api import controlled_price_requests as prices


def _procurement():
	from construction_management.api import controlled_procurement
	return controlled_procurement


def _lines(data):
	return frappe.parse_json(data) if isinstance(data, str) else data


def _rate(value):
	rate = flt(value)
	if not math.isfinite(rate) or rate <= 0:
		frappe.throw(_("Every controlled Purchase Order item must have a rate greater than zero."))
	return rate


def _current(item_code, supplier, company, date):
	api = _procurement()
	# Consumable/Service can be ordered from any supplier.
	if not api._item_has_supplier(item_code, supplier) and not api._allows_unlinked_supplier(item_code):
		frappe.throw(_("Supplier {0} must be linked to catalog item {1} before ordering it.").format(supplier, item_code))
	return api.get_catalog_buying_price(item_code, supplier, company, str(date))


PO_ONLY_ITEM_TYPES = {"Consumable", "Service"}
PO_ONLY_LPO_TYPES = {"Standard", "Open"}
RATE_EPS = 1e-6


def requires_ceo_price_approval(active_rate, proposed) -> bool:
	"""CEO is required for first-time catalog prices and for increases; decreases skip CEO."""
	if active_rate is None:
		return True
	return flt(proposed) > flt(active_rate) + RATE_EPS


def _po_only(item_code, kind) -> bool:
	"""Consumable/Service rates on Standard/Open LPOs are approved for the PO only, never the catalog."""
	return kind in PO_ONLY_LPO_TYPES and frappe.db.get_value("Item", item_code, "controlled_item_type") in PO_ONLY_ITEM_TYPES


def _kind(lpo_type=None, previous=None):
	if lpo_type:
		return lpo_type
	if previous is not None:
		from construction_management.api.lpo_workflow import lpo_type as doc_lpo_type
		return doc_lpo_type(previous)
	return "Standard"


def prepare_rates(company, supplier, date, rows, previous=None, defer_po_only=False, lpo_type=None):
	"""Return Consumable/Service rate changes that still wait for CEO approval.

	Catalog rates are written on save. With ``defer_po_only`` those PO-only lines are
	skipped here and checked on submit instead.
	"""
	kind = _kind(lpo_type, previous)
	old_rows = list(previous.items) if previous else []
	changes = []
	for index, row in enumerate(rows):
		code = row.get("item_code")
		proposed = _rate(row.get("rate"))
		po_only = _po_only(code, kind)
		if defer_po_only and po_only:
			continue
		old = None
		if previous and previous.supplier == supplier:
			old = next((item for item in old_rows if item.name == row.get("docname") and item.item_code == code), None)
		if old and flt(old.rate) == proposed:
			continue  # Historical rates do not become new price requests.
		active = _current(code, supplier, company, date)
		active_rate = flt(active.get("rate")) if active.get("rate") is not None else None
		if not old and active_rate == proposed:
			continue
		if not old and not cint(row.get("rate_edited")) and proposed != active_rate:
			frappe.throw(_("The buying price for {0} changed while editing. Refresh the item price before saving.").format(code))
		if old and not cint(row.get("rate_edited")) and proposed != active_rate:
			frappe.throw(_("The buying price for {0} changed while editing. Refresh the item price before saving.").format(code))
		if active_rate is not None and not requires_ceo_price_approval(active_rate, proposed):
			continue  # Decreases and at-catalog rates do not need CEO approval.
		reason = (row.get("price_change_reason") or "").strip()
		if not reason and active_rate is None:
			reason = _("No catalog price for supplier {0}").format(supplier)
		if not reason:
			frappe.throw(_("Enter a reason for the changed buying rate of {0}.").format(code))
		price_list = active.get("price_list") or frappe.db.get_value("Supplier", supplier, "default_price_list") or "Standard Buying"
		list_info = frappe.db.get_value("Price List", price_list, ["buying", "enabled", "currency"], as_dict=True)
		if not list_info or not cint(list_info.buying) or not cint(list_info.enabled) or list_info.currency != frappe.get_cached_value("Company", company, "default_currency"):
			frappe.throw(_("Select an enabled buying Price List in the company currency before requesting this rate."))
		if not po_only:
			continue  # Catalog Item Price is written on save, including a first price or an increase.
		changes.append({"index": index, "item_code": code, "rate": proposed, "reason": reason, "po_only": po_only,
			"price_list": price_list, "old_po_rate": flt(old.rate) if old else active_rate,
			"old_active_rate": active_rate, "old_active_supplier": active.get("supplier") or "",
			"old_active_item_price": active.get("item_price") or ""})
	return changes


def _catalog_decrease_candidate(company, supplier, date, row, kind, previous=None, defer_po_only=False):
	"""Return a catalog rate to write now. PO-only rates stay on the order."""
	code = row.get("item_code")
	if not code:
		return None
	proposed = _rate(row.get("rate"))
	if defer_po_only and _po_only(code, kind):
		return None
	old = None
	if previous and getattr(previous, "supplier", None) == supplier:
		old_rows = list(previous.items) if previous else []
		old = next((item for item in old_rows if item.name == row.get("docname") and item.item_code == code), None)
	if old and flt(old.rate) == proposed:
		return None
	if _po_only(code, kind):
		return None
	active = _current(code, supplier, company, date)
	active_rate = flt(active.get("rate")) if active.get("rate") is not None else None
	if active_rate is not None and abs(flt(proposed) - active_rate) <= RATE_EPS:
		return None
	if not old and not cint(row.get("rate_edited")) and proposed != active_rate:
		return None
	if old and not cint(row.get("rate_edited")) and proposed != active_rate:
		return None
	price_list = active.get("price_list") or frappe.db.get_value("Supplier", supplier, "default_price_list") or "Standard Buying"
	return {
		"item_code": code,
		"rate": proposed,
		"price_list": price_list,
		"uom": frappe.db.get_value("Item", code, "stock_uom"),
	}


def apply_catalog_decreases_from_rows(po, company, supplier, date, rows, lpo_type=None, previous=None, defer_po_only=False):
	"""Write catalog Item Prices for an intentional rate change, including an increase or a first price."""
	kind = _kind(lpo_type, previous)
	source = f"po-catalog:{po.name}"
	seen = set()
	for row in rows:
		spec = _catalog_decrease_candidate(company, supplier, date, row, kind, previous=previous, defer_po_only=defer_po_only)
		if not spec:
			continue
		key = (spec["item_code"], spec["price_list"], spec["uom"] or "")
		if key in seen:
			continue
		seen.add(key)
		frappe.db.sql("select name from `tabItem` where name = %s for update", spec["item_code"])
		current = prices._price(spec["item_code"], supplier, spec["price_list"], spec["uom"])
		if current and abs(flt(current.price_list_rate) - flt(spec["rate"])) <= RATE_EPS:
			continue
		with prices.approved_price_write(source):
			if current:
				price = frappe.get_doc("Item Price", current.name)
				price.price_list_rate = spec["rate"]
				price.save(ignore_permissions=True)
			else:
				price = frappe.get_doc({
					"doctype": "Item Price",
					"item_code": spec["item_code"],
					"supplier": supplier or None,
					"price_list": spec["price_list"],
					"uom": spec["uom"],
					"buying": 1,
					"price_list_rate": spec["rate"],
				})
				price.insert(ignore_permissions=True)


def _approved_lines(doc) -> set[tuple]:
	"""(index, item_code, rate) lines approved in the latest CEO decision on this PO."""
	history = json.loads(doc.get("custom_po_price_history") or "[]")
	approved = next((entry for entry in reversed(history) if entry.get("action") == "Approved"), None)
	if not approved:
		return set()
	return {(change.get("index"), change.get("item_code"), flt(change.get("rate"))) for change in approved.get("changes") or []}


def _last_approved_price_event(doc) -> dict | None:
	history = json.loads(doc.get("custom_po_price_history") or "[]")
	return next((entry for entry in reversed(history) if entry.get("action") == "Approved"), None)


def explain_po_price_submit_guidance(doc) -> dict:
	"""Human-readable blockers for draft controlled PO submit (Procurement UI)."""
	from construction_management.api.lpo_workflow import lpo_type

	status = doc.get("custom_po_price_status") or ""
	base = {
		"blocked": False,
		"submit_action": "submit",
		"title": "",
		"message": "",
		"price_status": status,
		"pending_lines": [],
		"last_approved_at": "",
		"last_approved_by": "",
	}
	if not cint(doc.get("controlled_procurement")) or cint(doc.docstatus) != 0:
		return base

	kind = lpo_type(doc)
	if kind == "Manual":
		approval = doc.get("custom_lpo_approval_status") or "Draft"
		if approval in {"Pending Accounts", "Pending CEO"}:
			return {
				**base,
				"blocked": True,
				"submit_action": "wait_manual_lpo",
				"title": "Manual LPO approval in progress",
				"message": _(
					"This Manual LPO must complete Accounts and CEO approval on this page before it can be submitted."
				),
			}
		if approval != "Approved":
			return {
				**base,
				"blocked": True,
				"submit_action": "request_manual_lpo",
				"title": "Manual LPO approval required",
				"message": _(
					"Use Request approval on this page. Accounts and CEO must approve before this order is submitted."
				),
			}
		if status in {"Pending Accounts", "Pending CEO"}:
			return {
				**base,
				"blocked": True,
				"submit_action": "wait_approval",
				"title": "Buying-rate approval in progress",
				"message": _(
					"CEO price approval is still open for this Manual LPO. Complete it before submission."
				),
				"price_status": status,
			}

	if status in {"Pending Accounts", "Pending CEO"}:
		return {
			**base,
			"blocked": True,
			"submit_action": "wait_approval",
			"title": _("CEO price approval in progress"),
			"message": _(
				"This order is waiting for CEO approval of the buying rates. "
				"It submits automatically once approved. Track it under Catalog → Price requests."
			),
			"price_status": status,
		}

	if kind not in PO_ONLY_LPO_TYPES:
		if status == "Needs Correction":
			return {
				**base,
				"blocked": True,
				"submit_action": "edit_and_save",
				"title": _("Price approval needs correction"),
				"message": _(
					"The last price proposal was marked Needs Correction. Edit the order in Procurement, save, and submit again."
				),
				"price_status": status,
			}
		return base

	approved_event = _last_approved_price_event(doc)
	approved_changes = list(approved_event.get("changes") or []) if approved_event else []
	approved_keys = _approved_lines(doc)
	pending_lines = []
	for index, item in enumerate(doc.get("items") or []):
		if not _po_only(item.item_code, kind):
			continue
		if (index, item.item_code, flt(item.rate)) in approved_keys:
			continue
		try:
			catalog = _current(item.item_code, doc.supplier, doc.company, doc.transaction_date)
			catalog_rate = flt(catalog.get("rate")) if catalog.get("rate") is not None else None
		except frappe.ValidationError:
			catalog_rate = None
		if catalog_rate is not None and not requires_ceo_price_approval(catalog_rate, flt(item.rate)):
			continue  # At or below catalog: no CEO for PO-only decreases.
		item_approved_rates = [
			flt(change.get("rate"))
			for change in approved_changes
			if change.get("item_code") == item.item_code
		]
		if item_approved_rates and flt(item.rate) in item_approved_rates:
			detail = _(
				"This rate was CEO-approved earlier, but the line order changed (for example a new line was added above). "
				"Submit again from Procurement to send it for CEO approval."
			)
			issue = "line_reordered"
		elif item_approved_rates:
			detail = _("Last CEO-approved rate for this item was {0}; current rate is {1}.").format(
				item_approved_rates[-1], flt(item.rate)
			)
			issue = "rate_changed"
		else:
			detail = _(
				"Consumable/Service rate on this PO needs CEO approval. The catalog buying price stays unchanged (PO-only)."
			)
			issue = "new_or_unapproved"
		pending_lines.append(
			{
				"line_no": index + 1,
				"item_code": item.item_code,
				"description": (item.description or item.item_name or item.item_code or "")[:200],
				"rate": flt(item.rate),
				"issue": issue,
				"detail": detail,
				# With no catalog price, prepare_rates() fills the reason itself
				# ("No catalog price for supplier …"), so only real increases need a typed reason.
				"needs_price_change_reason": catalog_rate is not None
				and not (item.get("custom_price_change_reason") or "").strip(),
			}
		)

	if not pending_lines:
		return base

	needs_reason = any(row.get("needs_price_change_reason") for row in pending_lines)
	ready_to_stage = False
	if not needs_reason:
		try:
			ready_to_stage = bool(pending_po_only_changes(doc))
		except (frappe.ValidationError, IndexError, KeyError):
			ready_to_stage = False

	if needs_reason:
		submit_action = "add_reasons"
		title = _("Price change reasons required")
		message = _(
			"Each line below needs a price change reason. Open Edit draft, add the reason on the rate field, save, then click Submit here (not ERPNext Desk)."
		)
	elif ready_to_stage:
		submit_action = "send_for_ceo"
		title = _("CEO approval required before submit")
		message = _(
			"Click Submit on this Procurement page to send the highlighted rates to the CEO (Catalog → Price requests). "
			"The purchase order submits automatically after CEO approval."
		)
	else:
		submit_action = "fix_rates"
		title = _("Buying rates need attention")
		message = _(
			"Update the highlighted lines so each rate matches the supplier catalog or includes a valid change reason, then save and submit from Procurement."
		)

	if status == "Needs Correction":
		message = _("The previous price decision is no longer valid. {0}").format(message)

	return {
		"blocked": True,
		"submit_action": submit_action,
		"title": title,
		"message": message,
		"price_status": status,
		"pending_lines": pending_lines,
		"last_approved_at": (approved_event or {}).get("at") or "",
		"last_approved_by": (approved_event or {}).get("by") or "",
	}


def pending_po_only_changes(doc) -> list[dict]:
	"""Consumable/Service lines whose rate differs from the catalog and has not been approved yet."""
	from construction_management.api.lpo_workflow import lpo_type

	kind = lpo_type(doc)
	if not cint(doc.get("controlled_procurement")) or kind not in PO_ONLY_LPO_TYPES:
		return []
	approved = _approved_lines(doc)
	rows = []
	for index, item in enumerate(doc.get("items") or []):
		if not _po_only(item.item_code, kind) or (index, item.item_code, flt(item.rate)) in approved:
			continue
		rows.append((index, {"item_code": item.item_code, "rate": item.rate, "rate_edited": 1,
			"price_change_reason": item.get("custom_price_change_reason") or ""}))
	if not rows:
		return []
	changes = prepare_rates(doc.company, doc.supplier, doc.transaction_date, [row for _, row in rows], lpo_type=kind)
	for change in changes:
		change["index"] = rows[change["index"]][0]
	return changes


def before_print_purchase_order(doc, method=None, *args, **kwargs):
	if not cint(doc.get("controlled_procurement")):
		return
	if doc.docstatus == 0 or doc.get("custom_po_price_status") in {"Pending Accounts", "Pending CEO"}:
		frappe.throw(_("Purchase Order {0} can be printed after it is approved and submitted.").format(doc.name), frappe.PermissionError)


def validate_purchase_order(doc, method=None):
	if not cint(doc.get("controlled_procurement")):
		return
	if getattr(frappe.flags, "controlled_po_price_apply", False):
		return
	# Always block submit while a price proposal is pending (API flag skips draft save checks).
	if getattr(doc, "_action", None) == "submit" and doc.get("custom_po_price_status") in {"Pending Accounts", "Pending CEO"}:
		frappe.throw(_("This Purchase Order is pending CEO price approval and cannot be submitted."), frappe.PermissionError)
	if getattr(doc.flags, "controlled_procurement_api", False):
		return  # Workspace endpoints supersede and stage proposals atomically.
	previous = doc.get_doc_before_save() if not doc.is_new() else None
	if previous and previous.get("custom_po_price_status") in {"Pending Accounts", "Pending CEO"} and not getattr(doc.flags, "lpo_workflow_transition", False):
		frappe.throw(_("This Purchase Order is locked pending CEO price approval."), frappe.PermissionError)
	for index, row in enumerate(doc.items):
		if flt(row.rate) <= 0:
			frappe.throw(_("Controlled Purchase Order rates must be positive. Use Procurement to request a new buying price."))
		old = previous.items[index] if previous and index < len(previous.items) else None
		if old and old.name == row.name and flt(old.rate) == flt(row.rate):
			continue
		active = _current(row.item_code, doc.supplier, doc.company, doc.transaction_date)
		if active.get("rate") is None:
			frappe.throw(_("A changed controlled buying rate requires a CEO price proposal in Procurement."), frappe.PermissionError)
		catalog_rate = flt(active.get("rate"))
		if catalog_rate == flt(row.rate):
			continue
		if flt(row.rate) < catalog_rate - RATE_EPS:
			continue
		frappe.throw(_("A changed controlled buying rate requires a CEO price proposal in Procurement."), frappe.PermissionError)


def before_submit_purchase_order(doc, method=None):
	if cint(doc.get("controlled_procurement")) and doc.get("custom_po_price_status") in {"Pending Accounts", "Pending CEO"}:
		frappe.throw(_("This Purchase Order is pending CEO price approval and cannot be submitted."), frappe.PermissionError)
	if cint(doc.get("controlled_procurement")) and any(flt(row.rate) <= 0 for row in doc.items):
		frappe.throw(_("Every controlled Purchase Order item needs a positive approved rate."))
	if pending_po_only_changes(doc):
		frappe.throw(_("Consumable/Service prices on this Purchase Order need CEO approval. Submit it from Procurement to send it for approval."), frappe.PermissionError)


def validate_purchase_order_item(doc, method=None):
	"""Cover ERPNext's direct submitted Update Items endpoint (it saves children first)."""
	if getattr(frappe.flags, "controlled_po_price_apply", False) or not doc.get("parent"):
		return
	if not frappe.db.exists("Purchase Order", doc.parent):
		return
	po = frappe.db.get_value("Purchase Order", doc.parent,
		["controlled_procurement", "company", "supplier", "transaction_date", "custom_po_price_status", "docstatus"], as_dict=True)
	if not po or not cint(po.controlled_procurement):
		return
	if po.docstatus != 1:
		return  # Draft parent validation handles rate changes; staged drafts may have a zero placeholder.
	if po.custom_po_price_status in {"Pending Accounts", "Pending CEO"}:
		frappe.throw(_("This Purchase Order is locked pending CEO price approval."), frappe.PermissionError)
	previous = doc.get_doc_before_save() if not doc.is_new() else None
	if previous and flt(previous.rate) == flt(doc.rate):
		return
	if flt(doc.rate) <= 0:
		frappe.throw(_("Controlled Purchase Order rates must be positive."))
	active = _current(doc.item_code, po.supplier, po.company, po.transaction_date)
	if active.get("rate") is None:
		frappe.throw(_("A changed controlled buying rate requires CEO approval through Procurement."), frappe.PermissionError)
	catalog_rate = flt(active.get("rate"))
	if catalog_rate == flt(doc.rate):
		return
	if flt(doc.rate) < catalog_rate - RATE_EPS:
		return
	frappe.throw(_("A changed controlled buying rate requires CEO approval through Procurement."), frappe.PermissionError)


def stage(doc, changes, submitted_items=None, submit_on_approval=False):
	if not changes:
		return None
	if doc.get("custom_po_price_status") in {"Pending Accounts", "Pending CEO"}:
		frappe.throw(_("This Purchase Order already has a pending price proposal."))
	identities = {}
	for change in changes:
		if change.get("po_only"):
			continue  # PO-only rates never become catalog price requests.
		identity = (change["item_code"], change["price_list"])
		if identity in identities and identities[identity]["rate"] != change["rate"]:
			frappe.throw(_("The same item and price list cannot have two proposed rates in one order."))
		identities[identity] = change
	requests = []
	for change in sorted(identities.values(), key=lambda row: (row["item_code"], row["price_list"])):
		frappe.db.sql("select name from `tabItem` where name = %s for update", change["item_code"])
		uom = frappe.db.get_value("Item", change["item_code"], "stock_uom")
		key = prices._identity(change["item_code"], doc.supplier, change["price_list"], uom)
		if frappe.db.exists("Controlled Buying Price Request", {"active_identity": key}):
			frappe.throw(_("A buying-price request is already pending for {0} and {1}.").format(change["item_code"], doc.supplier))
		current = prices._price(change["item_code"], doc.supplier, change["price_list"], uom)
		request = frappe.get_doc({
			"doctype": "Controlled Buying Price Request", "company": doc.company,
			"purchase_order": doc.name, "item_code": change["item_code"],
			"supplier": doc.supplier, "price_list": change["price_list"], "uom": uom,
			"currency": doc.currency, "target_item_price": current.name if current else "",
			"target_modified": current.modified if current else None,
			"old_rate": flt(current.price_list_rate) if current else 0,
			"proposed_rate": change["rate"], "reason": change["reason"],
			"requested_by": frappe.session.user, "requested_on": now_datetime(),
			"status": "Pending CEO", "active_identity": key, "notification_status": "Pending",
		})
		prices._save_request(request, insert=True)
		requests.append(request.name)
	proposal = {"requests": requests, "changes": changes, "submitted_items": submitted_items,
		"submit_on_approval": bool(submit_on_approval and doc.docstatus == 0), "po_modified": str(doc.modified), "requested_by": frappe.session.user, "requested_on": str(now_datetime())}
	status = "Pending Accounts" if doc.docstatus == 1 and doc.get("custom_lpo_type") == "Manual" else "Pending CEO"
	frappe.db.set_value("Purchase Order", doc.name, {
		"custom_po_price_status": status, "custom_po_price_proposal": json.dumps(proposal),
		"custom_po_price_notification": "Pending", "custom_po_price_notification_error": "",
		"custom_po_price_notified_users": "[]",
	}, update_modified=False)
	if prices.has_explicit_ceo_role() and doc.get("custom_lpo_type") != "Manual":
		approve_po_price(doc.name, "Approved on CEO creation")
		_enqueue_notice(doc.name)
	elif doc.get("custom_lpo_type") != "Manual":
		_enqueue_notice(doc.name)
	return proposal


def supersede(doc, comment: str = "Superseded by a newer Purchase Order edit.") -> None:
	"""Close the current proposal before the latest editable draft replaces it.

	The proposal and controlled price requests remain in their normal decision
	history; clearing ``active_identity`` makes the replacement request possible.
	"""
	if doc.get("custom_po_price_status") not in {"Pending Accounts", "Pending CEO"}:
		return
	proposal = json.loads(doc.get("custom_po_price_proposal") or "{}")
	for request_name in proposal.get("requests", []):
		request = frappe.get_doc("Controlled Buying Price Request", request_name)
		if request.status != "Pending CEO":
			continue
		request.status = "Rejected"
		request.active_identity = None
		request.decided_by = frappe.session.user
		request.decided_on = now_datetime()
		request.decision_comment = comment
		prices._save_request(request)
	frappe.db.set_value("Purchase Order", doc.name, {
		"custom_po_price_status": None,
		"custom_po_price_history": _history(doc, "Superseded", comment),
		"custom_po_price_proposal": None,
		"custom_po_price_notification": None,
		"custom_po_price_notification_error": "",
		"custom_po_price_notified_users": "[]",
	}, update_modified=False)


@frappe.whitelist(methods=["POST"])
def approve_accounts_po_price(name: str) -> dict:
	frappe.db.sql("select name from `tabPurchase Order` where name = %s for update", name)
	doc = frappe.get_doc("Purchase Order", name)
	prices._require_company(doc.company)
	if not any(frappe.db.exists("Has Role", {"parent": frappe.session.user, "parenttype": "User", "role": role})
		for role in ("Accounts User", "Accounts Manager")):
		frappe.throw(_("Only an assigned Accounts user can approve the first Manual LPO price stage."), frappe.PermissionError)
	if doc.docstatus != 1 or doc.get("custom_lpo_type") != "Manual" or doc.custom_po_price_status != "Pending Accounts":
		frappe.throw(_("This Manual LPO price proposal is not awaiting Accounts."))
	frappe.db.set_value("Purchase Order", name, {
		"custom_po_price_status": "Pending CEO",
		"custom_po_price_history": _history(doc, "Accounts approved"),
	}, update_modified=False)
	_enqueue_notice(name)
	return {"name": name, "status": "Pending CEO"}


def _enqueue_notice(name):
	frappe.db.after_commit.add(lambda: frappe.enqueue(
		"construction_management.api.po_price_approvals.deliver_po_price_notice", queue="short", name=name))


def _history(doc, action, comment=""):
	history = json.loads(doc.get("custom_po_price_history") or "[]")
	proposal = json.loads(doc.get("custom_po_price_proposal") or "{}")
	history.append({"action": action, "by": frappe.session.user, "at": str(now_datetime()),
		"comment": comment, "requested_by": proposal.get("requested_by"),
		"changes": proposal.get("changes", []), "requests": proposal.get("requests", [])})
	return json.dumps(history)


def _finish(doc, status, comment=""):
	proposal = json.loads(doc.get("custom_po_price_proposal") or "{}")
	frappe.db.set_value("Purchase Order", doc.name, {
		"custom_po_price_status": status, "custom_po_price_history": _history(doc, status, comment),
		"custom_po_price_proposal": None,
	}, update_modified=False)
	if status in {"Rejected", "Needs Correction"}:
		_restore_draft_po_rates(doc, proposal)
	for name in proposal.get("requests", []):
		request = frappe.get_doc("Controlled Buying Price Request", name)
		if request.status == "Pending CEO":
			request.status = status
			request.active_identity = None
			request.decided_by = frappe.session.user
			request.decided_on = now_datetime()
			request.decision_comment = comment
			prices._save_request(request)


def _restore_draft_po_rates(doc, proposal: dict) -> None:
	"""Put rejected / invalid proposals back to the prior PO rates on draft orders."""
	if cint(doc.docstatus) != 0:
		return
	changes = proposal.get("changes") or []
	if not changes:
		return
	po = frappe.get_doc("Purchase Order", doc.name)
	changed = False
	for change in changes:
		if change.get("po_only"):
			continue  # Leave the requester's rate on the draft so it can be adjusted and resubmitted.
		index = change.get("index")
		if index is None or index >= len(po.items):
			continue
		row = po.items[index]
		if row.item_code != change.get("item_code"):
			continue
		old_rate = change.get("old_po_rate")
		if old_rate is None or flt(row.rate) == flt(old_rate):
			continue
		row.rate = flt(old_rate)
		changed = True
	if not changed:
		return
	po.flags.controlled_procurement_api = True
	po.flags.lpo_workflow_transition = True
	po.save(ignore_permissions=True)


@frappe.whitelist(methods=["POST"])
def approve_po_price(name: str, comment: str = "") -> dict:
	frappe.db.sql("select name from `tabPurchase Order` where name = %s for update", name)
	doc = frappe.get_doc("Purchase Order", name)
	prices._require_company(doc.company)
	if not prices.has_explicit_ceo_role():
		frappe.throw(_("Only a user explicitly assigned the CEO role can approve PO buying-rate changes."), frappe.PermissionError)
	if doc.custom_po_price_status != "Pending CEO":
		frappe.throw(_("This Purchase Order has no pending price decision."))
	if doc.get("custom_lpo_type") == "Manual" and doc.docstatus == 0 and doc.get("custom_lpo_approval_status") != "Pending CEO":
		frappe.throw(_("Manual LPO price approval follows Accounts approval."))
	if doc.get("custom_lpo_type") == "Manual" and doc.docstatus == 0 and not getattr(frappe.flags, "manual_lpo_ceo_approval", False):
		frappe.throw(_("Approve the Manual LPO in its Accounts → CEO workflow to apply this price proposal."))
	proposal = json.loads(doc.custom_po_price_proposal)
	if str(doc.modified) != proposal["po_modified"]:
		_finish(doc, "Needs Correction", "The Purchase Order changed during approval. Submit a new proposal.")
		return {"name": name, "status": "Needs Correction"}
	requests = [frappe.get_doc("Controlled Buying Price Request", request_name) for request_name in proposal["requests"]]
	for request in sorted(requests, key=lambda row: row.item_code):
		frappe.db.sql("select name from `tabItem` where name = %s for update", request.item_code)
		current = prices._price(request.item_code, request.supplier, request.price_list, request.uom)
		if ((current.name if current else "") != (request.target_item_price or "")
			or (current and (flt(current.price_list_rate) != flt(request.old_rate) or str(current.modified) != str(request.target_modified)))):
			_finish(doc, "Needs Correction", "An active buying price changed during approval. Submit a new proposal.")
			return {"name": name, "status": "Needs Correction"}
	frappe.db.savepoint("po_price_approval")
	try:
		for request in requests:
			prices._approve(request, comment)
			if request.status != "Approved":
				raise frappe.ValidationError("A buying price changed during approval.")
		frappe.flags.controlled_po_price_apply = True
		try:
			if proposal.get("submitted_items") is not None:
				from construction_management.api.controlled_procurement import _erpnext_update_child_qty_rate
				_erpnext_update_child_qty_rate()(
					"Purchase Order", json.dumps(proposal["submitted_items"]), name,
				)
			else:
				doc.reload()
				for change in proposal["changes"]:
					doc.items[change["index"]].rate = change["rate"]
				doc.flags.controlled_procurement_api = True
				doc.flags.lpo_workflow_transition = True
				doc.save(ignore_permissions=True)
		finally:
			frappe.flags.controlled_po_price_apply = False
		frappe.db.set_value("Purchase Order", name, {
			"custom_po_price_status": "Approved", "custom_po_price_proposal": None,
			"custom_po_price_history": _history(doc, "Approved", comment),
		}, update_modified=False)
		if proposal.get("submit_on_approval"):
			doc.reload()
			if doc.docstatus == 0:
				doc.flags.controlled_procurement_api = True
				doc.flags.ignore_permissions = True
				doc.submit()
	except Exception as exc:
		frappe.db.rollback(save_point="po_price_approval")
		doc.reload()
		_finish(doc, "Needs Correction", str(exc)[:500])
		return {"name": name, "status": "Needs Correction", "reason": str(exc)}
	return {"name": name, "status": "Approved"}


@frappe.whitelist(methods=["POST"])
def reject_po_price(name: str, comment: str) -> dict:
	frappe.db.sql("select name from `tabPurchase Order` where name = %s for update", name)
	doc = frappe.get_doc("Purchase Order", name)
	prices._require_company(doc.company)
	if not prices.has_explicit_ceo_role():
		frappe.throw(_("Only an explicitly assigned CEO can reject PO buying-rate changes."), frappe.PermissionError)
	if doc.custom_po_price_status != "Pending CEO" or not (comment or "").strip():
		frappe.throw(_("A pending proposal and rejection reason are required."))
	_finish(doc, "Rejected", comment.strip())
	if doc.get("custom_lpo_type") == "Manual" and doc.get("custom_lpo_approval_status") == "Pending CEO":
		from construction_management.api import lpo_workflow
		doc.reload()
		lpo_workflow.transition(doc, "Needs Correction", "CEO rejected buying price", comment.strip())
	return {"name": name, "status": "Rejected"}


@frappe.whitelist(methods=["POST"])
def reject_accounts_po_price(name: str, comment: str) -> dict:
	frappe.db.sql("select name from `tabPurchase Order` where name = %s for update", name)
	doc = frappe.get_doc("Purchase Order", name)
	prices._require_company(doc.company)
	if not any(frappe.db.exists("Has Role", {"parent": frappe.session.user, "parenttype": "User", "role": role})
		for role in ("Accounts User", "Accounts Manager")):
		frappe.throw(_("Only an assigned Accounts user can reject this Manual LPO price stage."), frappe.PermissionError)
	if doc.custom_po_price_status != "Pending Accounts" or not (comment or "").strip():
		frappe.throw(_("A pending Accounts proposal and rejection reason are required."))
	_finish(doc, "Rejected", comment.strip())
	return {"name": name, "status": "Rejected"}


@frappe.whitelist(methods=["GET"])
def get_po_price_requests() -> list[dict]:
	api = _procurement()
	api._require(prices.REQUEST_ROLES)
	company = api._document_company(None)
	return frappe.get_all("Purchase Order", filters={"company": company, "controlled_procurement": 1,
		"custom_po_price_status": ["in", ["Pending Accounts", "Pending CEO", "Approved", "Rejected", "Needs Correction"]]},
		fields=["name", "docstatus", "company", "supplier", "currency", "custom_lpo_type", "custom_lpo_approval_status", "custom_po_price_status", "custom_po_price_proposal",
			"custom_po_price_history", "custom_po_price_notification", "custom_po_price_notification_error", "owner", "modified"],
		order_by="modified desc", limit_page_length=100)


def deliver_po_price_notice(name: str) -> None:
	doc = frappe.get_doc("Purchase Order", name)
	if doc.custom_po_price_status not in ("Pending CEO", "Approved"):
		return
	proposal = json.loads(doc.get("custom_po_price_proposal") or "{}")
	history = json.loads(doc.get("custom_po_price_history") or "[]")
	requester = proposal.get("requested_by") or (history[-1].get("requested_by") if history else None) or doc.owner
	recipients = prices._ceo_users(doc.company, requester if doc.custom_po_price_status == "Approved" else "")
	delivered = set(json.loads(doc.get("custom_po_price_notified_users") or "[]"))
	errors = []
	if not recipients and doc.custom_po_price_status == "Pending CEO":
		errors.append("No enabled Raven CEO has access to this company.")
	for user in recipients:
		if user in delivered:
			continue
		try:
			bot = frappe.get_doc("Raven Bot", "procurement bot")
			verb = "approved" if doc.custom_po_price_status == "Approved" else "requests CEO approval for"
			message = bot.send_direct_message(user,
				text=prices.price_notice_html(
					f"{requester} {verb} buying-rate changes on Purchase Order {name} ({doc.company}).\n"
					+ _notice_lines(proposal.get("changes") or (history[-1].get("changes", []) if history else []), doc.supplier, doc.currency),
					name))
			if not message:
				raise RuntimeError("Raven returned no message")
			delivered.add(user)
			frappe.db.set_value("Purchase Order", name, "custom_po_price_notified_users", json.dumps(sorted(delivered)), update_modified=False)
			frappe.db.commit()
		except Exception as exc:
			frappe.db.rollback()
			errors.append(f"{user}: {exc}")
	frappe.db.set_value("Purchase Order", name, {
		"custom_po_price_notification": "Failed" if errors else "Delivered",
		"custom_po_price_notification_error": "\n".join(errors),
	}, update_modified=False)


def _notice_lines(changes, supplier, currency):
	lines = []
	for change in changes:
		old = change.get("old_active_rate", change.get("old_po_rate"))
		if supplier and change.get("old_active_supplier") == "" and change.get("old_active_item_price"):
			old_label = f"New supplier price (general fallback {currency} {old})"
		else:
			old_label = f"{currency} {old}" if old is not None else "New price"
		lines.append(f"{change['item_code']} · {supplier or 'General'} · {change['price_list']}: "
			f"{old_label} → {currency} {change['rate']}. Reason: {change['reason']}")
	return "\n".join(lines)


@frappe.whitelist(methods=["POST"])
def retry_po_price_notice(name: str) -> dict:
	doc = frappe.get_doc("Purchase Order", name)
	prices._require_company(doc.company)
	proposal = json.loads(doc.get("custom_po_price_proposal") or "{}")
	history = json.loads(doc.get("custom_po_price_history") or "[]")
	requester = proposal.get("requested_by") or (history[-1].get("requested_by") if history else None) or doc.owner
	if frappe.session.user != requester and not prices.has_explicit_ceo_role():
		frappe.throw(_("Only the requester or a CEO can retry this notice."), frappe.PermissionError)
	if doc.custom_po_price_status not in ("Pending CEO", "Approved"):
		frappe.throw(_("This proposal no longer needs a Raven notice."))
	_enqueue_notice(name)
	return {"name": name, "notification_status": "Retry queued"}
