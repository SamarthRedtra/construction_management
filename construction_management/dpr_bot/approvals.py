# Copyright (c) 2026, Construction Management
# License: MIT

"""After the site engineer sends the report: who may still change it, people moved between sites,
the draft DPRs, and the two separate approvals (attendance and DPR).

Approving attendance records it on the site report only. Employee Checkins, which payroll reads, are created
only when the approver ticks that (checkins.py).
"""

from __future__ import annotations

from collections import Counter
from html import escape

import frappe
from frappe import _
from frappe.utils import cint, flt, format_datetime, formatdate, now_datetime, strip_html

from construction_management.dpr_bot import checks, engine, form_data

REPORT = engine.REPORT
DPR = "Daily Progress Record"
DAY_HOURS = 8
WAITING, APPROVED = "Waiting", "Approved"
ATTENDANCE, WORK = "attendance", "dpr"
STATUS = {ATTENDANCE: "attendance_status", WORK: "dpr_status"}
APPROVERS = {ATTENDANCE: "attendance_approvers", WORK: "dpr_approvers"}
ATTENDANCE_KEYS = {
	"workers", "labour_worked", "subcontractor_workers", "staff_on_site", "day_in", "day_out", "night_in", "night_out",
}  # fmt: skip


# ---------------------------------------------------------------- who may do what


def approvers(part: str) -> list[str]:
	return [r.user for r in engine.get_settings().get(APPROVERS[part]) or [] if r.user]


def can_approve(part: str, user: str | None = None) -> bool:
	"""The approvers in DPR Bot Settings; CEO and System Manager when they are away."""
	user = user or frappe.session.user
	return (
		user == "Administrator"
		or user in approvers(part)
		or bool({"System Manager", "CEO"}.intersection(frappe.get_roles(user)))
	)


def editable_parts(report) -> set[str]:
	"""Parts of a sent report this user may still change. The engineer: none."""
	parts = set()
	if can_approve(ATTENDANCE):
		parts.add(ATTENDANCE)
	if can_approve(WORK) and report.get("dpr_status") != APPROVED:
		parts.add(WORK)
	return parts


def allowed_data(report, data: dict) -> dict:
	"""Refuse changes to a sent report outside the user's part."""
	parts = editable_parts(report)
	for key in data:
		if key == "answers":
			continue
		if (ATTENDANCE if key in ATTENDANCE_KEYS else WORK) not in parts:
			frappe.throw(_("This report was sent for approval and can no longer be changed."), frappe.PermissionError)
	return data


def for_form(report) -> dict:
	from construction_management.dpr_bot import checkins

	sent = report.status == "Submitted"
	parts = editable_parts(report) if sent else set()
	return {
		"attendance_status": report.get("attendance_status") or "",
		"dpr_status": report.get("dpr_status") or "",
		"attendance_by": engine._full_name(report.attendance_approved_by) if report.get("attendance_approved_by") else None,
		"dpr_by": engine._full_name(report.dpr_approved_by) if report.get("dpr_approved_by") else None,
		"approvers": {part: [engine._full_name(u) for u in approvers(part)] for part in STATUS},
		"approve_attendance": sent and ATTENDANCE in parts,
		"approve_dpr": sent and WORK in parts,
		"checkin_people": len({c.employee for c in checkins.made(report)}) if ATTENDANCE in parts else 0,
		"history": history(report) if sent else [],
	}


# ---------------------------------------------------------------- record of edits


def snapshot(report) -> dict:
	"""{what: value} of everything an approver can change, to describe an edit."""
	out = {}
	for w in report.get("workers") or []:
		status = f"{_('Moved to')} {w.moved_to}" if w.status == "Moved" else w.status
		times = " ".join(t for t in (form_data.hhmm(w.get("time_in")), form_data.hhmm(w.get("time_out"))) if t)
		if flt(w.get("extra_hours")):
			times += f" +{flt(w.extra_hours):g} h"
		out[f"{w.employee_name} ({w.get('staff_role') or w.get('shift') or 'Day'})"] = f"{status} {times.strip()}".strip()
	for field in ("day_in", "day_out", "night_in", "night_out"):
		out[report.meta.get_label(field)] = form_data.hhmm(report.get(field)) or "-"
	for field in ("subcontractor_workers", "staff_on_site", "remarks"):
		out[report.meta.get_label(field)] = str(report.get(field) or "-")
	sites = form_data.site_names(report.project) if report.get("work_items") else {}
	for row in report.get("work_items") or []:
		number = form_data.activity(row)
		again = f" ({_('activity {0}').format(number)})" if number > 1 else ""
		out[f"{row.label} / {sites.get(row.project_site, '-')}{again}"] = f"{flt(row.qty):g} {row.unit or ''}".strip()
	for m in report.get("materials") or []:
		if m.source != "Issued in ERP":
			key = f"{m.item_name} / {sites.get(m.project_site, '-')}"
			out[key] = f"{flt(m.qty) + flt((out.get(key) or '0').split()[0]):g} {m.uom or ''}".strip()
	return out


def record_edit(report, before: dict) -> None:
	after = snapshot(report)
	changes = [
		f"{key}: {before.get(key, _('not there'))} → {after.get(key, _('removed'))}"
		for key in dict.fromkeys([*before, *after])
		if before.get(key) != after.get(key)
	]
	if changes:
		report.add_comment("Edit", "<br>".join(escape(c) for c in changes))


def history(report) -> list[dict]:
	return [
		{"by": engine._full_name(c.owner), "at": str(c.creation)[:16], "text": strip_html((c.content or "").replace("<br>", "\n"))}
		for c in frappe.get_all(
			"Comment",
			filters={"reference_doctype": REPORT, "reference_name": report.name, "comment_type": "Edit"},
			fields=["owner", "creation", "content"],
			order_by="creation desc",
			limit=20,
		)
	]


# ---------------------------------------------------------------- people moved to another site


def moves(report) -> dict:
	return {(w.employee, w.get("shift") or "Day"): w.moved_to for w in report.get("workers") or [] if w.status == "Moved" and w.moved_to}


def sync_moves(report, before: dict | None = None) -> None:
	"""Bring the other sites' sent reports in line with this one. Pending ones read the moves when they are opened."""
	now = moves(report)
	rows = {(w.employee, w.get("shift") or "Day"): w for w in report.get("workers") or []}
	changed = {k: (old, now.get(k)) for k, old in (before or {}).items() if now.get(k) != old}
	changed.update({k: ((before or {}).get(k), new) for k, new in now.items() if (before or {}).get(k) != new})
	for key, (old, new) in changed.items():
		if old:
			_leave_site(report, old, key)
		if new:
			_join_site(report, new, rows[key])


def _sent_report(project: str, day):
	name = frappe.db.get_value(REPORT, {"project": project, "report_date": day, "status": "Submitted"})
	return frappe.get_doc(REPORT, name, for_update=True) if name else None


def _leave_site(report, project: str, key: tuple) -> None:
	other = _sent_report(project, report.report_date)
	if not other:
		return
	keep = [w for w in other.workers if not ((w.employee, w.shift or "Day") == key and w.moved_from == report.project)]
	if len(keep) != len(other.workers):
		before = snapshot(other)
		other.set("workers", keep)
		_save_other(other, before)


def _join_site(report, project: str, worker) -> None:
	other = _sent_report(project, report.report_date)
	if not other:
		return
	before = snapshot(other)
	shift = worker.get("shift") or "Day"
	row = next((w for w in other.workers if w.employee == worker.employee and (w.shift or "Day") == shift), None)
	if row and row.status == "Present":
		return
	if row:
		row.update({"status": "Present", "moved_to": None})
	else:
		other.append(
			"workers",
			{
				"employee": worker.employee, "employee_name": worker.employee_name, "designation": worker.designation,
				"shift": shift, "status": "Present", "moved_from": report.project,
			},
		)  # fmt: skip
	_save_other(other, before)


def _save_other(other, before: dict) -> None:
	other.labour_worked = form_data.present_count(other)
	if other.attendance_status == APPROVED:
		# Its people changed, so it needs a new look
		other.update({"attendance_status": WAITING, "attendance_approved_by": None, "attendance_approved_at": None})
	other.save(ignore_permissions=True)
	record_edit(other, before)


# ---------------------------------------------------------------- draft DPRs


def sync_drafts(report, removed: set | None = None) -> None:
	"""One draft DPR per BOQ line. A line whose draft cannot be saved (e.g. short stock) keeps the reason."""
	for name in removed or ():
		if frappe.db.get_value(DPR, name, "docstatus") == 0:
			frappe.delete_doc(DPR, name, ignore_permissions=True)
	linked = [r.dpr for r in report.get("work_items") or [] if r.dpr]
	for row in report.get("work_items") or []:
		state = frappe.db.get_value(DPR, row.dpr, "docstatus") if row.dpr else None
		if state == 1 or (state == 0 and row.dpr_existing):
			continue
		if state != 0:
			row.update({"dpr": None, "dpr_existing": 0})
		row.dpr_note = None
		if flt(row.qty) <= 0:
			continue
		# A further activity is meant as a DPR of its own
		if not row.dpr and form_data.activity(row) == 1:
			other = _entered_separately(report, row, linked)
			if other:
				linked.append(other.name)
				row.update({"dpr": other.name, "dpr_existing": 1})
				row.dpr_note = _("Already entered as {0} with quantity {1}. No second DPR was made.").format(
					other.name, f"{flt(other.area_covered):g}"
				)
				continue
		_attempt(row, lambda row=row: _write_draft(report, row))
	_store_lines(report)


def _entered_separately(report, row, linked: list):
	rows = frappe.get_all(
		DPR,
		filters={
			"project": report.project, "date": report.report_date, "boq_item": row.boq_item, "docstatus": ["<", 2],
			"project_sites": row.project_site or ["is", "not set"], "name": ["not in", linked or [""]],
		},
		fields=["name", "area_covered"],
		order_by="docstatus desc",
		limit=1,
	)  # fmt: skip
	return rows[0] if rows else None


def _attempt(row, action) -> bool:
	"""Run ``action`` for one line; on failure undo it and keep the message on the line."""
	messages = len(frappe.local.message_log)
	frappe.db.savepoint("dpr_line")
	try:
		action()
		row.dpr_note = None
		return True
	except Exception as e:
		frappe.db.rollback(save_point="dpr_line")
		if not isinstance(e, frappe.ValidationError):
			frappe.log_error(title=f"Site report DPR failed: {row.parent}")
		del frappe.local.message_log[messages:]
		row.dpr_note = strip_html(str(e).replace("<br>", " ")).strip()[:500] or _("The DPR could not be saved.")
		return False


def _write_draft(report, row) -> None:
	doc = frappe.get_doc(DPR, row.dpr) if row.dpr else frappe.new_doc(DPR)
	warehouse = frappe.db.get_value("Project", report.project, "site_location") or frappe.db.get_value(
		"Warehouse", {"warehouse_name": report.project}
	)
	mine = [m for m in report.materials if m.source != "Issued in ERP" and _same_line(m, row) and flt(m.qty) > 0]
	unlisted = [f"{m.item_name} {flt(m.qty):g} {m.uom or ''}".strip() for m in mine if not m.item_code]
	remarks = [_("Site report {0}").format(report.name), (report.remarks or "").strip()]
	if form_data.activity(row) > 1:
		remarks.insert(1, _("Activity {0}").format(form_data.activity(row)))
	if cint(row.get("people_said")):
		remarks.append(_("People on this work: {0}").format(cint(row.people_said)))
	if unlisted:
		remarks.append(_("Material not in the item list: {0}").format(", ".join(unlisted)))
	doc.update(
		{
			"naming_series": "DPR-.YYYY.-",
			"project": report.project,
			"date": report.report_date,
			"boq_item": row.boq_item,
			"bill_no": frappe.db.get_value("BOQ Item", row.boq_item, "parent_bill"),
			"project_sites": row.project_site,
			"warehouse": warehouse,
			"area_covered": flt(row.qty),
			"remarks": "\n".join(r for r in remarks if r),
		}
	)
	# Shown with its cost, but a DPR posts no journal entry for labour
	doc.set("employees", dpr_employees(report, row))
	doc.set("absent_employees", [{"employee": w.employee} for w in form_data.labourers(report, "Absent")])
	doc.set(
		"materials",
		[
			{"item_code": m.item_code, "warehouse": warehouse, "project_sites": row.project_site, "qty": flt(m.qty)}
			for m in mine
			if m.item_code
		],
	)
	doc.flags.from_site_report = True
	doc.save(ignore_permissions=True)
	row.dpr = doc.name


def people_on(report, row) -> list[str]:
	"""Our labour on one BOQ line: the people named for it, else everybody present."""
	present = [w.employee for w in form_data.labourers(report)]
	away = {w.employee for w in report.get("workers") or []} - {w.employee for w in report.get("workers") or [] if w.status == "Present"}
	return [e for e in (row.get("workers") or "").splitlines() if e not in away] or present


def dpr_employees(report, row) -> list[dict]:
	"""The Employees of a line's DPR. A day is 8 hours, as in Bulk DPR Entry, plus the overtime.

	Somebody on several DPRs of the day has the hours shared between them, else one day would count twice.
	"""
	lines = Counter(e for r in report.get("work_items") or [] if flt(r.qty) > 0 for e in people_on(report, r))
	extra = {}
	for w in form_data.labourers(report):
		extra[w.employee] = extra.get(w.employee, 0) + flt(w.get("extra_hours"))
	return [
		{"employee": e, "hours": flt((DAY_HOURS + extra.get(e, 0)) / max(lines[e], 1), 2)}
		for e in dict.fromkeys(people_on(report, row))
	]


def _same_line(child, row) -> bool:
	return form_data.line_key(child) == form_data.line_key(row)


def _store_lines(report) -> None:
	for row in report.get("work_items") or []:
		frappe.db.set_value(
			row.doctype, row.name, {"dpr": row.dpr, "dpr_existing": row.dpr_existing, "dpr_note": row.dpr_note},
			update_modified=False,
		)  # fmt: skip


def submit_drafts(report) -> bool:
	"""Submit the drafts as the approver (stock is issued here). True when every line has a submitted DPR."""
	for row in report.get("work_items") or []:
		if not row.dpr or row.dpr_existing or row.dpr_note or frappe.db.get_value(DPR, row.dpr, "docstatus") != 0:
			continue

		def submit(name=row.dpr):
			doc = frappe.get_doc(DPR, name)
			doc.flags.from_site_report = True
			doc.submit()

		_attempt(row, submit)
	_store_lines(report)
	return all_submitted(report)


def all_submitted(report) -> bool:
	names = [r.dpr for r in report.get("work_items") or []]
	return all(names) and frappe.db.count(DPR, {"name": ["in", names or [""]], "docstatus": 1}) == len(names)


def set_approved(report, part: str, approved: bool = True) -> None:
	report.db_set(
		{
			STATUS[part]: APPROVED if approved else WAITING,
			f"{part}_approved_by": frappe.session.user if approved else None,
			f"{part}_approved_at": now_datetime() if approved else None,
		}
	)


def on_dpr_change(doc, method=None) -> None:
	"""A DPR of a site report was edited, submitted, cancelled or deleted in the ERP (e.g. Bulk DPR Entry)."""
	if doc.flags.from_site_report:
		return
	line = frappe.db.get_value(
		"Site Daily Report Work", {"dpr": doc.name}, ["name", "parent", "dpr_existing"], as_dict=True
	)
	if not line or not frappe.db.exists(REPORT, line.parent):
		return
	report = frappe.get_doc(REPORT, line.parent)
	row = next(r for r in report.work_items if r.name == line.name)
	if method in ("on_cancel", "on_trash"):
		row.update({"dpr": None, "dpr_existing": 0})
		row.dpr_note = _("{0} was cancelled or deleted.").format(doc.name)
		_store_lines(report)
		set_approved(report, WORK, False)
		return
	if not line.dpr_existing:
		_copy_from_dpr(report, row, doc)
	if all_submitted(report):
		set_approved(report, WORK)


def _copy_from_dpr(report, row, doc) -> None:
	before = snapshot(report)
	keep = [m for m in report.materials if m.source == "Issued in ERP" or not m.item_code or not _same_line(m, row)]
	number = form_data.activity(row)
	if (row.project_site or None) != (doc.project_sites or None):
		number = next_activity(report, row.boq_item, doc.project_sites)
	for child in [*report.materials, *report.photos]:
		if _same_line(child, row):
			child.update({"project_site": doc.project_sites, "activity": number})
	row.update({"qty": flt(doc.area_covered), "project_site": doc.project_sites, "activity": number, "dpr_note": None})
	people = [e.employee for e in doc.employees]
	if set(people) != set(people_on(report, row)):
		row.workers = "\n".join(people)  # corrected on the DPR: the next update of the draft keeps them
	report.set("materials", keep)
	for m in doc.materials:
		report.append(
			"materials",
			{
				"item_code": m.item_code,
				"item_name": frappe.db.get_value("Item", m.item_code, "item_name"),
				"uom": frappe.db.get_value("Item", m.item_code, "stock_uom"),
				"qty": m.qty, "source": "Reported by site", "boq_item": row.boq_item, "project_site": doc.project_sites,
				"activity": number,
			},
		)  # fmt: skip
	report.save(ignore_permissions=True)
	record_edit(report, before)


def next_activity(report, boq_item: str, project_site: str | None) -> int:
	taken = [
		form_data.activity(r)
		for r in report.get("work_items") or []
		if (r.boq_item, r.project_site or None) == (boq_item, project_site or None)
	]
	return max(taken, default=0) + 1


def other_dprs(report) -> list[dict]:
	"""DPRs submitted for this project and day that are not a line of this report."""
	linked = [r.dpr for r in report.get("work_items") or [] if r.get("dpr")]
	return frappe.get_all(
		DPR,
		filters={"project": report.project, "date": report.report_date, "docstatus": 1, "name": ["not in", linked or [""]]},
		fields=["name", "boq_item", "project_sites as project_site", "area_covered as qty"],
		order_by="creation asc",
	)


def approved_lines(report) -> dict:
	"""{DPR: (quantity, site, materials)} of the lines whose DPR is already submitted."""
	names = [r.dpr for r in report.get("work_items") or [] if r.dpr]
	done = set(frappe.get_all(DPR, filters={"name": ["in", names or [""]], "docstatus": 1}, pluck="name"))
	return {
		r.dpr: (
			flt(r.qty),
			r.project_site,
			sorted((m.item_code or m.item_name, flt(m.qty)) for m in report.materials if m.source != "Issued in ERP" and _same_line(m, r)),
		)
		for r in report.work_items
		if r.dpr in done
	}


def check_approved_lines(report, before: dict) -> None:
	after = approved_lines(report)
	for name, line in before.items():
		if after.get(name) != line:
			frappe.throw(_("{0} is already approved. Cancel it in the ERP first to change this line.").format(name))


# ---------------------------------------------------------------- telling the approvers


def suggestions(report) -> list[str]:
	"""BOQ items and materials the bot chose by itself, which the approver has to check."""
	return [
		f"{row.get('said') or '-'} → {row.get('label') or row.get('item_name')}"
		for row in [*(report.get("work_items") or []), *(report.get("materials") or [])]
		if cint(row.get("suggested"))
	]


def message_starts(part: str) -> tuple[str, str]:
	"""How the message to an approver starts, before and after the approval."""
	if part == ATTENDANCE:
		return _("Attendance to approve"), _("Attendance approved")
	return _("DPR to approve"), _("DPR approved")


def approver_message(report, part: str) -> str:
	"""What an approver is told about one part of a report, as it stands now (see chat_status.py)."""
	to_approve, approved = message_starts(part)
	about = f"<strong>{escape(engine._project_label(report.project))}</strong>, {formatdate(report.report_date)}."
	if part == ATTENDANCE:
		counts = form_data.counts(report)
		about += " " + _("{0} present, {1} absent, {2} moved.").format(counts["Present"], counts["Absent"], counts["Moved"])
		if (report.work_done or "").startswith(checks.NO_WORK):
			about += f" {escape(report.work_done)}."
	else:
		names = [r.dpr for r in report.get("work_items") or []]
		about += " " + _("{0} BOQ item(s).").format(len(names))
		ready = frappe.db.count(DPR, {"name": ["in", [n for n in names if n] or [""]], "docstatus": 1})
		if ready and report.get(STATUS[part]) != APPROVED:
			about += " " + _("{0} already approved, {1} to approve.").format(ready, len(names) - ready)
		matched = len(suggestions(report))
		if matched:
			about += " " + _("Please check {0} match(es) the bot made by itself.").format(matched)
		differences = form_data.stock_differences(report)
		if differences:
			about += " ⚠️ " + _("Site stock differs: {0}.").format(escape("; ".join(differences[:5])))
	done = report.get(STATUS[part]) == APPROVED
	if done:
		by, at = report.get(f"{part}_approved_by"), report.get(f"{part}_approved_at")
		who = f" {_('by')} {escape(engine._full_name(by))}" if by else ""
		when = f", {format_datetime(at, 'dd-MM-yyyy HH:mm')}" if at else ""
		text = f"✅ {approved}{who}{when}: {about}"
	else:
		text = f"{to_approve}: {about}"
	links = engine._form_link(report.name, _("Open the DPR") if done else _("Open and approve"))
	if part == ATTENDANCE:
		links += f' · <a href="{escape(engine.attendance_url(report.report_date))}">{escape(_("All sites of the day"))}</a>'
	return f"<p>{text}</p><p>👉 {links}</p>"


def notify(report, parts=(ATTENDANCE, WORK)) -> None:
	"""A personal message from the bot to each approver. Never stops the report."""
	if not engine.ready():
		return
	for part in parts:
		text = approver_message(report, part)
		for user in approvers(part):
			try:
				with engine.as_bot_runner():
					from construction_management.ai_employees.raven import dm

					dm(engine.get_bot(engine.get_settings()), user, text)
			except Exception:
				frappe.log_error(title=f"DPR Assistant: could not tell {user} about {report.name}")
