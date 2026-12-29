# Copyright (c) 2026, Construction Management
# License: MIT
"""Each user's own column layout for the General Ledger reports.

The layout is applied where Frappe builds the report result, so the screen, the export and the print all
follow it. Only the report page uses it: emailed reports, statements and the AI connector stay standard.

A layout holds the shown columns in order and the names of the hidden ones. A column in neither list
(for example Remarks, after ticking "Show Remarks") is new and is always shown.
"""

import json

import frappe
import frappe.desk.query_report as query_report
from frappe import _
from frappe.utils import cint

REPORTS = ("General Ledger", "Advanced General Ledger")
DOCTYPE = "Report Column Layout"
MAX_COLUMNS = 100
AT_END = 10**6
PAGE_CALLS = ("frappe.desk.query_report.run", "frappe.desk.query_report.export_query")
EXPORT_JOB = "frappe.desk.query_report.run_export_query_job"

_generate_report_result = query_report.generate_report_result


def generate_report_result(report, filters=None, user=None, custom_columns=None, is_tree=False, parent_field=None):
	layout = _layout_for(report, user)
	if not layout:
		return _generate_report_result(report, filters, user, custom_columns, is_tree, parent_field)

	unsaved = [dict(column) for column in frappe.parse_json(custom_columns or "[]")]
	unsaved_names = {column["fieldname"] for column in unsaved}
	added = [_added_column(c) for c in layout["columns"] if _can_add(c) and c["fieldname"] not in unsaved_names]
	extra = [{**column, "insert_after_index": AT_END, "id": column["fieldname"]} for column in added + unsaved]
	result = _generate_report_result(report, filters, user, extra, is_tree, parent_field)

	columns = [column for column in result["columns"] if column["fieldname"] not in unsaved_names]
	columns = arrange(columns, layout)
	by_name = _by_name(result["columns"])
	for column in unsaved:
		# The position the user chose on screen, where the layout was already applied.
		columns.insert(cint(column.get("insert_after_index")) + 1, by_name[column["fieldname"]])

	# The total row is a list in column order, so it has to move with the columns.
	position = {id(column): index for index, column in enumerate(result["columns"])}
	result["result"] = [
		[row[position[id(column)]] for column in columns] if isinstance(row, list | tuple) else row
		for row in result["result"] or []
	]
	result["columns"] = columns
	return result


def _by_name(columns):
	"""First column of each name: the ledger has "bill_no" twice (BOQ Bill and Supplier Invoice No), with the same data."""
	names = {}
	for column in columns:
		names.setdefault(column["fieldname"], column)
	return names


def arrange(columns, layout):
	"""Shown columns in the saved order, new columns after their usual neighbour, hidden ones last."""
	by_name = _by_name(columns)
	saved = {column["fieldname"]: column for column in layout["columns"]}
	hidden = set(layout.get("hidden") or []) - set(saved)
	shown = [by_name[name] for name in saved if name in by_name]
	if not shown:
		return columns
	for column in shown:
		if width := cint(saved[column["fieldname"]].get("width")):
			column["width"] = width

	previous = None
	for column in columns:
		if column["fieldname"] not in saved and column["fieldname"] not in hidden:
			position = shown.index(previous) + 1 if previous in shown else len(shown)
			shown.insert(position, column)
		previous = column

	rest = [column for column in columns if column["fieldname"] in hidden]
	for column in rest:
		column["hidden"] = 1
		column["hidden_by_layout"] = 1
	return shown + rest


def _layout_for(report, user=None):
	if report.name not in REPORTS or report.get("custom_report") or not _from_report_page():
		return None
	try:
		return get_saved_layout(report.name, user or frappe.session.user)
	except Exception:
		# A broken layout must never stop the ledger from opening.
		frappe.log_error(title="Report column layout could not be read")
		return None


def _from_report_page():
	if job := getattr(frappe.local, "job", None):
		return job.get("method") == EXPORT_JOB
	return (frappe.local.form_dict or {}).get("cmd") in PAGE_CALLS


def get_saved_layout(report, user):
	# Not there between deploying the code and running migrate.
	if not frappe.db.table_exists(DOCTYPE):
		return None
	value = frappe.db.get_value(DOCTYPE, {"report": report, "user": user}, "layout")
	layout = json.loads(value) if value else None
	return layout if layout and layout.get("columns") else None


def _added_column(column):
	return {key: value for key, value in column.items() if key != "width"} | {"width": cint(column.get("width")) or 100}


def _can_add(column):
	"""Columns from Add Column, skipped when the field is gone or the user lost access to its document."""
	doctype = column.get("doctype")
	if not doctype or not column.get("link_field") or not frappe.db.exists("DocType", doctype, cache=True):
		return False
	# Add Column names a field "status-journal_entry" when the report already has "status".
	field = column["fieldname"].split("-")[0]
	return frappe.get_meta(doctype).has_field(field) and bool(frappe.has_permission(doctype, "read"))


def _check_report(report):
	if report not in REPORTS:
		frappe.throw(_("Column layouts can be saved only for {0}.").format(", ".join(REPORTS)))
	query_report.get_report_doc(report)  # checks the user's access


def _clean(column):
	clean = {key: column.get(key) for key in ("fieldname", "label", "fieldtype", "options") if column.get(key)}
	clean["width"] = min(max(cint(column.get("width")), 0), 1000)
	link_field = column.get("link_field")
	if link_field and column.get("doctype"):
		clean["doctype"] = column["doctype"]
		clean["link_field"] = {"fieldname": link_field if isinstance(link_field, str) else link_field.get("fieldname")}
	return clean


@frappe.whitelist(methods=["POST"])
def save_layout(report: str, columns: str | list, hidden: str | list | None = None) -> None:
	"""Save the current user's own layout."""
	_check_report(report)
	columns = [_clean(column) for column in frappe.parse_json(columns) if column.get("fieldname")]
	hidden = [str(name) for name in frappe.parse_json(hidden or "[]")]
	if not columns:
		frappe.throw(_("Select at least one column."))
	if len(columns) + len(hidden) > MAX_COLUMNS:
		frappe.throw(_("A layout can have at most {0} columns.").format(MAX_COLUMNS))
	key = {"report": report, "user": frappe.session.user}
	name = frappe.db.get_value(DOCTYPE, key)
	doc = frappe.get_doc(DOCTYPE, name) if name else frappe.get_doc({"doctype": DOCTYPE, **key})
	doc.layout = json.dumps({"columns": columns, "hidden": hidden}, indent=1)
	doc.save(ignore_permissions=True)


@frappe.whitelist(methods=["POST"])
def reset_layout(report: str) -> None:
	"""Go back to the standard columns."""
	_check_report(report)
	name = frappe.db.get_value(DOCTYPE, {"report": report, "user": frappe.session.user})
	if name:
		frappe.delete_doc(DOCTYPE, name, ignore_permissions=True, delete_permanently=True)


def patch_report_layout():
	query_report.generate_report_result = generate_report_result
