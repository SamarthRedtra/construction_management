# Copyright (c) 2026, Construction Management
# License: MIT

"""What the DPR Assistant checks in a submitted site report, the way a site controller would.

Each check compares today's report with the project's own recent history (ERP material issues and
earlier site reports). A check is a Question (the engineer is asked why, the answer is kept), a
Warning (shown to the engineer and the CEO) or Info.
"""

from __future__ import annotations

import re
from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, fmt_money, formatdate, getdate, now_datetime

QUESTION, WARNING, INFO = "Question", "Warning", "Info"
REPORT = "Site Daily Report"
MIN_HISTORY_DAYS = 3  # below this the project has too little history to call anything unusual
NO_WORK = "No work today"  # how the work of a day without any begins (conversation.py)
# A day without work needs no answer to these
IDLE = {"labour-roster", "no-photos", "short-work-done", "same-work-done", "no-material"}
SIMILAR = 0.5  # word overlap for "the same blocker again"


def _norm(text) -> str:
	return re.sub(r"\s+", " ", (text or "").strip().lower())


def _words(text) -> set[str]:
	return {w for w in re.findall(r"[a-z0-9]+", _norm(text)) if len(w) > 2}


def similar(a, b) -> bool:
	wa, wb = _words(a), _words(b)
	if not wa or not wb:
		return False
	return len(wa & wb) / len(wa | wb) >= SIMILAR


def _qty(value) -> str:
	value = flt(value, 2)
	return str(int(value)) if value == int(value) else f"{value:g}"


def material_key(line) -> str:
	return line.get("item_code") or "name:" + _norm(line.get("item_name"))


def settings_values(settings) -> frappe._dict:
	return frappe._dict(
		ask=cint(settings.get("ask_for_explanations")) if settings.get("ask_for_explanations") is not None else 1,
		days=cint(settings.get("baseline_days")) or 14,
		factor=flt(settings.get("spike_factor")) or 2.0,
		tolerance=cint(settings.get("roster_tolerance_percent")) if settings.get("roster_tolerance_percent") is not None else 20,
	)


# ---------------------------------------------------------------- history


def today_materials(report) -> dict[str, dict]:
	out: dict[str, dict] = {}
	for line in report.get("materials") or []:
		key = material_key(line)
		row = out.setdefault(
			key, {"label": line.get("item_name") or line.get("item_code"), "item_code": line.get("item_code"),
				"qty": 0.0, "erp_qty": 0.0, "site_qty": 0.0, "loose_qty": 0.0, "uom": line.get("uom"), "bot_match": True}
		)
		# The product was picked (or not found) by the chat; the engineer only wrote what "said" has
		if not (line.get("said") and (cint(line.get("suggested")) or not line.get("item_code"))):
			row["bot_match"] = False
		elif row["bot_match"]:
			row["label"] = re.sub(r"\s+\d.*$", "", line.get("said"))  # "membrane 5 rolls" is about the membrane
		row["qty"] += flt(line.get("qty"))
		if line.get("source") == "Issued in ERP":
			row["erp_qty"] += flt(line.get("qty"))
		else:
			row["site_qty"] += flt(line.get("qty"))
			if not line.get("boq_item"):  # the DPR issues the material of a BOQ line
				row["loose_qty"] += flt(line.get("qty"))
	return out


def material_history(project: str, day, days: int) -> tuple[dict[str, dict], set]:
	"""Daily quantity per material over the window before ``day``, from ERP issues and site reports.

	Returns ({key: {date: qty}}, {dates with any consumption}).
	"""
	start, end = add_days(day, -days), add_days(day, -1)
	per_item: dict[str, dict] = defaultdict(lambda: defaultdict(float))
	active: set = set()

	se = frappe.qb.DocType("Stock Entry")
	sed = frappe.qb.DocType("Stock Entry Detail")
	rows = (
		frappe.qb.from_(sed)
		.join(se)
		.on(se.name == sed.parent)
		.select(se.posting_date, sed.item_code, sed.transfer_qty)
		.where(se.docstatus == 1)
		.where(se.purpose == "Material Issue")
		.where(se.posting_date[start:end])
		.where((se.project == project) | (sed.project == project))
		.run(as_dict=True)
	)
	for r in rows:
		per_item[r.item_code][getdate(r.posting_date)] += flt(r.transfer_qty)
		active.add(getdate(r.posting_date))

	site_rows = frappe.db.sql(
		"""select r.report_date, m.item_code, m.item_name, m.qty
		from `tabSite Daily Report Material` m join `tabSite Daily Report` r on r.name = m.parent
		where r.project = %s and r.status = 'Submitted' and r.report_date between %s and %s
		and m.source = 'Reported by site'""",
		(project, start, end),
		as_dict=True,
	)
	for r in site_rows:
		per_item[material_key(r)][getdate(r.report_date)] += flt(r.qty)
		active.add(getdate(r.report_date))
	return per_item, active


def previous_reports(project: str, day, limit: int = 10) -> list:
	return frappe.get_all(
		REPORT,
		filters={"project": project, "report_date": ["<", getdate(day)], "status": "Submitted"},
		fields=["name", "report_date", "work_done", "blockers", "needs_from_office", "total_overheads", "labour_worked"],
		order_by="report_date desc",
		limit_page_length=limit,
	)


def overhead_history(project: str, day, days: int) -> list[float]:
	rows = frappe.get_all(
		REPORT,
		filters={
			"project": project,
			"status": "Submitted",
			"report_date": ["between", [add_days(day, -days), add_days(day, -1)]],
			"total_overheads": [">", 0],
		},
		pluck="total_overheads",
	)
	return [flt(v) for v in rows]


# ---------------------------------------------------------------- checks


def run_checks(report, settings) -> list[dict]:
	cfg = settings_values(settings)
	day = getdate(report.report_date)
	checks: list[dict] = []

	idle = (report.work_done or "").startswith(NO_WORK) and not report.get("work_items")

	def add(key, check, severity, detail, question=None):
		if idle and key in IDLE:
			return
		checks.append(
			{
				"key": key,
				"check": check,
				"severity": severity,
				"detail": detail,
				"question": question if (question and cfg.ask) else None,
				"needs_answer": 1 if (question and cfg.ask) else 0,
			}
		)

	roster = cint(report.roster_workers)
	worked = cint(report.labour_worked) + cint(report.subcontractor_workers)

	# Manpower against the roster
	people = report.get("workers") or []
	here = {w.get("employee") for w in people if w.get("status") == "Present"}
	away = {w.get("employee"): w for w in people if w.get("status") in ("Absent", "Moved") and w.get("employee") not in here}
	absent = [w for w in away.values() if w.get("status") == "Absent"]
	if absent:
		names = ", ".join(w.get("employee_name") or w.get("employee") for w in absent[:15])
		many = not idle and roster and len(absent) > cfg.tolerance / 100 * roster
		add("absent", _("Absent workers"), WARNING if many else INFO, _("{0} absent: {1}").format(len(absent), names))
	# People marked absent or moved already explain their part of the difference
	if roster and abs(worked + len(away) - roster) > cfg.tolerance / 100 * roster:
		direction = _("more") if worked > roster else _("fewer")
		add(
			"labour-roster",
			_("Labour vs roster"),
			QUESTION,
			_("Labour entered is {0}, the Daily Roster has {1} ({2} {3}).").format(worked, roster, abs(worked - roster), direction),
			_("Why is the labour different from the Daily Roster?"),
		)

	# Evidence and description
	if not report.get("photos"):
		add("no-photos", _("No photos"), WARNING, _("No site photos attached."))
	if not report.get("work_items") and len((report.work_done or "").strip()) < 20:
		add("short-work-done", _("Work done"), WARNING, _("Work done is very short; describe what was completed today."))

	previous = previous_reports(report.project, day)
	if previous and _norm(report.work_done) and _norm(report.work_done) == _norm(previous[0].work_done):
		add(
			"same-work-done",
			_("Work done copied"),
			QUESTION,
			_("Work done is exactly the same as on {0}.").format(formatdate(previous[0].report_date)),
			_("Is this really the same work as last time? What changed on site today?"),
		)

	# Material
	materials = today_materials(report)
	if worked and not materials and not (report.blockers or "").strip():
		add(
			"no-material",
			_("No material"),
			QUESTION,
			_("{0} workers on site but no material consumed and no remark.").format(worked),
			_("What did the team work on without using material?"),
		)
	history, active_days = material_history(report.project, day, cfg.days)
	enough_history = len(active_days) >= MIN_HISTORY_DAYS
	for key, today in materials.items():
		qty = today["qty"]
		if qty <= 0:
			continue
		uom = today.get("uom") or ""
		used = history.get(key) or {}
		if used and len(used) >= 2:
			average = sum(used.values()) / len(used)
			if average > 0 and qty > cfg.factor * average and qty - average >= 1:
				add(
					f"material-spike:{key}",
					_("Material above usual"),
					QUESTION,
					_("{0}: {1} {2} today, usually {3} {2} a day ({4} days in the last {5}); {6}x the usual.").format(
						today["label"], _qty(qty), uom, _qty(average), len(used), cfg.days, _qty(qty / average)
					),
					_("Why was this much {0} needed today?").format(today["label"]),
				)
		elif not used and enough_history and not today["bot_match"]:  # the approver checks the bot's own choice
			add(
				f"material-new:{key}",
				_("New material"),
				QUESTION,
				_("{0}: {1} {2} today; not used on this project in the last {3} days.").format(
					today["label"], _qty(qty), uom, cfg.days
				),
				_("What is the {0} used for?").format(today["label"]),
			)
		if today["loose_qty"] > 0 and today.get("item_code") and today["erp_qty"] < today["loose_qty"]:
			add(
				f"not-issued:{key}",
				_("Not issued in ERP"),
				WARNING,
				_("{0}: {1} {2} used on site but not issued in the ERP; site stock will not match.").format(
					today["label"], _qty(today["loose_qty"] - today["erp_qty"]), uom
				),
			)
		elif today["site_qty"] > 0 and not today.get("item_code"):
			add(
				f"unknown-item:{key}",
				_("Material not in item list"),
				INFO,
				_("{0} is not an item in the ERP.").format(today["label"]),
			)

	# Overheads
	total = sum(flt(o.amount) for o in report.get("overheads") or [])
	past = overhead_history(report.project, day, cfg.days)
	if total > 0 and len(past) >= 2:
		average = sum(past) / len(past)
		if average > 0 and total > cfg.factor * average:
			add(
				"overheads-spike",
				_("Overheads above usual"),
				QUESTION,
				_("Overheads AED {0} today, usually AED {1} a day; {2}x the usual.").format(
					fmt_money(total, 2), fmt_money(average, 2), _qty(total / average)
				),
				_("Why were the overheads this high today?"),
			)

	# The same problem again and again
	for field, label in (("blockers", _("Blocker")), ("needs_from_office", _("Need from office"))):
		text = (report.get(field) or "").strip()
		if not text:
			continue
		streak = []
		for prev in previous:
			if similar(text, prev.get(field)):
				streak.append(prev)
			else:
				break
		if len(streak) >= 2:
			add(
				f"repeated-{field}",
				_("{0} not solved").format(label),
				WARNING,
				_("Reported again, {0} reports in a row since {1}: {2}").format(
					len(streak) + 1, formatdate(streak[-1].report_date), text[:200]
				),
			)
	return checks


def refresh(report, settings, answers: dict | None = None, user: str | None = None) -> list[dict]:
	"""Recompute the report's checks, keeping answers and asked questions, and taking form answers.

	A form answer to a question the bot already asked in Raven is left in
	``report.flags.question_answers`` for the API to record through the question (so it is judged,
	and the CEO is told if it had been escalated). Other form answers are judged here.
	"""
	from construction_management.ai_employees.questions import judge

	kept = {row.key: row for row in report.get("checks") or [] if row.get("answer") or row.get("question_ref")}
	answers = {k: (v or "").strip() for k, v in (answers or {}).items()}
	report.flags.question_answers = []
	rows = []
	for check in run_checks(report, settings):
		old = kept.get(check["key"])
		if old:
			check.update(
				answer=old.answer, answered_by=old.answered_by, answered_at=old.answered_at,
				answer_status=old.answer_status, question_ref=old.question_ref,
			)
		new = answers.get(check["key"])
		if new and new != (check.get("answer") or "").strip():
			if check.get("question_ref"):
				report.flags.question_answers.append((check["question_ref"], new))
			else:
				status = "Not Clear" if judge(new, check.get("question") or "") else "Answered"
				check.update(
					answer=new[:1000], answered_by=user or frappe.session.user, answered_at=now_datetime(),
					answer_status=status,
				)
		rows.append(check)
	report.set("checks", rows)
	report.quality_flags = "\n".join(c["detail"] for c in rows if c["severity"] != INFO)
	return rows
