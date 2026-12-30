# Copyright (c) 2026, Construction Management
# License: MIT

"""Employee Checkins from an approved site report, only when the attendance approver asks for them.

One IN and one OUT per present person and shift, the roster's engineer and foremen included, as HR enters them in Bulk Employee Checkin. They carry
the report's name in ``device_id``, so a later correction of the report can replace its own check-ins.
Check-ins from anywhere else are never changed: whoever has them for those hours is skipped and named.
"""

from __future__ import annotations

from datetime import datetime, timedelta

import frappe
from frappe import _
from frappe.utils import add_days, flt, get_datetime, get_time, getdate

from construction_management.dpr_bot import form_data

CHECKIN = "Employee Checkin"
CREATE, DONE, SKIP = "create", "done", "skip"


def made(report) -> list:
	"""The check-ins this report created."""
	return frappe.get_all(
		CHECKIN,
		filters={"device_id": report.name},
		fields=["name", "employee", "log_type", "time", "attendance"],
		order_by="time asc",
	)


def shift_times(report, worker) -> tuple[datetime, datetime] | None:
	"""When the person came and left, with their extra hours. A shift that ends past midnight ends on the next day."""
	shift = (worker.get("shift") or "Day").lower()
	start = worker.get("time_in") or report.get(f"{shift}_in")
	end = worker.get("time_out") or report.get(f"{shift}_out")
	if start in (None, "") or end in (None, ""):
		return None
	day = getdate(report.report_date)
	start = datetime.combine(day, get_time(start))
	if shift == "night" and start.hour < 12:
		start += timedelta(days=1)
	end = datetime.combine(start.date(), get_time(end))
	if end <= start:
		end += timedelta(days=1)
	return start, end + timedelta(hours=flt(worker.get("extra_hours")))


def _other_sessions(report, employees: list) -> dict:
	"""{employee: [(in, out or None, project)]} around the day, from check-ins this report did not make."""
	day = getdate(report.report_date)
	logs = frappe.get_all(
		CHECKIN,
		filters={
			"employee": ["in", employees or [""]],
			"time": ["between", [get_datetime(add_days(day, -1)), get_datetime(add_days(day, 2))]],
		},
		fields=["employee", "log_type", "time", "project", "device_id"],
		order_by="time asc, log_type desc",
	)
	out: dict[str, list] = {}
	for log in logs:
		if log.device_id == report.name:
			continue
		sessions = out.setdefault(log.employee, [])
		if log.log_type != "OUT":
			sessions.append([log.time, None, log.project])
		elif sessions and sessions[-1][1] is None:
			sessions[-1][1] = log.time
	return out


def _clash(start: datetime, end: datetime, sessions: list):
	for s_in, s_out, project in sessions:
		# Without an OUT the hours are unknown: it stands for its whole day
		if (s_in.date() == start.date()) if s_out is None else (s_in < end and s_out > start):
			return s_in, s_out, project
	return None


def plan(report) -> list[dict]:
	"""What the check-ins of each present person are or would be; nothing is changed."""
	people = [w for w in report.get("workers") or [] if w.status == "Present"]
	employees = list(dict.fromkeys(w.employee for w in people))
	own: dict[str, list] = {}
	for log in made(report):
		own.setdefault(log.employee, []).append(log)
	others = _other_sessions(report, employees)
	inactive = set(
		frappe.get_all("Employee", filters={"name": ["in", employees or [""]], "status": ["!=", "Active"]}, pluck="name")
	)
	# A plain "Present" entered by HR does not stop a check-in
	attendance = dict(
		frappe.get_all(
			"Attendance",
			filters={
				"employee": ["in", employees or [""]], "attendance_date": getdate(report.report_date),
				"docstatus": 1, "status": ["in", ["On Leave", "Absent"]],
			},
			fields=["employee", "status"],
			as_list=True,
		)
	)  # fmt: skip
	rows = []
	taken: dict[str, list] = {}
	for w in people:
		times = shift_times(report, w)
		row = {
			"employee": w.employee, "employee_name": w.employee_name, "shift": w.get("shift") or "Day",
			"in": times and times[0], "out": times and times[1], "state": CREATE, "reason": "",
		}  # fmt: skip
		clash = _clash(*times, [*others.get(w.employee, []), *taken.get(w.employee, [])]) if times else None
		if w.employee in attendance:
			row["reason"] = _("{0} in the ERP that day").format(_(attendance[w.employee]))
		elif w.employee in inactive:
			row["reason"] = _("Employee is not active")
		elif not times:
			row["reason"] = _("No in or out time")
		elif clash:
			hours = f"{clash[0]:%H:%M}–{clash[1]:%H:%M}" if clash[1] else f"{clash[0]:%H:%M}, {_('no OUT')}"
			row["reason"] = _("Already has a check-in: {0}, project {1}").format(hours, clash[2] or "-")
		if row["reason"]:
			row["state"] = SKIP
		else:
			taken.setdefault(w.employee, []).append((*times, report.project))
		rows.append(row)
	for employee, logs in own.items():
		mine = [r for r in rows if r["employee"] == employee]
		if _logs(mine) == {(log.log_type, log.time) for log in logs}:
			for row in mine:
				if row["state"] == CREATE:
					row["state"] = DONE
		elif any(log.attendance for log in logs):
			reason = _("Its check-ins are already used in Attendance. Correct them in the ERP.")
			if not mine:
				name = frappe.db.get_value("Employee", employee, "employee_name") or employee
				rows.append({"employee": employee, "employee_name": name, "shift": "", "in": None, "out": None})
				mine = rows[-1:]
			for row in mine:
				row.update({"state": SKIP, "reason": reason})
	return rows


def _logs(rows: list) -> set:
	return {log for r in rows if r["state"] == CREATE for log in (("IN", r["in"]), ("OUT", r["out"]))}


def sync(report) -> dict:
	"""Make the report's check-ins match it. {created, removed, kept: people, skipped: [{employee_name, reason}]}"""
	# Two approvals at the same moment would both create them
	frappe.db.get_value(report.doctype, report.name, "name", for_update=True)
	rows = plan(report)
	settled = {r["employee"] for r in rows if r["state"] == DONE}
	used = set()
	removed = set()
	logs = made(report)
	for log in logs:
		if log.attendance:
			used.add(log.employee)
	for log in logs:
		if log.employee not in settled | used:
			frappe.delete_doc(CHECKIN, log.name, ignore_permissions=True)
			removed.add(log.employee)
	created = set()
	for row in rows:
		if row["state"] != CREATE:
			continue
		messages = len(frappe.local.message_log)
		frappe.db.savepoint("site_checkin")
		try:
			for log_type, time in (("IN", row["in"]), ("OUT", row["out"])):
				frappe.get_doc(
					{
						"doctype": CHECKIN, "employee": row["employee"], "log_type": log_type, "time": time,
						"project": report.project, "device_id": report.name,
					}
				).insert(ignore_permissions=True)  # fmt: skip
			created.add(row["employee"])
		except Exception as e:
			frappe.db.rollback(save_point="site_checkin")
			del frappe.local.message_log[messages:]
			if not isinstance(e, frappe.ValidationError):
				frappe.log_error(title=f"Check-in from site report failed: {report.name}")
			row.update({"state": SKIP, "reason": frappe.utils.strip_html(str(e))[:200] or _("Could not be saved")})
	result = {
		"created": len(created),
		"removed": len(removed - created),
		"kept": len(settled),
		"skipped": [{k: r[k] for k in ("employee", "employee_name", "reason")} for r in rows if r["state"] == SKIP],
	}
	if created or removed:
		report.add_comment(
			"Edit",
			_("Employee check-ins: created for {0}, removed for {1}, not created for {2}").format(
				len(created), result["removed"], len(result["skipped"])
			),
		)
	return result


# ---------------------------------------------------------------- all sites of a day


def site_row(report) -> dict:
	"""One project on the attendance page: everybody, with their hours and check-in."""
	from construction_management.dpr_bot import engine

	people = report.get("workers") or []
	planned = {(r["employee"], r["shift"]): r for r in plan(report)}
	also = form_data.elsewhere(report, [w.employee for w in people])
	counts = form_data.counts(report)
	workers = []
	for w in sorted(people, key=lambda w: (w.get("shift") or "Day", w.employee_name or "")):
		row = planned.get((w.employee, w.get("shift") or "Day")) or {}
		times = shift_times(report, w) if w.status == "Present" else None
		workers.append(
			{
				"employee": w.employee,
				"employee_name": w.employee_name,
				"designation": w.designation or "",
				"shift": w.get("shift") or "Day",
				"status": w.status,
				"moved_to": w.get("moved_to"),
				"extra_hours": flt(w.get("extra_hours")),
				"staff_role": w.get("staff_role") or "",
				"time": f"{times[0]:%H:%M}–{times[1]:%H:%M}" if times else "",
				"also_at": also.get(w.employee) or [],
				"checkin": row.get("state") or "",
				"checkin_note": row.get("reason") or "",
			}
		)
	return {
		"name": report.name,
		"project": report.project,
		"project_label": engine._project_label(report.project),
		"sent": True,
		"approved": report.attendance_status == "Approved",
		"approved_by": engine._full_name(report.attendance_approved_by) if report.attendance_approved_by else "",
		"present": counts["Present"],
		"absent": counts["Absent"],
		"moved": counts["Moved"],
		"subcontractor": frappe.utils.cint(report.subcontractor_workers),
		"to_create": len({w["employee"] for w in workers if w["checkin"] == CREATE}),
		"created": len({w["employee"] for w in workers if w["checkin"] == DONE}),
		"workers": workers,
	}


def day_overview(day) -> dict:
	"""Every project with a roster or a site report that day, those to approve first."""
	from construction_management.dpr_bot import engine

	day = getdate(day)
	reports = frappe.get_all(engine.REPORT, filters={"report_date": day}, fields=["name", "project", "status"])
	sites = [site_row(frappe.get_doc(engine.REPORT, r.name)) for r in reports if r.status == "Submitted"]
	sent = {s["project"] for s in sites}
	rostered = frappe.get_all(
		"Daily Roster", filters={"date": day, "docstatus": ["<", 2], "project": ["is", "set"]}, pluck="project"
	)
	for project in sorted({*rostered, *(r.project for r in reports)} - sent):
		roster = form_data.roster_people(project, day)
		sites.append(
			{
				"project": project,
				"project_label": engine._project_label(project),
				"sent": False,
				"approved": False,
				"on_roster": len(roster.employees) + roster.external,
				"engineer": roster.engineer,
			}
		)
	sites.sort(key=lambda s: (not s["sent"], s["approved"], s["project_label"]))
	other_days = frappe.db.sql(
		"""select report_date, count(*) from `tabSite Daily Report`
		where status = 'Submitted' and attendance_status = 'Waiting' and report_date != %s
		group by report_date order by report_date desc limit 14""",
		day,
	)
	return {
		"date": str(day),
		"date_label": frappe.utils.formatdate(day, "EEE dd MMM yyyy"),
		"sites": sites,
		"waiting_days": [
			{"date": str(d), "label": frappe.utils.formatdate(d, "dd MMM"), "count": n} for d, n in other_days
		],
		"totals": {
			"to_approve": sum(1 for s in sites if s["sent"] and not s["approved"]),
			"approved": sum(1 for s in sites if s["approved"]),
			"not_sent": sum(1 for s in sites if not s["sent"]),
			"present": len({w["employee"] for s in sites for w in s.get("workers", []) if w["status"] == "Present" and not w["staff_role"]}),
			"absent": len({w["employee"] for s in sites for w in s.get("workers", []) if w["status"] == "Absent" and not w["staff_role"]}),
			"subcontractor": sum(s.get("subcontractor") or 0 for s in sites),
		},
	}
