# Copyright (c) 2026, Construction Management
# License: MIT

"""Repair the Project Site Location visibility rule.

`doc.!doc.__islocal` is not valid JavaScript, so any form that evaluates it
shows "Invalid depends_on expression".
"""

import frappe

BROKEN = "doc.!doc.__islocal"
FIXED = "!doc.__islocal"


def execute():
	_replace("Custom Field", ("depends_on", "mandatory_depends_on", "read_only_depends_on"))
	_replace("Property Setter", ("value",))
	frappe.clear_cache(doctype="Project")


def _replace(doctype, columns):
	for column in columns:
		if not frappe.db.has_column(doctype, column):
			continue
		rows = frappe.db.sql(
			f"select name, `{column}` as expr from `tab{doctype}` where `{column}` like %s",
			f"%{BROKEN}%",
			as_dict=True,
		)
		for row in rows:
			frappe.db.set_value(
				doctype,
				row.name,
				column,
				(row.expr or "").replace(BROKEN, FIXED),
				update_modified=False,
			)
