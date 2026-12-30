"""Questions an AI employee asks people in Raven, and what happens until they are explained.

    Open ──reply──> Answered                      (a real reason)
      │      └────> Not Clear ──bot asks again once──> Answered / Not Clear
      └──deadline (still Open / Not Clear)──> Escalated: CEO gets it in their personal chat
                                                 └──> Answered (late; CEO is told) or Resolved (closed by CEO)

The person answers by replying to the bot's message in Raven (or in its thread, or to the bot's
reminder), with "1. … 2. …" for several questions, or in the employee's own form.
"""

from __future__ import annotations

import re
from collections import defaultdict
from html import escape

import frappe
from frappe import _
from frappe.utils import cint, now_datetime, strip_html

from construction_management.ai_employees import activity
from construction_management.ai_employees.raven import (
	as_bot_runner,
	dm,
	full_name,
	link,
	mentions,
	message_url,
	post,
)

DOCTYPE = "AI Employee Question"
OPEN_STATES = ("Open", "Not Clear")
MAX_PUSHBACKS = 1

# Answers that are not a reason, whatever the question.
VAGUE_ANSWERS = {
	"ok", "okay", "k", "yes", "no", "done", "noted", "same", "nil", "na", "n/a", "required", "needed",
	"as required", "as needed", "as per requirement", "as per requirements", "as per site requirement",
	"site requirement", "as per site", "as per site condition", "for work", "for site work", "for site",
	"work", "will check", "checking", "will update", "will confirm", "not sure", "dont know", "don't know",
	"no idea", "as usual", "normal", "it is required", "it was required", "it was needed",
}
# Words that say nothing on their own; an answer needs at least two other words.
GENERIC_WORDS = {
	"as", "per", "site", "sites", "requirement", "requirements", "required", "require", "need", "needed",
	"needs", "work", "works", "working", "for", "the", "a", "an", "of", "to", "in", "on", "at", "was",
	"is", "it", "its", "this", "that", "material", "materials", "used", "use", "usage", "more", "extra",
	"today", "ok", "okay", "done", "yes", "no", "sir", "boss", "please", "pls", "all", "and", "we",
	"our", "there", "so", "because", "bcz", "bcoz", "due", "quantity", "qty", "consumption", "consumed",
	"same", "usual", "normal", "very", "much", "many", "some", "be", "been", "were", "are", "will",
	"by", "with", "from", "i", "me", "my", "you", "your", "they", "them", "he", "she",
}


def _norm(text) -> str:
	return re.sub(r"\s+", " ", (text or "").strip().lower())


def judge(text: str, question: str = "") -> str | None:
	"""None when the answer gives a reason, else why it does not (shown to the person and the CEO)."""
	t = _norm(text)
	if not t:
		return _("No answer.")
	if t.strip(" .!") in VAGUE_ANSWERS:
		return _("This does not give a reason.")
	words = re.findall(r"\w+", t)
	meaningful = [w for w in words if w not in GENERIC_WORDS and not w.isdigit()]
	if len(meaningful) < 2:
		return _("This does not say what work, where or why.")
	asked = set(re.findall(r"\w+", _norm(question)))
	if asked and all(w in asked or w in GENERIC_WORDS or w.isdigit() for w in words):
		return _("This only repeats the question.")
	return None


def _employee(key):
	from construction_management.ai_employees.registry import get_employee

	return get_employee(key)


def _project_label(project: str | None) -> str:
	if not project:
		return ""
	short = (
		frappe.db.get_value("Project", project, "custom_project_short_name")
		if frappe.db.has_column("Project", "custom_project_short_name")
		else None
	)
	return f"{project} {short or frappe.db.get_value('Project', project, 'project_name') or ''}".strip()


# ---------------------------------------------------------------- ask


def ask(
	employee,
	*,
	channel_id: str,
	items: list[dict],
	asked_to: list[str],
	intro_html: str = "",
	outro_html: str = "",
	how_html: str | None = None,
	reply_to: str | None = None,
	project: str | None = None,
	reference: tuple[str, str] | None = None,
	now=None,
) -> dict:
	"""Post the questions as one numbered message and track each one.

	items: [{"key", "detail", "question"}]. Returns {"message": id, "questions": [names]}.
	"""
	now = now or now_datetime()
	parts = [intro_html, f"<p>❓ {len(items)} question(s):</p><ol>"]
	for item in items:
		parts.append(f"<li>{escape(item.get('detail') or '')}<br><strong>{escape(item['question'])}</strong></li>")
	parts.append("</ol>" + (how_html or "<p>Reply to this message with your answers (1. … 2. …).</p>"))
	parts.append(outro_html)
	with as_bot_runner():
		message = post(employee.bot(), channel_id, "".join(p for p in parts if p), reply_to)
	names = []
	for number, item in enumerate(items, 1):
		doc = frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"employee": employee.key,
				"project": project,
				"status": "Open",
				"reference_doctype": reference[0] if reference else None,
				"reference_name": reference[1] if reference else None,
				"key": item.get("key"),
				"number": number,
				"detail": item.get("detail"),
				"question": item["question"],
				"asked_to": "\n".join(asked_to),
				"asked_at": now,
				"channel_id": channel_id,
				"raven_message": message,
			}
		).insert(ignore_permissions=True)
		names.append(doc.name)
	activity.log(
		employee.key,
		"Asked",
		"; ".join(i["question"] for i in items),
		project,
		reference,
		asked_to[0] if asked_to else None,
		message,
	)
	return {"message": message, "questions": names}


# ---------------------------------------------------------------- answers


def record_answer(question, text: str, user: str, via: str = "Raven") -> str:
	"""Save an answer, judge it, tell the employee. Returns the new status."""
	text = (text or "").strip()[:1000]
	if not text:
		return question.status
	question.answer = text
	question.answered_by = user
	question.answered_at = now_datetime()
	if question.status == "Resolved":
		question.save(ignore_permissions=True)
		return question.status
	reason = judge(text, question.question)
	question.status = "Not Clear" if reason else "Answered"
	question.answer_note = reason
	question.save(ignore_permissions=True)
	activity.log(
		question.employee,
		"Answer not clear" if reason else "Answered",
		f"{question.question} → {text}" + (f" ({reason})" if reason else "") + f" [via {via}]",
		question.project,
		(question.reference_doctype, question.reference_name) if question.reference_name else None,
		user,
		question.raven_message,
	)
	employee = _employee(question.employee)
	employee.on_answer(question)
	if not reason and question.escalated_at:
		_tell_escalation_recipients(employee, question, explained=True)
	return question.status


def respond(employee, answered: list, user: str) -> str | None:
	"""After answers came in: ask again once for unclear ones, else acknowledge. Returns the message id."""
	if not answered:
		return None
	first = answered[0]
	all_for_message = frappe.get_all(
		DOCTYPE, filters={"raven_message": first.raven_message}, fields=["name", "status"]
	)
	unclear = [q for q in answered if q.status == "Not Clear" and cint(q.pushbacks) < MAX_PUSHBACKS]
	still_open = [q for q in all_for_message if q.status in OPEN_STATES]
	if unclear:
		items = "".join(
			f"<li><strong>{escape(q.question)}</strong><br>“{escape(q.answer or '')}” — {escape(q.answer_note or '')}</li>"
			for q in unclear
		)
		html = (
			f"<p>{mentions([user])} Thanks, but this does not explain it yet:</p><ul>{items}</ul>"
			"<p>Please give the specific reason: which work and where, and why it was different today "
			"(e.g. extra area, rework, wastage, consultant comment, shortage). Reply to this message.</p>"
		)
		for q in unclear:
			frappe.db.set_value(DOCTYPE, q.name, "pushbacks", cint(q.pushbacks) + 1, update_modified=False)
		activity.log(
			employee.key, "Asked again", "; ".join(q.question for q in unclear), first.project,
			(first.reference_doctype, first.reference_name) if first.reference_name else None, user, first.raven_message,
		)
	elif not still_open:
		html = f"<p>{escape(_('Noted ✅ all questions answered, thank you.'))}</p>"
	else:
		html = f"<p>{escape(_('Noted ✅ {0} answered, {1} still open.').format(len(answered), len(still_open)))}</p>"
	with as_bot_runner():
		return post(employee.bot(), first.channel_id, html, first.raven_message)


def answer_from_form(employee, question_name: str, text: str, user: str) -> str:
	question = frappe.get_doc(DOCTYPE, question_name)
	if (text or "").strip() == (question.answer or "").strip():
		return question.status
	status = record_answer(question, text, user, via="form")
	question.reload()
	if status == "Not Clear":
		respond(employee, [question], user)
	return status


def _question_messages(targets: list[str]) -> list[str]:
	"""The bot's question message(s) behind a reply: the message itself, or the message the bot's
	reminder / ask-again replied to (people often reply to the latest bot message)."""
	found = set(targets)
	for name in targets:
		parent = frappe.db.get_value("Raven Message", name, "linked_message")
		if parent:
			found.add(parent)
	return list(found)


def split_answers(text: str) -> dict[int, str]:
	"""'1. foo 2. bar' -> {1: 'foo', 2: 'bar'}; {} when the text is not numbered."""
	parts = re.split(r"(?:^|\s)(\d{1,2})\s*[\.\)\-:]\s+", " " + (text or "").strip())
	numbered = {}
	if len(parts) > 2:
		for i in range(1, len(parts) - 1, 2):
			answer = parts[i + 1].strip()
			if answer:
				numbered[cint(parts[i])] = answer
	return numbered


def questions_behind(doc) -> list:
	"""The questions a Raven message replies to; empty when it is not a reply to questions."""
	targets = [m for m in (doc.linked_message if cint(doc.is_reply) else None, doc.channel_id) if m]
	if not targets:
		return []
	return frappe.get_all(
		DOCTYPE,
		filters={"raven_message": ["in", _question_messages(targets)]},
		fields=["name", "number", "status", "employee", "raven_message"],
		order_by="number asc",
	)


def on_raven_message(doc, method=None) -> None:
	"""Raven Message after_insert: a reply to an AI employee's questions is saved and judged."""
	kinds = ("Text",) if method else ("Text", "File")  # a File comes from voice.hear, written down
	if cint(doc.is_bot_message) or doc.message_type not in kinds or not frappe.db.exists("DocType", DOCTYPE):
		return
	rows = questions_behind(doc)
	if not rows:
		return
	try:
		raven_message = rows[0].raven_message
		rows = [r for r in rows if r.raven_message == raven_message]
		text = doc.get("content") or strip_html(doc.text or "")
		numbered = split_answers(text)
		if numbered:
			chosen = [(r, numbered[r.number]) for r in rows if r.number in numbered]
		else:
			chosen = [(r, text) for r in rows if r.status in (*OPEN_STATES, "Escalated")]
		if not chosen:
			return
		answered = []
		for row, answer in chosen:
			question = frappe.get_doc(DOCTYPE, row.name)
			record_answer(question, answer, doc.owner)
			answered.append(question)
		respond(_employee(rows[0].employee), answered, doc.owner)
	except Exception:
		frappe.log_error(title="AI employee: could not save an answer from Raven")


# ---------------------------------------------------------------- remind and escalate


def remind(employee, *, before, filters: dict | None = None) -> list[dict]:
	"""One reminder for questions asked before ``before`` that are still not explained."""
	rows = frappe.get_all(
		DOCTYPE,
		filters={"employee": employee.key, "status": ["in", OPEN_STATES], "reminders": 0, "asked_at": ["<", before], **(filters or {})},
		fields=["name", "raven_message", "channel_id", "asked_to", "question", "number", "project", "status",
			"reference_doctype", "reference_name"],
		order_by="number asc",
	)
	by_message = defaultdict(list)
	for row in rows:
		by_message[row.raven_message].append(row)
	results = []
	for message, group in by_message.items():
		first = group[0]
		people = [u for u in (first.asked_to or "").splitlines() if u]
		items = "".join(f"<li>{row.number}. {escape(row.question)}</li>" for row in group)
		html = (
			f"<p>{mentions(people)} Still need a proper answer on {len(group)} point(s):</p><ul>{items}</ul>"
			"<p>Reply to the questions above (1. … 2. …). If there is no answer it goes to management.</p>"
		)
		with as_bot_runner():
			post(employee.bot(), first.channel_id, html, message)
		for row in group:
			frappe.db.set_value(DOCTYPE, row.name, "reminders", 1, update_modified=False)
		activity.log(
			employee.key, "Reminded", f"{len(group)} open question(s)", first.project,
			(first.reference_doctype, first.reference_name) if first.reference_name else None,
			people[0] if people else None, message,
		)
		results.append({"project": first.project, "result": f"question reminder ({len(group)})"})
	return results


def escalate(employee, *, until, filters: dict | None = None, title: str = "", send: bool = True) -> dict:
	"""Questions still not explained at ``until`` go to the CEO's personal chat with the bot.

	With send=False the questions are marked and the message is returned for the caller to send
	(e.g. after its daily summary) with ``send_escalation``.
	"""
	rows = frappe.get_all(
		DOCTYPE,
		filters={
			"employee": employee.key,
			"status": ["in", OPEN_STATES],
			"escalated_at": ["is", "not set"],
			"asked_at": ["<=", until],
			**(filters or {}),
		},
		fields=["name"],
		order_by="project asc, number asc",
	)
	if not rows:
		return {"escalated": 0, "questions": [], "html": None}
	questions = [frappe.get_doc(DOCTYPE, r.name) for r in rows]
	recipients = employee.escalation_recipients()
	html = _escalation_html(employee, questions, title)
	now = now_datetime()
	for q in questions:
		q.status = "Escalated"
		q.escalated_at = now
		q.escalated_to = "\n".join(recipients)
		q.save(ignore_permissions=True)
		employee.on_answer(q)
		activity.log(
			employee.key, "Escalated to CEO", f"{q.question} — {q.answer or 'no answer'}", q.project,
			(q.reference_doctype, q.reference_name) if q.reference_name else None,
			recipients[0] if recipients else None, q.raven_message,
		)
	# Tell the site it went up
	by_message = defaultdict(list)
	for q in questions:
		by_message[q.raven_message].append(q)
	with as_bot_runner():
		for message, group in by_message.items():
			people = [u for u in (group[0].asked_to or "").splitlines() if u]
			numbers = ", ".join(str(q.number) for q in group)
			post(
				employee.bot(),
				group[0].channel_id,
				f"<p>{mentions(people)} ⚠️ No proper answer on question {numbers} by the deadline; "
				"I have passed it to management. You can still answer here.</p>",
				message,
			)
	result = {"escalated": len(questions), "questions": [q.name for q in questions], "html": html, "recipients": recipients}
	if send:
		result.update(send_escalation(employee, result))
	return result


def send_escalation(employee, result: dict) -> dict:
	sent = []
	if not result.get("html"):
		return {"sent_to": sent}
	with as_bot_runner():
		bot = employee.bot()
		first_message = None
		for user in result.get("recipients") or []:
			try:
				message = dm(bot, user, result["html"])
				first_message = first_message or message
				sent.append(user)
			except Exception:
				frappe.log_error(title=f"AI employee {employee.key}: escalation to {user} failed")
	for name in result.get("questions") or []:
		frappe.db.set_value(DOCTYPE, name, "escalation_message", first_message, update_modified=False)
	return {"sent_to": sent}


def _escalation_html(employee, questions: list, title: str) -> str:
	parts = [
		f"<p>⚠️ <strong>Not explained — {escape(employee.title)}{(' · ' + escape(title)) if title else ''}</strong></p>",
		f"<p>{len(questions)} point(s) where the site did not give a proper answer:</p><ol>",
	]
	for q in questions:
		people = ", ".join(full_name(u) for u in (q.asked_to or "").splitlines() if u) or "-"
		if q.answer:
			reply = f"↳ “{escape(q.answer)}” — <em>{escape(q.answer_note or _('not clear'))}</em>"
		else:
			reply = "↳ <em>no answer</em>"
		chased = []
		if cint(q.reminders):
			chased.append(_("reminded"))
		if cint(q.pushbacks):
			chased.append(_("asked again"))
		parts.append(
			f"<li><strong>{escape(_project_label(q.project))}</strong> — {escape(people)}<br>"
			f"{escape(q.detail or '')}<br>❓ {escape(q.question)}<br>{reply}"
			+ (f" · {', '.join(chased)}" if chased else "")
			+ f" · {link(message_url(q.raven_message), _('open in Raven'))}</li>"
		)
	parts.append("</ol><p>Ask Claude “close the DPR question on …” or close it in the ERP once it is handled.</p>")
	return "".join(parts)


def _tell_escalation_recipients(employee, question, explained: bool) -> None:
	people = [u for u in (question.escalated_to or "").splitlines() if u]
	if not people:
		return
	html = (
		f"<p>✅ Now explained — {escape(_project_label(question.project))}</p>"
		f"<p>❓ {escape(question.question)}<br>↳ {escape(full_name(question.answered_by))}: “{escape(question.answer or '')}”</p>"
	)
	with as_bot_runner():
		bot = employee.bot()
		for user in people:
			try:
				dm(bot, user, html)
			except Exception:
				frappe.log_error(title=f"AI employee {employee.key}: could not tell {user}")


def resolve(name: str, note: str, user: str | None = None) -> dict:
	"""The CEO (or a manager) closes a question: recorded, and the site sees it in the thread."""
	question = frappe.get_doc(DOCTYPE, name)
	user = user or frappe.session.user
	if question.status == "Resolved":
		return {"question": name, "status": "Resolved", "result": "already closed"}
	question.status = "Resolved"
	question.resolved_by = user
	question.resolved_at = now_datetime()
	question.resolution = (note or "").strip()[:1000]
	question.save(ignore_permissions=True)
	employee = _employee(question.employee)
	employee.on_answer(question)
	activity.log(
		employee.key, "Resolved", f"{question.question} — {question.resolution}", question.project,
		(question.reference_doctype, question.reference_name) if question.reference_name else None,
		user, question.raven_message,
	)
	with as_bot_runner():
		post(
			employee.bot(),
			question.channel_id,
			f"<p>✅ Question {question.number} closed by {escape(full_name(user))}"
			+ (f": {escape(question.resolution)}" if question.resolution else "")
			+ "</p>",
			question.raven_message,
		)
	return {"question": name, "status": "Resolved"}


def count_open(employee_key: str, escalated_only: bool = False) -> int:
	if not frappe.db.exists("DocType", DOCTYPE):
		return 0
	states = ["Escalated"] if escalated_only else list(OPEN_STATES)
	return frappe.db.count(DOCTYPE, {"employee": employee_key, "status": ["in", states]})


def as_row(q) -> dict:
	"""A question for Claude / reports."""
	return {
		"question_id": q.name,
		"employee": q.employee,
		"project": q.project,
		"status": q.status,
		"detail": q.detail,
		"question": q.question,
		"asked_to": [full_name(u) for u in (q.asked_to or "").splitlines() if u],
		"asked_at": str(q.asked_at) if q.asked_at else None,
		"answer": q.answer,
		"answered_by": full_name(q.answered_by) if q.answered_by else None,
		"answered_at": str(q.answered_at) if q.answered_at else None,
		"why_not_clear": q.answer_note if q.status in ("Not Clear", "Escalated") and q.answer else None,
		"reminded": bool(cint(q.reminders)),
		"asked_again": bool(cint(q.pushbacks)),
		"escalated_at": str(q.escalated_at) if q.escalated_at else None,
		"resolved_by": full_name(q.resolved_by) if q.resolved_by else None,
		"resolution": q.resolution,
		"reference": [q.reference_doctype, q.reference_name] if q.reference_name else None,
		"raven_url": message_url(q.raven_message),
	}
