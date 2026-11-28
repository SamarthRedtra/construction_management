# Copyright (c) 2024, Construction Management
# License: MIT

import frappe


def execute():
	dt = "Stock Reconciliation Item"
	fieldname = "project"
	if frappe.db.exists("Custom Field", {"dt": dt, "fieldname": fieldname}):
		return

	doc = frappe.new_doc("Custom Field")
	doc.update(
		{
			"dt": dt,
			"fieldname": fieldname,
			"label": "Project",
			"fieldtype": "Link",
			"options": "Project",
			"insert_after": "warehouse",
			"in_list_view": 1,
		}
	)
	doc.flags.ignore_validate = True
	doc.insert(ignore_permissions=True)
	frappe.db.commit()