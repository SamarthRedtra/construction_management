"""The AI employees on this site and the one scheduler entry that runs them."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import now_datetime

from construction_management.ai_employees.base import AIEmployee


def get_employees() -> dict[str, AIEmployee]:
	"""{key: employee} for every class listed in any app's ``ai_employees`` hook."""
	employees: dict[str, AIEmployee] = {}
	for path in frappe.get_hooks("ai_employees") or []:
		try:
			employee = frappe.get_attr(path)()
		except Exception:
			frappe.log_error(title=f"AI employee {path} could not be loaded")
			continue
		if employee.key:
			employees[employee.key] = employee
	return employees


def get_employee(key: str) -> AIEmployee:
	employees = get_employees()
	found = employees.get((key or "").strip())
	if not found:
		# accept the title too ("DPR Assistant")
		found = next((e for e in employees.values() if e.title.lower() == (key or "").strip().lower()), None)
	if not found:
		frappe.throw(_("No AI employee {0}. Available: {1}").format(key, ", ".join(employees) or "none"))
	return found


def tick_all() -> None:
	"""Scheduler (every 5 minutes): let every enabled AI employee do its work."""
	now = now_datetime()
	for employee in get_employees().values():
		try:
			if employee.enabled():
				employee.tick(now)
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"AI employee {employee.key}: scheduled run failed")
