# Copyright (c) 2026, Construction Management
# License: MIT

"""What the site report form fills in by itself: roster workers, sites and each BOQ item's usual material."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, get_time, getdate


SHIFTS = ("Day", "Night")
TIME_FIELDS = ("day_in", "day_out", "night_in", "night_out")


def for_form(report) -> dict:
	roster = roster_people(report.project, report.report_date)
	people = workers(report, roster)
	overtime = labour_shift([w["employee"] for w in people], report.report_date)
	for w in people:
		w["overtime"] = w["employee"] in overtime
	pending = report.status != "Submitted"
	return {
		"workers": people,
		"elsewhere": elsewhere(report, [w["employee"] for w in people]),
		"external_workers": roster.external,
		"external_names": roster.external_names,
		"engineer_name": roster.engineer,
		"foreman_name": roster.foreman,
		"staff_not_found": roster.staff_not_found if pending else [],
		"can_add_people": can_add_people(),
		"max_extra_hours": MAX_EXTRA_HOURS,
		"has_roster": roster.found,
		"manpower_saved": any(not w.get("moved_from") for w in report.get("workers") or []),
		**{f: hhmm(report.get(f)) for f in TIME_FIELDS},
		"remarks": report.get("remarks") or "",
		"sites": sites(report.project),
		"usual_materials": usual_materials(report.project, report.report_date),
		"boq_progress": boq_progress(report.project),
		"last_lines": last_lines(report.project, report.report_date) if pending else [],
		"projects": other_projects(report),
	}


def hhmm(value) -> str:
	"""A Time value as HH:MM; empty when it is not set."""
	return "" if value in (None, "") else str(get_time(value))[:5]


def clean_time(value) -> str | None:
	try:
		return f"{hhmm(value)}:00" if value else None
	except Exception:
		frappe.throw(_("{0} is not a time.").format(value))


# ---------------------------------------------------------------- manpower

ADDS_PEOPLE = {"HR User", "HR Manager", "Projects Manager", "Project Manager", "System Manager"}
LABOUR_SHIFT = "Labour Shift"  # the Shift Type whose people get paid for extra hours
MAX_EXTRA_HOURS = 12
ENGINEER, FOREMAN = "Engineer", "Foreman"


def can_add_people() -> bool:
	"""Put somebody on a report who is not on its roster."""
	return frappe.session.user == "Administrator" or bool(ADDS_PEOPLE.intersection(frappe.get_roles()))


def labour_shift(employees: list, day) -> set:
	"""Those on the Labour Shift that day: by Shift Assignment, else by the default shift of the Employee."""
	employees = list(set(employees)) or [""]
	assigned = {}
	for row in frappe.get_all(
		"Shift Assignment",
		filters={"employee": ["in", employees], "docstatus": 1, "status": "Active", "start_date": ["<=", getdate(day)]},
		fields=["employee", "shift_type", "end_date"],
		order_by="start_date asc",
	):
		if not row.end_date or getdate(row.end_date) >= getdate(day):
			assigned[row.employee] = row.shift_type
	default = dict(
		frappe.get_all("Employee", filters={"name": ["in", employees]}, fields=["name", "default_shift"], as_list=True)
	)
	return {e for e, shift in {**default, **assigned}.items() if shift == LABOUR_SHIFT}


def labourers(report, status: str = "Present") -> list:
	"""The workers with that status, without the engineer and foremen."""
	return [w for w in report.get("workers") or [] if w.status == status and not w.get("staff_role")]


def site_staff(rosters: list) -> tuple[dict, list]:
	"""({employee: Engineer or Foreman}, foreman names without an Employee). The roster has the foremen as text."""
	staff, not_found = {}, []
	for r in rosters:
		names = [" ".join(n.split()) for n in (r.custom_foreman or "").split("-") if n.strip()]
		found = {
			e.employee_name.strip().lower(): e.name
			for e in frappe.get_all(
				"Employee",
				filters={"employee_name": ["in", names or [""]], "status": "Active"},
				fields=["name", "employee_name"],
			)
		}
		for employee in filter(None, [r.custom_supervisor, *found.values()]):
			staff.setdefault(employee, FOREMAN)
		if not r.custom_supervisor or len(names) > 1:
			not_found += [n for n in names if n.lower() not in found]
	for r in rosters:
		if r.engineer:
			staff[r.engineer] = ENGINEER
	return staff, list(dict.fromkeys(not_found))


def roster_people(project: str, day) -> frappe._dict:
	"""Named workers on the day's rosters, and how many more (without an employee record) were counted."""
	rosters = frappe.get_all(
		"Daily Roster",
		filters={"project": project, "date": getdate(day), "docstatus": ["<", 2]},
		fields=["name", "custom_total_workers", "custom_external_workers", "custom_engineer_name", "custom_foreman", "engineer", "custom_supervisor"],
	)
	rows = frappe.get_all(
		"Roster Employee Child",
		filters={"parenttype": "Daily Roster", "parent": ["in", [r.name for r in rosters] or [""]]},
		fields=["parent", "employee"],
		order_by="idx asc",
	)
	external = sum(max(cint(r.custom_total_workers) - sum(1 for w in rows if w.parent == r.name), 0) for r in rosters)
	staff, staff_not_found = site_staff(rosters)
	return frappe._dict(
		staff=staff,
		staff_not_found=staff_not_found,
		found=bool(rosters),
		engineer=", ".join(dict.fromkeys(r.custom_engineer_name for r in rosters if r.custom_engineer_name)),
		foreman=", ".join(dict.fromkeys(r.custom_foreman for r in rosters if r.custom_foreman)),
		employees=list(dict.fromkeys(w.employee for w in rows if w.employee)),
		external=external,
		external_names=", ".join(r.custom_external_workers for r in rosters if r.custom_external_workers) if external else "",
	)


def _row(w) -> dict:
	return {
		"employee": w.employee,
		"employee_name": w.employee_name,
		"designation": w.get("designation") or "",
		"shift": w.get("shift") or "Day",
		"status": w.status,
		"moved_to": w.get("moved_to"),
		"moved_from": w.get("moved_from"),
		"time_in": hhmm(w.get("time_in")),
		"time_out": hhmm(w.get("time_out")),
		"on_roster": cint(w.get("on_roster")),
		"extra_hours": flt(w.get("extra_hours")),
		"staff_role": w.get("staff_role") or "",
	}


def workers(report, roster) -> list[dict]:
	"""The report's entries (one per person and shift).

	Until it is sent they follow the roster, where everyone starts as present on the day shift, and the
	people other sites have moved here.
	"""
	rows = [_row(w) for w in report.get("workers") or []]
	if report.status == "Submitted":
		return rows
	arrivals = moved_here(report)
	staff = roster.get("staff") or {}
	rows = [
		w
		for w in rows
		if (not w["on_roster"] or w["employee"] in roster.employees or (w["staff_role"] and w["employee"] in staff))
		and (not w["moved_from"] or (w["employee"], w["shift"]) in arrivals)
	]
	known = {(w["employee"], w["shift"]) for w in rows}
	rostered = {w["employee"] for w in rows if w["on_roster"]}
	new = [e for e in roster.employees if e not in rostered and (e, "Day") not in known]
	new_staff = [e for e in staff if e not in {*roster.employees, *(w["employee"] for w in rows)}]
	details = employee_details([*new, *new_staff, *(e for e, _shift in arrivals)])
	for employee in new:
		rows.append(_new_row(employee, details, on_roster=1))
		known.add((employee, "Day"))
	for (employee, shift), project in arrivals.items():
		if (employee, shift) not in known:
			rows.append(_new_row(employee, details, shift=shift, moved_from=project))
	for employee in new_staff:
		if (employee, "Day") not in known:
			rows.append(_new_row(employee, details, on_roster=1, staff_role=staff[employee]))
	return sorted(rows, key=lambda w: w["employee_name"] or "")


def _new_row(employee: str, details: dict, **values) -> dict:
	about = details.get(employee) or frappe._dict()
	return {
		**_row(frappe._dict(employee=employee, employee_name=about.employee_name or employee, status="Present")),
		"designation": about.designation or "",
		**values,
	}


def moved_here(report) -> dict:
	"""{(employee, shift): project} of the people whom sent reports of other sites moved to this one."""
	return {
		(row.employee, row.shift or "Day"): row.project
		for row in frappe.db.sql(
			"""select w.employee, w.shift, r.project from `tabSite Daily Report Worker` w
			join `tabSite Daily Report` r on r.name = w.parent
			where w.status = 'Moved' and w.moved_to = %s and r.report_date = %s and r.status = 'Submitted'
			and r.project != %s""",
			(report.project, getdate(report.report_date), report.project),
			as_dict=True,
		)
	}


def elsewhere(report, employees: list) -> dict:
	"""{employee: projects where a sent report has them present the same day}."""
	out: dict[str, list] = {}
	for row in frappe.db.sql(
		"""select distinct w.employee, r.project from `tabSite Daily Report Worker` w
		join `tabSite Daily Report` r on r.name = w.parent
		where w.status = 'Present' and w.employee in %s and r.report_date = %s and r.status = 'Submitted'
		and r.project != %s""",
		(tuple(employees) or ("",), getdate(report.report_date), report.project),
		as_dict=True,
	):
		out.setdefault(row.employee, []).append(row.project)
	return out


def other_projects(report) -> list[dict]:
	"""Open projects of the company, to say where a person was moved."""
	return [
		{"name": p.name, "label": f"{p.name} {p.custom_project_short_name or p.project_name or ''}".strip()}
		for p in frappe.get_all(
			"Project",
			filters={"status": "Open", "company": report.company, "name": ["!=", report.project]},
			fields=["name", "project_name", "custom_project_short_name"],
			order_by="name asc",
		)
	]


def apply_workers(report, rows: list) -> None:
	"""Save the entries as sent by the form; the labour count follows from them."""
	roster = roster_people(report.project, report.report_date)
	old = {(w.employee, w.get("shift") or "Day"): w for w in report.get("workers") or []}
	entries = {}
	for row in rows:
		if row.get("employee"):
			entries[(row["employee"], "Night" if row.get("shift") == "Night" else "Day")] = row
	arrivals = moved_here(report) if report.status != "Submitted" else {}
	for key in arrivals:
		entries.setdefault(key, {"status": "Present"})
	details = employee_details([e for e, _shift in entries])
	staff = roster.get("staff") or {}
	known = {*roster.employees, *staff, *(e for e, _shift in [*old, *arrivals])}
	extra = {e for (e, _shift), row in entries.items() if flt(row.get("extra_hours")) > 0}
	overtime = labour_shift(list(extra), report.report_date) if extra else set()
	saved = []
	for (employee, shift), row in entries.items():
		about = details.get(employee)
		if not about:
			continue
		if employee not in known:
			if not can_add_people():
				frappe.throw(
					_("{0} is not on the roster. Only HR or the project manager can add somebody else.").format(about.employee_name),
					frappe.PermissionError,
				)
			if about.get("status", "Active") != "Active":
				frappe.throw(_("{0} is not an active employee.").format(about.employee_name))
		status = row.get("status") if row.get("status") in ("Absent", "Moved") else "Present"
		moved_to = row.get("moved_to") if status == "Moved" else None
		if status == "Moved" and (
			not moved_to or moved_to == report.project or not frappe.db.exists("Project", moved_to)
		):
			frappe.throw(_("Select the site {0} was moved to.").format(about.employee_name))
		before = old.get((employee, shift))
		role = (before.get("staff_role") if before else None) or (staff.get(employee) if employee not in roster.employees else None)
		if role and status == "Moved":
			frappe.throw(_("{0} is site staff: mark them present or absent.").format(about.employee_name))
		hours = max(flt(row.get("extra_hours"), 2), 0) if status == "Present" else 0
		if hours and employee not in overtime:
			frappe.throw(_("{0} is not on the {1}, so extra hours cannot be added.").format(about.employee_name, LABOUR_SHIFT))
		if hours > MAX_EXTRA_HOURS:
			frappe.throw(_("{0}: extra hours can be at most {1}.").format(about.employee_name, MAX_EXTRA_HOURS))
		saved.append(
			{
				"employee": employee,
				"employee_name": about.employee_name or employee,
				"designation": about.designation,
				"shift": shift,
				"status": status,
				"moved_to": moved_to,
				"moved_from": arrivals.get((employee, shift)) or (before.get("moved_from") if before else None),
				"time_in": clean_time(row.get("time_in")),
				"time_out": clean_time(row.get("time_out")),
				"on_roster": int(employee in roster.employees or employee in staff),
				"extra_hours": hours,
				"staff_role": role,
			}
		)
	report.set("workers", saved)
	if any(not w.get("staff_role") for w in report.workers):
		report.labour_worked = present_count(report)
	if report.status != "Submitted" and roster.found:
		report.roster_workers = len(roster.employees) + roster.external


def present_count(report) -> int:
	"""People, not entries: someone on the day and the night shift counts once."""
	return len({w.employee for w in labourers(report)})


def counts(report) -> dict:
	out = {status: 0 for status in ("Present", "Absent", "Moved")}
	for w in report.get("workers") or []:
		if not w.get("staff_role"):
			out[w.status] += 1
	return out


def missing_times(report) -> list[str]:
	"""Site in and out time of every shift somebody worked, unless each person has their own."""
	missing = []
	for shift in SHIFTS:
		people = [w for w in labourers(report) if (w.get("shift") or "Day") == shift]
		for part, own, label in (("in", "time_in", _("site in")), ("out", "time_out", _("site out"))):
			if not report.get(f"{shift.lower()}_{part}") and any(not w.get(own) for w in people):
				missing.append(_("{0} time ({1} shift)").format(label, shift.lower()))
	return missing


def employee_details(employees: list) -> dict:
	if not employees:
		return {}
	return {
		e.name: e
		for e in frappe.get_all(
			"Employee",
			filters={"name": ["in", list(set(employees))]},
			fields=["name", "employee_name", "designation", "company", "status"],
		)
	}


def extra_people(report) -> list[dict]:
	"""Every active employee, of both companies, who is not on this project's roster nor on the report yet."""
	roster = roster_people(report.project, report.report_date)
	here = {*roster.employees, *roster.staff, *(w.employee for w in report.get("workers") or [])}
	busy: dict[str, list] = {}
	for row in frappe.db.sql(
		"""select c.employee, r.project from `tabRoster Employee Child` c join `tabDaily Roster` r on r.name = c.parent
		where c.parenttype = 'Daily Roster' and r.date = %s and r.docstatus < 2 and r.project != %s""",
		(getdate(report.report_date), report.project),
		as_dict=True,
	):
		if row.project not in busy.setdefault(row.employee, []):
			busy[row.employee].append(row.project)
	people = frappe.get_all(
		"Employee",
		filters={"status": "Active"},
		fields=["name as employee", "employee_name", "designation"],
		order_by="employee_name asc",
	)
	overtime = labour_shift([p.employee for p in people], report.report_date)
	return [
		{**p, "designation": p.designation or "", "rostered_at": busy.get(p.employee) or [], "overtime": p.employee in overtime}
		for p in people
		if p.employee not in here
	]


# ---------------------------------------------------------------- work lines


def site_names(project: str) -> dict:
	return {
		s.name: s.site_name or s.name
		for s in frappe.get_all("Project Sites", filters={"project": project}, fields=["name", "site_name"])
	}


def sites(project: str) -> list[dict]:
	"""The project's sites, the most recently worked on first."""
	last = dict(
		frappe.db.sql(
			"""select project_sites, max(date) from `tabDaily Progress Record`
			where project = %s and docstatus < 2 and ifnull(project_sites, '') != '' group by project_sites""",
			project,
		)
	)
	rows = sorted(site_names(project).items(), key=lambda s: s[1].lower())
	rows.sort(key=lambda s: str(last.get(s[0]) or ""), reverse=True)
	return [{"name": name, "label": label} for name, label in rows]


def usual_materials(project: str, day) -> dict:
	"""{BOQ Item: materials of its latest DPR}, else the materials planned on the BOQ Item."""
	latest, usual = {}, {}
	for row in frappe.db.sql(
		"""select d.boq_item, d.name as dpr, m.item_code, i.item_name, i.stock_uom as uom, m.qty
		from `tabDaily Progress Record` d
		join `tabDPR Material` m on m.parent = d.name and m.parenttype = 'Daily Progress Record'
		join `tabItem` i on i.name = m.item_code and i.disabled = 0
		where d.project = %s and d.docstatus = 1 and d.date <= %s
		order by d.date desc, d.creation desc, m.idx""",
		(project, getdate(day)),
		as_dict=True,
	):
		if latest.setdefault(row.boq_item, row.dpr) == row.dpr:
			_add_material(usual, row, flt(row.qty))
	for row in frappe.db.sql(
		"""select b.name as boq_item, m.item_code, i.item_name, i.stock_uom as uom
		from `tabBOQ Item` b
		join `tabBOQ Item Material` m on m.parent = b.name and m.parenttype = 'BOQ Item'
		join `tabItem` i on i.name = m.item_code and i.disabled = 0
		where b.project = %s order by m.idx""",
		project,
		as_dict=True,
	):
		if row.boq_item not in latest:
			_add_material(usual, row, None)
	return usual


def _add_material(usual: dict, row, last_qty) -> None:
	rows = usual.setdefault(row.boq_item, [])
	if row.item_code in [m["item_code"] for m in rows]:
		return
	rows.append(
		{"item_code": row.item_code, "item_name": row.item_name or row.item_code, "uom": row.uom, "last_qty": last_qty}
	)


def activity(row) -> int:
	"""1 for the first DPR of a BOQ item and site on the day, 2 and 3 for further ones."""
	return cint(row.get("activity")) or 1


def line_key(row) -> tuple:
	"""What ties a material or photo to its BOQ line."""
	return row.get("boq_item"), row.get("project_site") or None, activity(row)


def set_system_stock(report) -> None:
	"""What the ERP will have on site after this report, beside what the site counted."""
	warehouse = frappe.db.get_value("Project", report.project, "site_location")
	issued = {
		row.dpr for row in report.get("work_items") or []
		if row.dpr and frappe.db.get_value("Daily Progress Record", row.dpr, "docstatus") == 1
	}  # fmt: skip
	issued_lines = {line_key(row) for row in report.get("work_items") or [] if row.dpr in issued}
	mine = [m for m in report.get("materials") or [] if m.source != "Issued in ERP" and m.item_code]
	for m in mine:
		m.system_stock = 0
		if not cint(m.stock_counted) or not warehouse:
			continue
		used = sum(flt(o.qty) for o in mine if o.item_code == m.item_code and line_key(o) not in issued_lines)
		m.system_stock = flt(frappe.db.get_value("Bin", {"warehouse": warehouse, "item_code": m.item_code}, "actual_qty")) - used


def stock_differences(report) -> list[str]:
	"""Material the site counted differently from the ERP, for the approver only."""
	out = []
	for m in report.get("materials") or []:
		counted, expected = flt(m.get("physical_stock")), flt(m.get("system_stock"))
		if cint(m.get("stock_counted")) and abs(counted - expected) > max(0.01, abs(expected) * 0.01):
			out.append(_("{0}: counted {1:g}, ERP {2:g} {3}").format(m.item_name, counted, flt(expected, 3), m.uom or "").strip())
	return out


def incomplete_lines(report) -> list[str]:
	"""What the submitted BOQ lines still need."""
	lines = report.get("work_items") or []
	missing = [_("quantity for {0}").format(row.label) for row in lines if flt(row.qty) <= 0]
	unplaced = [row.label for row in lines if not row.get("project_site")]
	if unplaced and frappe.db.exists("Project Sites", {"project": report.project}):
		missing += [_("site for {0}").format(label) for label in unplaced]
	return missing


def boq_progress(project: str) -> dict:
	"""{BOQ Item: contract quantity and what submitted DPRs have done}, as in Bulk DPR Entry."""
	from construction_management.construction_management.page.bulk_dpr_entry.bulk_dpr_fetch import (
		get_boq_items_with_balance,
	)

	return {
		i.name: {"total": flt(i.total_qty, 3), "done": flt(flt(i.total_qty) - i.balance, 3), "balance": flt(i.balance, 3)}
		for i in get_boq_items_with_balance(project)
	}


def last_lines(project: str, day) -> list[dict]:
	"""BOQ items and sites of the project's latest DPR day before this one."""
	filters = {"project": project, "docstatus": ["<", 2], "date": ["<=", add_days(getdate(day), -1)]}
	last = frappe.db.get_value("Daily Progress Record", filters, "date", order_by="date desc")
	if not last:
		return []
	rows = frappe.get_all(
		"Daily Progress Record",
		filters={**filters, "date": last},
		fields=["boq_item", "project_sites as project_site"],
		order_by="creation asc",
	)
	return list({(r.boq_item, r.project_site): r for r in rows if r.boq_item}.values())
