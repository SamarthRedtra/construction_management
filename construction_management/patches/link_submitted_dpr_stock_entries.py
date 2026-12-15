# Copyright (c) 2026, Construction Management
# License: MIT

"""Link existing material issues onto submitted DPRs that stayed Draft.

Submitting used to commit docstatus without writing the Stock Entry link or
the Status field. This maps an issue only when one submitted Material Issue
matches the DPR line and is not already linked.
"""

import frappe
from frappe.utils import flt


def execute():
	used = _already_linked()
	linked = 0
	for name in _submitted_drafts():
		linked += _repair(name, used)
	print(f"Linked {linked} DPR material rows and set submitted DPRs to Submitted.")


def choose_stock_entry(candidates, used):
	"""Return the stock entry only when exactly one unused candidate remains."""
	fresh = []
	for name in candidates:
		if name and name not in used and name not in fresh:
			fresh.append(name)
	if len(fresh) == 1:
		return fresh[0]
	return None


def _repair(name, used):
	dpr = frappe.db.get_value(
		"Daily Progress Record",
		name,
		["project", "date", "boq_item", "project_sites", "stock_entries"],
		as_dict=True,
	)
	rows = frappe.get_all(
		"DPR Material",
		filters={"parent": name},
		fields=["name", "item_code", "warehouse", "qty", "stock_entry"],
		order_by="idx asc",
	)
	linked_names = []
	newly_linked = 0
	for row in rows:
		stock_entry = row.stock_entry or _match(dpr, row, used)
		if stock_entry and not row.stock_entry:
			frappe.db.set_value("DPR Material", row.name, "stock_entry", stock_entry, update_modified=False)
			used.add(stock_entry)
			newly_linked += 1
		if stock_entry:
			linked_names.append(stock_entry)

	updates = {"status": "Submitted"}
	if linked_names:
		text = ", ".join(dict.fromkeys(linked_names))
		if (dpr.stock_entries or "") != text:
			updates["stock_entries"] = text
	frappe.db.set_value("Daily Progress Record", name, updates, update_modified=False)
	return newly_linked


def _match(dpr, row, used):
	if flt(row.qty) <= 0 or not row.item_code or not row.warehouse or not dpr.boq_item:
		return None
	candidates = frappe.db.sql(
		"""
		select distinct se.name
		from `tabStock Entry` se
		inner join `tabStock Entry Detail` sed on sed.parent = se.name
		where se.docstatus = 1
			and se.stock_entry_type = 'Material Issue'
			and se.project = %(project)s
			and se.posting_date = %(posting_date)s
			and sed.item_code = %(item_code)s
			and sed.s_warehouse = %(warehouse)s
			and abs(sed.qty - %(qty)s) < 0.0001
			and (se.boq_item = %(boq_item)s or sed.boq_item = %(boq_item)s)
			and (
				%(project_sites)s = ''
				or ifnull(sed.project_sites, '') = ''
				or sed.project_sites = %(project_sites)s
			)
		""",
		{
			"project": dpr.project,
			"posting_date": dpr.date,
			"item_code": row.item_code,
			"warehouse": row.warehouse,
			"qty": flt(row.qty),
			"boq_item": dpr.boq_item,
			"project_sites": dpr.project_sites or "",
		},
		pluck=True,
	)
	return choose_stock_entry(candidates, used)


def _submitted_drafts():
	return frappe.get_all(
		"Daily Progress Record",
		filters={"docstatus": 1, "status": "Draft"},
		pluck="name",
		order_by="date asc, name asc",
	)


def _already_linked():
	rows = frappe.db.sql(
		"select distinct stock_entry from `tabDPR Material` where ifnull(stock_entry, '') != ''"
	)
	return {row[0] for row in rows}
