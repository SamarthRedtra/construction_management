# Copyright (c) 2026, Construction Management
# License: MIT

"""DPR Assistant: asks each active project's site engineer for the daily site report in the
project's Raven channel, follows up, and sends the CEO a daily summary.

Everything is driven by ``tick()`` (cron, every 5 minutes) and is idempotent: the state of each
project-day lives on its Site Daily Report, the CEO summary on DPR Bot Daily Summary.
``run_step()`` runs one step on demand (from Desk or Claude) without waiting for the clock.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, time
from html import escape

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	add_to_date,
	cint,
	flt,
	formatdate,
	get_time,
	get_url,
	getdate,
	now_datetime,
)

from construction_management.ai_employees import activity, questions
from construction_management.ai_employees.raven import as_bot_runner, post
from construction_management.ai_employees.raven import ensure_member as _ensure_member
from construction_management.ai_employees.raven import full_name as _full_name
from construction_management.ai_employees.raven import mentions as _mentions
from construction_management.dpr_bot import openrouter

SETTINGS = "DPR Bot Settings"
REPORT = "Site Daily Report"
SUMMARY = "DPR Bot Daily Summary"
#: The record of the bot. Chats, messages and settings point to it, so it stays; people see BOT_TITLE.
BOT_NAME = "DPR Assistant"
BOT_TITLE = "Aamaliya (Operations Bot)"
BOT_SHORT = "Aamaliya"
ENGINEER_ROLES = ("Engineer",)
ESCALATION_ROLES = ("Project Coordinator", "Operations Manager")
STEPS = ("ask", "follow_up", "ceo_report")
# Questions asked less than this before the CEO report wait for the next day's report.
ANSWER_GRACE_MINUTES = 60
EXPLAINED = ("Answered", "Resolved")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


# ---------------------------------------------------------------- settings


def combine_datetime(day, at) -> datetime:
	return datetime.combine(getdate(day), get_time(at))


def get_settings():
	return frappe.get_single(SETTINGS)


def parse_times(value: str | None) -> list[time]:
	"""'18:30, 20:00' -> [time(18, 30), time(20, 0)] (sorted, invalid parts rejected)."""
	times = []
	for part in re.split(r"[,\n;]+", value or ""):
		part = part.strip()
		if not part:
			continue
		if not re.fullmatch(r"\d{1,2}:\d{2}(:\d{2})?", part):
			frappe.throw(_("Times must look like 18:30, got {0}").format(part))
		times.append(get_time(part))
	return sorted(set(times))


def skip_days(settings) -> set[str]:
	days = {d.strip().lower() for d in re.split(r"[,\n;]+", settings.skip_days or "") if d.strip()}
	unknown = days - set(WEEKDAYS)
	if unknown:
		frappe.throw(_("Unknown day in Skip Days: {0}").format(", ".join(sorted(unknown))))
	return days


def is_skip_day(settings, day: date) -> bool:
	return WEEKDAYS[getdate(day).weekday()] in skip_days(settings)


def report_deadline(settings, day: date) -> datetime:
	return combine_datetime(getdate(day), get_time(settings.ceo_report_time or "21:00:00"))


def ready() -> bool:
	return (
		"raven" in frappe.get_installed_apps()
		and frappe.db.exists("DocType", "Raven Bot")
		and frappe.db.exists("DocType", REPORT)
	)


# ---------------------------------------------------------------- scheduler


def employee():
	from construction_management.dpr_bot.employee import DPRAssistant

	return DPRAssistant()


def tick(now=None) -> None:
	if not ready():
		return
	settings = get_settings()
	if not cint(settings.enabled):
		return
	now = now or now_datetime()
	today = now.date()
	mark_missed(today)
	if is_skip_day(settings, today):
		return
	deadline = report_deadline(settings, today)
	ask_at = combine_datetime(today, get_time(settings.ask_time or "17:00:00"))
	if ask_at <= now < deadline:
		ask(settings, today)
	follow_up(settings, today, now)
	if _by_chat(settings):
		from construction_management.dpr_bot import conversation

		conversation.retry_unread()
	if now >= deadline:
		ceo_report(settings, today)


def run_step(step: str, day=None, project: str | None = None) -> dict:
	"""Run one step now, ignoring the clock. Steps stay idempotent."""
	if step not in STEPS:
		frappe.throw(_("Step must be one of {0}").format(", ".join(STEPS)))
	if not ready():
		frappe.throw(_("Aamaliya needs Raven and the Site Daily Report DocType."))
	settings = get_settings()
	day = getdate(day) if day else getdate(now_datetime())
	if step == "ask":
		results = ask(settings, day, project=project, explicit=bool(project))
	elif step == "follow_up":
		results = follow_up(settings, day, now_datetime(), project=project, force=True)
	else:
		results = [ceo_report(settings, day, escalate_until=now_datetime())]
	return {"step": step, "date": str(day), "results": results}


# ---------------------------------------------------------------- eligibility


def roster_for(project: str, day) -> frappe._dict | None:
	"""Workers rostered for a project on a day (all non-cancelled rosters added up)."""
	if not frappe.db.exists("DocType", "Daily Roster"):
		return None
	rosters = frappe.get_all(
		"Daily Roster",
		filters={"project": project, "date": getdate(day), "docstatus": ["<", 2]},
		fields=["name", "engineer"]
		+ (["custom_total_workers"] if frappe.db.has_column("Daily Roster", "custom_total_workers") else []),
		order_by="creation asc",
	)
	if not rosters:
		return None
	workers = 0
	for roster in rosters:
		count = cint(roster.get("custom_total_workers"))
		if not count and frappe.db.exists("DocType", "Roster Employee Child"):
			count = frappe.db.count(
				"Roster Employee Child", {"parent": roster.name, "parenttype": "Daily Roster"}
			)
		workers += count
	return frappe._dict(
		name=rosters[0].name,
		workers=workers,
		engineers=[r.engineer for r in rosters if r.engineer],
	)


def eligible_projects(settings, day, project: str | None = None, explicit: bool = False) -> list[str]:
	if project:
		candidates = [project]
	elif cint(settings.pilot_mode):
		candidates = [row.project for row in settings.pilot_projects if row.project]
	else:
		candidates = frappe.get_all("Project", filters={"status": "Open"}, pluck="name", order_by="name")
	if not candidates:
		return []
	open_projects = set(
		frappe.get_all(
			"Project",
			filters={"name": ["in", candidates], "status": ["!=", "Cancelled"] if explicit else "Open"},
			pluck="name",
		)
	)
	projects = [p for p in dict.fromkeys(candidates) if p in open_projects]
	if cint(settings.require_roster) and not explicit:
		projects = [p for p in projects if roster_for(p, day)]
	return projects


# ---------------------------------------------------------------- people


def _employee_raven_user(employee: str) -> str | None:
	from construction_management.raven_integrations.project_channel import _resolve_raven_user_for_employee

	row = frappe.db.get_value(
		"Employee",
		employee,
		["name", "employee_name", "user_id", "company_email", "personal_email", "prefered_email"],
		as_dict=True,
	)
	return _resolve_raven_user_for_employee(row) if row else None


def _team_users(project_doc, roles) -> list[str]:
	users = []
	for row in project_doc.get("custom_project_team") or []:
		if row.get("role") in roles and row.get("employee"):
			user = _employee_raven_user(row.employee)
			if user and user not in users:
				users.append(user)
	return users


def engineers_for(project_doc, roster) -> list[str]:
	"""Team rows with role Engineer, else the roster's engineer, else the legacy project engineer."""
	users = _team_users(project_doc, ENGINEER_ROLES)
	if not users and roster:
		for employee in roster.engineers:
			user = _employee_raven_user(employee)
			if user and user not in users:
				users.append(user)
	legacy = project_doc.get("custom_project_engineer")
	if not users and legacy:
		user = _employee_raven_user(legacy)
		if user:
			users.append(user)
	return users


def escalation_users(project_doc) -> list[str]:
	return _team_users(project_doc, ESCALATION_ROLES)


# ---------------------------------------------------------------- messages


def get_bot(settings):
	return frappe.get_doc("Raven Bot", settings.bot or BOT_NAME)


def form_url(report_name: str) -> str:
	return get_url(f"/site-report/{report_name}")


def attendance_url(day) -> str:
	"""Page where the attendance approver sees every site of a day."""
	return get_url(f"/site-attendance?date={getdate(day)}")


def _project_label(project: str) -> str:
	values = frappe.db.get_value(
		"Project", project, ["project_name", "custom_project_short_name"], as_dict=True
	) if frappe.db.has_column("Project", "custom_project_short_name") else frappe.db.get_value(
		"Project", project, ["project_name"], as_dict=True
	)
	short = (values or {}).get("custom_project_short_name")
	return f"{project} {short or (values or {}).get('project_name') or ''}".strip()


def post_reply(bot, channel_id: str, parent: str | None, html: str) -> str:
	return post(bot, channel_id, html, parent)


def _by_chat(settings=None) -> bool:
	"""The report is taken by messages in the channel, so the bot sends no links to the form there."""
	from construction_management.dpr_bot import conversation

	return conversation.active(settings)


def _chat_link(report: str) -> str:
	"""Opens the report's thread in the personal chat of whoever clicks it (www/dpr_chat.py)."""
	return f'<p>👉 <a href="{escape(get_url(f"/dpr-chat?report={report}"))}">{escape(_("Open the chat with Aamaliya"))}</a></p>'


def _form_link(report_name: str, label: str) -> str:
	return f'<a href="{escape(form_url(report_name))}">{escape(label)}</a>'


def filled_line(report) -> str:
	"""Says that the DPR is filled, with its numbers and the link to open it."""
	names = [row.dpr for row in report.get("work_items") or [] if row.dpr]
	text = _("The DPR is filled") + (f": {escape(', '.join(dict.fromkeys(names)))}" if names else "")
	return f"<p>📄 {text}.<br>👉 {_form_link(report.name, _('Open the DPR'))}</p>"


# ---------------------------------------------------------------- ask


def ask(settings, day, project: str | None = None, explicit: bool = False) -> list[dict]:
	results = []
	for name in eligible_projects(settings, day, project, explicit):
		existing = frappe.db.get_value(REPORT, {"project": name, "report_date": getdate(day)}, ["name", "status", "ask_message"], as_dict=True)
		# A report the site opened by itself was not asked for yet: ask on the same report
		if existing and (existing.status != "Pending" or existing.ask_message):
			results.append({"project": name, "report": existing.name, "result": f"already asked ({existing.status})"})
			continue
		try:
			with as_bot_runner():
				results.append(_ask_project(settings, name, getdate(day)))
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"DPR Assistant: ask failed for {name}")
			results.append({"project": name, "result": "failed, see Error Log"})
	return results


def _ask_project(settings, project: str, day: date) -> dict:
	from construction_management.raven_integrations.project_channel import ensure_project_channel

	project_doc = frappe.get_doc("Project", project)
	channel_id = ensure_project_channel(project_doc)
	if not channel_id:
		return {"project": project, "result": "no Raven channel"}
	roster = roster_for(project, day)
	engineers = engineers_for(project_doc, roster)

	report = new_report(project, day, channel_id, roster, engineers)

	bot = get_bot(settings)
	_ensure_member(channel_id, bot.raven_user)
	for user in engineers:
		_ensure_member(channel_id, user)

	label = escape(_project_label(project))
	greeting = _mentions(engineers) or escape(_("Site team"))
	lines = [
		f"<p>{greeting} 👷 Please fill today's site report for <strong>{label}</strong> ({formatdate(day)}).</p>",
	]
	if roster:
		lines.append(f"<p>Daily Roster: <strong>{roster.workers}</strong> workers.</p>")
	lines.append(
		"<p>It takes 2 minutes: check who was present, select the BOQ service and site, and enter the quantity and material.</p>"
	)
	link = _form_link(report.name, _("Open today's site report"))
	lines.append(f"<p>👉 {link}</p>")
	if not engineers:
		lines.append("<p><em>No site engineer is set for this project (Project Team, role Engineer).</em></p>")
	if _by_chat(settings):
		from construction_management.dpr_bot import conversation

		lines = [
			f"<p>{greeting} 👷 {_('Time for the daily report of {0} ({1}).').format(f'<strong>{label}</strong>', formatdate(day))} "
			+ (_("I wrote to you in my chat, please answer there.") if engineers else _("No site engineer is set for this project (Project Team, role Engineer)."))
			+ "</p>" + _chat_link(report.name)
		]
	message = bot.send_message(channel_id, text="".join(lines))

	report.db_set({"ask_message": message, "asked_at": now_datetime()}, update_modified=False)
	if _by_chat(settings):
		conversation.start(report, engineers)
	activity.log(
		employee().key, "Asked for site report", f"{len(engineers)} engineer(s), roster {roster.workers if roster else 0}",
		project, (REPORT, report.name), engineers[0] if engineers else None, message,
	)
	return {"project": project, "report": report.name, "result": "asked", "engineers": engineers}


def new_report(project: str, day, channel_id: str | None, roster, engineers: list[str]):
	"""The day's report for the project, created when there is none."""
	existing = frappe.db.get_value(REPORT, {"project": project, "report_date": getdate(day)}, "name")
	if existing:
		return frappe.get_doc(REPORT, existing)
	return frappe.get_doc(
		{
			"doctype": REPORT,
			"project": project,
			"report_date": getdate(day),
			"status": "Pending",
			"roster": roster.name if roster else None,
			"roster_workers": roster.workers if roster else 0,
			"channel_id": channel_id,
			"engineer_users": "\n".join(engineers),
			"materials": issued_materials(project, day),
		}
	).insert(ignore_permissions=True)


def issued_materials(project: str, day) -> list[dict]:
	"""Material Issues posted in the ERP for this project on this day (prefills the form)."""
	se = frappe.qb.DocType("Stock Entry")
	sed = frappe.qb.DocType("Stock Entry Detail")
	rows = (
		frappe.qb.from_(sed)
		.join(se)
		.on(se.name == sed.parent)
		.select(se.name.as_("stock_entry"), sed.item_code, sed.item_name, sed.transfer_qty, sed.stock_uom)
		.where(se.docstatus == 1)
		.where(se.purpose == "Material Issue")
		.where(se.posting_date == getdate(day))
		.where((se.project == project) | (sed.project == project))
		.orderby(se.posting_time)
		.run(as_dict=True)
	)
	return [
		{
			"item_code": r.item_code,
			"item_name": r.item_name,
			"qty": flt(r.transfer_qty),
			"uom": r.stock_uom,
			"source": "Issued in ERP",
			"stock_entry": r.stock_entry,
		}
		for r in rows
	]


# ---------------------------------------------------------------- follow up


def follow_up(settings, day, now: datetime, project: str | None = None, force: bool = False) -> list[dict]:
	times = parse_times(settings.follow_up_times)
	due = sum(1 for t in times if combine_datetime(getdate(day), t) <= now)
	filters = {"report_date": getdate(day), "status": "Pending", "ask_message": ["is", "set"]}
	if project:
		filters["project"] = project
	results = []
	for name in frappe.get_all(REPORT, filters=filters, pluck="name", order_by="project"):
		report = frappe.get_doc(REPORT, name)
		target = cint(report.follow_ups_sent) + 1 if force else due
		if cint(report.follow_ups_sent) >= target:
			continue
		last = target >= len(times)
		try:
			with as_bot_runner():
				results.append(_follow_up_report(settings, report, target, last))
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"DPR Assistant: follow-up failed for {report.project}")
			results.append({"project": report.project, "result": "failed, see Error Log"})
	results.extend(_remind_open_questions(settings, day, now, times, project, force))
	return results


def _remind_open_questions(settings, day, now, times, project=None, force=False) -> list[dict]:
	"""One reminder, at the first follow-up time after the questions were asked."""
	due = [combine_datetime(day, t) for t in times if combine_datetime(day, t) <= now]
	if not due and not force:
		return []
	before = now if force else max(due)
	names = _report_names(day, project)
	if not names:
		return []
	return questions.remind(
		employee(), before=before, filters={"reference_doctype": REPORT, "reference_name": ["in", names]}
	)


def _report_names(day, project=None) -> list[str]:
	filters = {"report_date": getdate(day)}
	if project:
		filters["project"] = project
	return frappe.get_all(REPORT, filters=filters, pluck="name")


def _follow_up_report(settings, report, number: int, last: bool) -> dict:
	bot = get_bot(settings)
	engineers = [u for u in (report.engineer_users or "").splitlines() if u.strip()]
	label = escape(_project_label(report.project))
	who = _mentions(engineers) or escape(_("Site team"))
	escalate_to = []
	if last and cint(settings.escalate_on_last_follow_up) and not cint(report.escalated):
		escalate_to = [u for u in escalation_users(frappe.get_doc("Project", report.project)) if u not in engineers]
		for user in escalate_to:
			_ensure_member(report.channel_id, user)

	if number == 1:
		text = f"<p>{who} Reminder ⏰ today's site report for <strong>{label}</strong> is still pending.</p>"
	else:
		text = f"<p>{who} Still waiting for today's site report for <strong>{label}</strong> (reminder {number}).</p>"
	if escalate_to:
		text += f"<p>{_mentions(escalate_to)} please help make sure it is sent today.</p>"
	if _by_chat(settings):
		from construction_management.dpr_bot import conversation

		conversation.remind(report, engineers)
		text += _chat_link(report.name)
	else:
		text += f"<p>👉 {_form_link(report.name, _('Fill the site report'))}</p>"

	message = post_reply(bot, report.channel_id, report.ask_message, text)
	activity.log(
		employee().key, "Escalated to project team" if escalate_to else "Reminded",
		f"Site report reminder {number}", report.project, (REPORT, report.name),
		(escalate_to or engineers or [None])[0], message,
	)
	values = {"follow_ups_sent": number, "last_follow_up_at": now_datetime()}
	if escalate_to:
		values["escalated"] = 1
	report.db_set(values, update_modified=False)
	return {"project": report.project, "report": report.name, "result": f"follow-up {number}", "escalated_to": escalate_to}


# ---------------------------------------------------------------- submit


def acknowledge(report, first_submit: bool) -> None:
	"""Bot reply under the ask message once the engineer submits: thanks, questions, points to check."""
	if not first_submit or not report.channel_id or not ready():
		return
	from construction_management.dpr_bot import checks

	try:
		thanks = (
			f"<p>✅ Received, thank you {_mentions([report.submitted_by])}. "
			f"Labour {_labour(report)}"
			+ (f" + {cint(report.subcontractor_workers)} subcontractor" if cint(report.subcontractor_workers) else "")
			+ f", staff {cint(report.staff_on_site)}, {len(report.materials)} material line(s), "
			f"{len(report.photos)} photo(s).</p>{filled_line(report)}"
		)
		activity.log(
			employee().key, "Site report received", "on time" if cint(report.on_time) else "late",
			report.project, (REPORT, report.name), report.submitted_by, report.ask_message,
		)
		warnings = [c for c in report.checks if c.severity == checks.WARNING]
		outro = ""
		if warnings:
			outro = "<p>Please check:</p><ul>" + "".join(f"<li>{escape(c.detail)}</li>" for c in warnings) + "</ul>"
		if not ask_questions(report, thanks, outro, now=report.submitted_at):
			with as_bot_runner():
				link = f"<p>{_form_link(report.name, _('Open the report'))}</p>" if warnings and not _by_chat() else ""
				post_reply(get_bot(get_settings()), _answers_in(report), report.ask_message, thanks + outro + link)
	except Exception:
		frappe.log_error(title=f"DPR Assistant: acknowledgement failed for {report.name}")


def acknowledge_dpr(report, added: list) -> None:
	"""Bot reply when another DPR was added to a sent report: what it is, and what looks unusual now."""
	if not report.channel_id or not ready():
		return
	from construction_management.dpr_bot import form_data

	try:
		sites = form_data.site_names(report.project)
		items = "".join(
			f"<li>{escape(row.label)}: {flt(row.qty):g} {escape(row.unit or '')}"
			+ (f" ({escape(sites[row.project_site])})" if row.project_site in sites else "")
			+ (f", {_('activity {0}').format(form_data.activity(row))}" if form_data.activity(row) > 1 else "")
			+ "</li>"
			for row in added
		)
		who = escape(_full_name(frappe.session.user))
		text = f"<p>➕ {_('{0} added another DPR for {1}').format(who, formatdate(report.report_date))}:</p><ul>{items}</ul>"
		if not ask_questions(report, text):
			with as_bot_runner():
				post_reply(get_bot(get_settings()), report.channel_id, report.ask_message, text)
	except Exception:
		frappe.log_error(title=f"DPR Assistant: could not tell about the added DPR of {report.name}")


def ask_questions(report, intro_html: str = "", outro_html: str = "", now=None) -> int:
	"""Ask the engineer the report's questions that were not asked yet (first submit or after an edit)."""
	rows = [c for c in report.checks if cint(c.needs_answer) and not c.question_ref and c.answer_status != "Answered"]
	if not rows:
		return 0
	people = [report.submitted_by] if report.submitted_by else [u for u in (report.engineer_users or "").splitlines() if u]
	outro = outro_html or ""
	from construction_management.dpr_bot import chat, conversation

	by_chat = conversation.by_chat_with(report)
	if not _by_chat():
		outro += f"<p>Or answer in the form: {_form_link(report.name, _('open the report'))}</p>"
	result = questions.ask(
		employee(),
		channel_id=_answers_in(report),
		items=[{"key": c.key, "detail": c.detail, "question": c.question} for c in rows],
		asked_to=people,
		intro_html=intro_html or f"<p>{_mentions(people)} The updated report needs an explanation:</p>",
		outro_html=outro,
		how_html=f"<p>{_('Just type the reason here.') if len(rows) == 1 else _('Just type the reasons here (1. … 2. …).')}</p>" if by_chat else None,
		reply_to=report.ask_message,
		project=report.project,
		reference=(REPORT, report.name),
		now=now,
	)
	for row, name in zip(rows, result["questions"], strict=True):
		frappe.db.set_value(
			"Site Daily Report Check", row.name, {"question_ref": name, "answer_status": "Open"}, update_modified=False
		)
		row.question_ref, row.answer_status = name, "Open"
	report.db_set("questions_message", result["message"], update_modified=False)
	if by_chat:
		chat.expect_answers(by_chat, report.project, result["questions"], _answers_in(report))
	return len(rows)


def _answers_in(report) -> str:
	"""The channel to talk about a sent report: the engineer's thread about it when it came from there."""
	from construction_management.dpr_bot import conversation

	user = conversation.by_chat_with(report)
	return conversation.thread_for(report.name, user) if user else report.channel_id


def mirror_answer(question) -> None:
	"""Keep the report's check row in step with its question (answer and status)."""
	row = frappe.db.get_value("Site Daily Report Check", {"question_ref": question.name}, "name")
	if row:
		frappe.db.set_value(
			"Site Daily Report Check",
			row,
			{
				"answer": question.answer,
				"answered_by": question.answered_by,
				"answered_at": question.answered_at,
				"answer_status": question.status,
			},
			update_modified=False,
		)


# ---------------------------------------------------------------- CEO report


def mark_missed(today) -> int:
	names = frappe.get_all(
		REPORT, filters={"status": "Pending", "report_date": ["<", getdate(today)]}, pluck="name"
	)
	for name in names:
		frappe.db.set_value(REPORT, name, "status", "Missed", update_modified=False)
	if names:
		frappe.db.commit()
	return len(names)


def status_data(day, projects: list[str] | None = None) -> dict:
	"""Per-project DPR status for one day (used by the CEO report and by Claude)."""
	settings = get_settings()
	day = getdate(day)
	filters = {"report_date": day}
	if projects is not None:
		filters["project"] = ["in", projects or [""]]
	reports = frappe.get_all(
		REPORT,
		filters=filters,
		fields=[
			"name", "project", "project_name", "company", "status", "on_time", "engineer_users",
			"roster_workers", "labour_worked", "subcontractor_workers", "staff_on_site",
			"asked_at", "follow_ups_sent", "escalated", "submitted_by", "submitted_at", "quality_flags", "work_done",
		],
		order_by="project",
	)
	# Opened from the chat but never asked for and not sent: nobody missed anything
	reports = [r for r in reports if r.status == "Submitted" or r.asked_at]
	check_rows = defaultdict(list)
	for c in frappe.get_all(
		"Site Daily Report Check",
		filters={"parent": ["in", [r.name for r in reports] or [""]], "parenttype": REPORT},
		fields=[
			"parent", "check", "severity", "detail", "question", "needs_answer", "answer", "answered_by",
			"answer_status", "question_ref",
		],
		order_by="idx",
	):
		check_rows[c.parent].append(
			{
				"check": c.check,
				"severity": c.severity,
				"detail": c.detail,
				"question": c.question if cint(c.needs_answer) else None,
				"answer": c.answer or None,
				"answered_by": _full_name(c.answered_by) if c.answered_by else None,
				"answer_status": _answer_status(c) if cint(c.needs_answer) else None,
				"question_id": c.question_ref or None,
			}
		)
	rows = []
	for r in reports:
		engineers = [u for u in (r.engineer_users or "").splitlines() if u.strip()]
		found = check_rows.get(r.name, [])
		rows.append(
			{
				"project": r.project,
				"label": _project_label(r.project),
				"company": r.company,
				"status": r.status,
				"on_time": bool(r.on_time) if r.status == "Submitted" else None,
				"engineers": [_full_name(u) for u in engineers],
				"roster_workers": cint(r.roster_workers),
				"labour_worked": cint(r.labour_worked) if r.status == "Submitted" else None,
				"no_work": _no_work(r),
				"asked_at": str(r.asked_at) if r.asked_at else None,
				"follow_ups_sent": cint(r.follow_ups_sent),
				"escalated": bool(r.escalated),
				"submitted_by": _full_name(r.submitted_by) if r.submitted_by else None,
				"submitted_at": str(r.submitted_at) if r.submitted_at else None,
				"points_to_check": [f for f in (r.quality_flags or "").splitlines() if f.strip()],
				"checks": found,
				"unanswered_questions": sum(1 for c in found if c["question"] and not c["answer"]),
				"not_explained": sum(1 for c in found if c["question"] and c["answer_status"] not in EXPLAINED),
				"missed_in_a_row": _missed_streak(r.project, day) if r.status != "Submitted" else 0,
				"form": form_url(r.name),
				"report": r.name,
			}
		)
	submitted = [r for r in rows if r["status"] == "Submitted"]
	return {
		"date": str(day),
		"enabled": bool(cint(settings.enabled)),
		"pilot_mode": bool(cint(settings.pilot_mode)),
		"summary": {
			"asked": len(rows),
			"submitted": len(submitted),
			"submitted_on_time": sum(1 for r in submitted if r["on_time"]),
			"submitted_late": sum(1 for r in submitted if not r["on_time"]),
			"not_submitted": len(rows) - len(submitted),
			"with_points_to_check": sum(1 for r in submitted if r["points_to_check"]),
			"unanswered_questions": sum(r["unanswered_questions"] for r in submitted),
			"not_explained": sum(r["not_explained"] for r in submitted),
		},
		"projects": rows,
		"ceo_report_sent_at": str(frappe.db.get_value(SUMMARY, {"report_date": day}, "sent_at") or "") or None,
	}


def _no_work(report) -> str | None:
	""""No work today: rain" of a day without work."""
	from construction_management.dpr_bot import checks

	text = (report.get("work_done") or "").strip()
	return text.splitlines()[0][:120] if text.startswith(checks.NO_WORK) else None


def _labour(report) -> str:
	"""Without a roster nobody is asked to count, so 0 would be wrong."""
	number = cint(report.get("labour_worked"))
	given = number or cint(report.get("roster_workers")) or report.get("no_work") or _no_work(report)
	return str(number) if given else "not given"


def _answer_status(c) -> str:
	if c.answer_status:
		return c.answer_status
	return "Answered" if (c.answer or "").strip() else "Open"


def _missed_streak(project: str, day) -> int:
	"""Days in a row, ending on ``day``, without a submitted report (today counts if still pending)."""
	history = frappe.get_all(
		REPORT,
		filters={"project": project, "report_date": ["<=", getdate(day)]},
		fields=["report_date", "status"],
		order_by="report_date desc",
		limit_page_length=30,
	)
	streak = 0
	for row in history:
		if row.status == "Submitted":
			break
		streak += 1
	return streak


def ceo_report(settings, day, escalate_until=None) -> dict:
	"""Daily summary to the CEO, then (in a separate message) the questions the sites did not explain."""
	day = getdate(day)
	existing = frappe.db.get_value(SUMMARY, {"report_date": day}, ["name", "sent_at"], as_dict=True)
	if existing:
		return {"result": "already sent", "sent_at": str(existing.sent_at)}
	until = escalate_until or add_to_date(report_deadline(settings, day), minutes=-ANSWER_GRACE_MINUTES)
	escalation = questions.escalate(
		employee(), until=until, filters={"reference_doctype": REPORT},
		title=_("Site reports {0}").format(formatdate(day)), send=False,
	)
	data = status_data(day)
	html = _ceo_report_html(data, day)
	if escalation["escalated"]:
		html += (
			f"<p>⚠️ <strong>{escalation['escalated']} point(s) not explained</strong> by the sites; "
			"details in the next message.</p>"
		)
	recipients = [row.user for row in settings.ceo_users if row.user]
	sent = []
	with as_bot_runner():
		bot = get_bot(settings)
		for user in recipients:
			try:
				bot.send_direct_message(user, text=html)
				sent.append(user)
			except Exception:
				frappe.log_error(title=f"DPR Assistant: CEO report to {user} failed")
		summary = data["summary"]
		frappe.get_doc(
			{
				"doctype": SUMMARY,
				"report_date": day,
				"sent_at": now_datetime(),
				"projects_asked": summary["asked"],
				"submitted_on_time": summary["submitted_on_time"],
				"submitted_late": summary["submitted_late"],
				"missing": summary["not_submitted"],
				"recipients": "\n".join(sent),
				"message": html,
			}
		).insert(ignore_permissions=True)
	escalated_to = questions.send_escalation(employee(), escalation)["sent_to"] if escalation["escalated"] else []
	activity.log(
		employee().key, "CEO report sent",
		f"{data['summary']['submitted']} of {data['summary']['asked']} sites submitted, "
		f"{escalation['escalated']} point(s) escalated",
		reference=(SUMMARY, str(day)), user=sent[0] if sent else None,
	)
	frappe.db.commit()
	return {
		"result": "sent" if sent else "no recipients",
		"sent_to": sent,
		"summary": data["summary"],
		"escalated": escalation["escalated"],
		"escalated_to": escalated_to,
	}


def _ceo_report_html(data: dict, day: date) -> str:
	s = data["summary"]
	rows = data["projects"]
	parts = [
		f"<p><strong>Site reports — {formatdate(day)}</strong></p>",
		f"<p>✅ {s['submitted']} of {s['asked']} sites submitted"
		+ (f" · ❌ {s['not_submitted']} not submitted" if s["not_submitted"] else "")
		+ "</p>",
	]
	missing = [r for r in rows if r["status"] != "Submitted"]
	if missing:
		parts.append("<p><strong>Not submitted</strong></p><ul>")
		for r in missing:
			who = ", ".join(r["engineers"]) or "no engineer set"
			streak = f" · <strong>{r['missed_in_a_row']} days in a row</strong>" if r["missed_in_a_row"] > 1 else ""
			parts.append(
				f"<li>{escape(r['label'])} — {escape(who)} · {r['follow_ups_sent']} reminder(s)"
				+ (" · escalated" if r["escalated"] else "")
				+ streak
				+ "</li>"
			)
		parts.append("</ul>")
	done = [r for r in rows if r["status"] == "Submitted"]
	if done:
		parts.append("<p><strong>Submitted</strong></p><ul>")
		for r in done:
			flags = f" · ⚠️ {len(r['points_to_check'])} point(s) to check" if r["points_to_check"] else ""
			parts.append(
				f"<li>{escape(r['label'])} — {escape(r['submitted_by'] or '')}, labour {_labour(r)}"
				f" ({('roster ' + str(r['roster_workers'])) if r['roster_workers'] else 'no roster'})"
				+ (f" · {escape(r['no_work'])}" if r["no_work"] else "")
				+ f"{flags} · "
				f'<a href="{escape(r["form"])}">open</a></li>'
			)
		parts.append("</ul>")
	attention = [(r, [c for c in r["checks"] if c["severity"] != "Info"]) for r in done]
	attention = [(r, found) for r, found in attention if found]
	if attention:
		parts.append("<p><strong>Needs your attention</strong></p><ul>")
		for r, found in attention:
			items = []
			for c in found[:4]:
				if c["question"]:
					state = c["answer_status"]
					if c["answer"]:
						reply = f"<br>↳ <em>{escape(c['answered_by'] or '')}: {escape(c['answer'])}</em>"
						if state not in EXPLAINED:
							reply += " · <strong>not clear</strong>"
					else:
						reply = "<br>↳ <em>no answer yet</em>"
					if state == "Escalated":
						reply += " · escalated"
					elif state == "Resolved":
						reply += " · closed"
				else:
					reply = ""
				items.append(f"{'❓' if c['question'] else '⚠️'} {escape(c['detail'])}{reply}")
			more = f"<br>… and {len(found) - 4} more" if len(found) > 4 else ""
			parts.append(f"<li><strong>{escape(r['label'])}</strong><br>" + "<br>".join(items) + more + "</li>")
		parts.append("</ul>")
	if not rows:
		parts.append("<p>No site was asked today (no active project with a Daily Roster).</p>")
	late = frappe.get_all(
		REPORT,
		filters={"report_date": add_days(getdate(day), -1), "status": "Submitted", "on_time": 0},
		pluck="project",
	)
	if late:
		parts.append(
			"<p>Came in late for the previous day: "
			+ ", ".join(escape(_project_label(p)) for p in late)
			+ "</p>"
		)
	return "".join(parts)


# ---------------------------------------------------------------- settings update (Claude / API)


def settings_view(settings=None) -> dict:
	settings = settings or get_settings()
	return {
		"enabled": bool(cint(settings.enabled)),
		"pilot_mode": bool(cint(settings.pilot_mode)),
		"pilot_projects": [
			{"project": r.project, "name": r.project_name} for r in settings.pilot_projects if r.project
		],
		"require_roster": bool(cint(settings.require_roster)),
		"skip_days": settings.skip_days or "",
		"ask_time": str(get_time(settings.ask_time or "17:00:00"))[:5],
		"follow_up_times": [t.strftime("%H:%M") for t in parse_times(settings.follow_up_times)],
		"escalate_on_last_follow_up": bool(cint(settings.escalate_on_last_follow_up)),
		"ceo_report_time": str(get_time(settings.ceo_report_time or "21:00:00"))[:5],
		"ceo_users": [r.user for r in settings.ceo_users if r.user],
		"bot": settings.bot or BOT_NAME,
		"chat_report": bool(cint(settings.chat_report)),
		"ai_model": settings.ai_model or "",
		"voice_notes": bool(cint(settings.voice_notes)),
		"voice_model": settings.voice_model or "",
		"ai_key_is_set": openrouter.has_key(),
		"checks": {
			"ask_for_explanations": bool(cint(settings.ask_for_explanations)) if settings.ask_for_explanations is not None else True,
			"baseline_days": cint(settings.baseline_days) or 14,
			"spike_factor": flt(settings.spike_factor) or 2.0,
			"roster_tolerance_percent": cint(settings.roster_tolerance_percent) if settings.roster_tolerance_percent is not None else 20,
		},
	}


def update_settings(changes: dict) -> dict:
	settings = get_settings()
	simple = ("enabled", "pilot_mode", "require_roster", "escalate_on_last_follow_up", "ask_for_explanations", "chat_report", "voice_notes")
	for key in simple:
		if changes.get(key) is not None:
			settings.set(key, 1 if changes[key] else 0)
	for key in ("ai_model", "voice_model"):
		if changes.get(key):
			settings.set(key, changes[key].strip())
	for key in ("ask_time", "ceo_report_time"):
		if changes.get(key):
			settings.set(key, parse_times(changes[key])[0].strftime("%H:%M:%S"))
	if changes.get("follow_up_times") is not None:
		value = changes["follow_up_times"]
		if isinstance(value, (list, tuple)):
			value = ", ".join(value)
		settings.follow_up_times = ", ".join(t.strftime("%H:%M") for t in parse_times(value))
	if changes.get("skip_days") is not None:
		value = changes["skip_days"]
		settings.skip_days = ", ".join(value) if isinstance(value, (list, tuple)) else value
	for key in ("baseline_days", "roster_tolerance_percent"):
		if changes.get(key) is not None:
			settings.set(key, max(cint(changes[key]), 0))
	if changes.get("spike_factor") is not None:
		if flt(changes["spike_factor"]) <= 1:
			frappe.throw(_("spike_factor must be above 1, e.g. 2 = twice the usual."))
		settings.spike_factor = flt(changes["spike_factor"])
	if changes.get("pilot_projects") is not None:
		settings.set("pilot_projects", [{"project": p} for p in changes["pilot_projects"]])
	if changes.get("ceo_users") is not None:
		settings.set("ceo_users", [{"user": u} for u in changes["ceo_users"]])
	settings.save(ignore_permissions=True)
	return settings_view(settings)
