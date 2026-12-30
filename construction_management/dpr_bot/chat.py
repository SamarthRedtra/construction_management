# Copyright (c) 2026, Construction Management
# License: MIT

"""Personal chat with the DPR Assistant in Raven: fill the DPR, see it explained, answer its questions.

Works with fixed rules, no AI service: the message is matched to one of the topics below, and the
answer is built from the ERP with the person's own access. With "Take the Report by Chat" an engineer's
message is read for the open report first (conversation.py). ``open_dpr`` also serves "AI DPR" in the
project groups (erp_ai).
"""

from __future__ import annotations

import datetime
import re
from collections import Counter
from html import escape

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, formatdate, get_datetime, getdate, now_datetime, strip_html

from construction_management.ai_employees import questions
from construction_management.ai_employees.raven import as_bot_runner, full_name, post
from construction_management.dpr_bot import api, approvals, checks, conversation, engine, form_data

REPORT = engine.REPORT
DPR = "Daily Progress Record"
REFRESH_EVENT = "dpr_chat_questions"
OPEN_EVENT = "dpr_open_thread"
STATE_SECONDS = 24 * 60 * 60  # how long the chat remembers the project
ANSWER_MINUTES = 60  # how long a message counts as the answer to the question shown last
MAX_ROWS = 30
MAX_PROJECTS = 8

# (topic, what the person sends, who it is for)
QUESTIONS = (
	("fill", "Fill today's DPR", "all"),
	("fill", "Fill yesterday's DPR", "all"),
	("fill", "Fill another date", "all"),
	("mine", "My DPR status", "all"),
	("waiting", "What waits for my approval", "approver"),
	("missing", "Who has not sent the DPR", "manager"),
	("explain", "Explain the numbers", "all"),
	("answer", "Answer the open questions", "all"),
	("people", "Who was present and absent", "all"),
	("material", "Material used and the usual", "all"),
	("work", "Work done and balance", "all"),
	("help", "Help", "all"),
)
# Checked in this order: the first topic with a matching word wins.
TOPICS = {
	"help": r"help|menu|hi+|hello|hey+|options|how (does|do) (this|it|you) work|what can (you|i) (do|ask)",
	"answer": r"answer|open questions?",
	"explain": r"explain|why|reasons?|compare|unusual|numbers?|too (much|high)|so (much|high)|this much",
	"waiting": r"approv(e|al|als|ed)|waits?|waiting",
	"missing": r"missing|(has|have|did) ?n[o']?t (sent|send|submitted|submit|filled|fill)|not (sent|submitted|filled)",
	"people": r"present|absent(ees)?|moved|manpower|workers?|labou?rs?|attendance|roster",
	"material": r"materials?|usual|consumption|consumed|used",
	"work": r"work( done)?|balance|progress|quantit(y|ies)|boq",
	"mine": r"status|pending|sent|my dprs?|my reports?",
	"fill": r"fill|add|enter|submit|send|start|new|open|dprs?|reports?",
}
TOPICS = {key: re.compile(rf"\b({words})\b", re.IGNORECASE) for key, words in TOPICS.items()}
FILLER = re.compile(
	r"\b(show|give|get|tell|check|see|me|us|i|we|my|our|the|a|an|its?|this|that|these|all|of|for|from|at|in|on|to|with|and|or|"
	r"is|are|was|were|do|does|did|has|have|what|which|who|how|many|much|about|please|pls|kindly|can|you|want|need|needed|"
	r"project|site|day|daily|dprs?|reports?|today|details?|full|now|filled|done|sent|high|open|questions?|numbers?|fill)\b",
	re.IGNORECASE,
)
GREETING = re.compile(r"^(hi+|hey+|hello+|dear|good (morning|afternoon|evening))\b[\s,!.]+(?=\S)", re.IGNORECASE)
ANOTHER_DAY = re.compile(r"\b(another|other|different|older|previous|change|change the) (date|day)('?s)?\b", re.IGNORECASE)
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
MONTH = r"(?P<month>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)(?:uary|ruary|ch|il|e|y|ust|t|tember|ober|ember)?\b\.?"
IN_WORDS = re.compile(  # 28 Dec, 28th of December 2026, Dec 28
	rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?: of)?[\s-]+{MONTH}(?:[\s,-]+(?P<year>20\d\d))?\b"
	rf"|\b{MONTH.replace('month', 'month2')}\s+(?P<day2>\d{{1,2}})(?:st|nd|rd|th)?(?:[\s,]+(?P<year2>20\d\d))?\b",
	re.IGNORECASE,
)
WEEKDAY = re.compile(r"\b(?:last |on )?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", re.IGNORECASE)
WEEKDAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
STOP = re.compile(r"^(stop|cancel|later|exit)$", re.IGNORECASE)
SKIP = re.compile(r"^(skip|next)$", re.IGNORECASE)
AI_PREFIX = re.compile(r"^\s*[@/]?ai\b[\s:,.!-]*", re.IGNORECASE)


# ---------------------------------------------------------------- Raven


def dm_of(channel):
	"""The personal chat a channel belongs to: itself, or the chat a thread was opened in."""
	if channel and not isinstance(channel, str) and not (channel.is_direct_message or channel.is_dm_thread):
		return None  # a group: every message in Raven comes by here
	name = channel if isinstance(channel, str) else channel and channel.get("name")
	fields = ["name", "is_thread", "is_dm_thread", "is_direct_message", "dm_user_1", "dm_user_2"]
	row = name and frappe.db.get_value("Raven Channel", name, fields, as_dict=True)
	if row and row.is_thread and row.is_dm_thread:
		parent = frappe.db.get_value("Raven Message", row.name, "channel_id")
		row = parent and frappe.db.get_value("Raven Channel", parent, fields, as_dict=True)
	return row or None


def is_own_dm(channel) -> bool:
	"""The personal chat between somebody and the DPR Assistant, or a thread in it, while the bot is switched on."""
	channel = dm_of(channel)
	if not channel or not cint(channel.is_direct_message) or not engine.ready():
		return False
	settings = engine.get_settings()
	if not cint(settings.enabled):
		return False
	bot_user = frappe.db.get_value("Raven Bot", settings.bot or engine.BOT_NAME, "raven_user")
	return bool(bot_user) and bot_user in (channel.dm_user_1, channel.dm_user_2)


def on_raven_message(doc, method=None) -> None:
	"""Raven Message after_insert. Must never stop a message from being sent."""
	if doc.message_type == "Text":
		_take(doc)


def on_raven_photo(doc, method=None) -> None:
	"""Raven Message on_update: Raven makes the message first, and it becomes an image when the file is there."""
	before = doc.get_doc_before_save()
	if doc.message_type == "Image" and doc.file and not (before and before.file):
		_take(doc)


def _take(doc) -> None:
	try:
		if cint(doc.is_bot_message) or doc.owner != frappe.session.user:
			return
		by_chat = conversation.active()
		if (getattr(doc, "flags", None) or {}).get("already_read"):
			return
		if doc.message_type == "Image" and not by_chat:
			return
		if not is_own_dm(frappe.get_cached_doc("Raven Channel", doc.channel_id)):
			return
		if questions.questions_behind(doc):  # saved and answered by the question handler
			return
		frappe.enqueue(
			"construction_management.dpr_bot.chat.reply",
			queue="default" if by_chat else "short",  # the AI service may need a minute
			enqueue_after_commit=True,
			message=doc.name,
			user=doc.owner,
		)
	except Exception:
		frappe.log_error(title="DPR Assistant: could not read a chat message")


def reply(message: str, user: str) -> None:
	"""Background job: answer one message of ``user``, with that person's own access."""
	doc = frappe.get_doc("Raven Message", message)
	if doc.owner != user:
		return
	frappe.set_user(user)
	with conversation.talking_in(doc.channel_id):
		_reply(doc, user)


def _reply(doc, user: str) -> None:
	try:
		html = _answer_to(doc, user)
	except (frappe.PermissionError, frappe.ValidationError, frappe.DoesNotExistError) as e:
		frappe.db.rollback()
		frappe.clear_messages()
		html = f"<p>{escape(strip_html(str(e))) or _('That could not be answered.')}</p>"
	except Exception:
		frappe.db.rollback()
		frappe.log_error(title="DPR Assistant: a chat message failed")
		html = f"<p>{_('Something went wrong with that. The office has the details in the Error Log.')}</p>"
	if html:

		def answer():
			with as_bot_runner():
				post(engine.get_bot(engine.get_settings()), doc.channel_id, html)

		conversation.in_own_transaction(answer)
	frappe.publish_realtime(REFRESH_EVENT, {"channel_id": doc.channel_id}, user=user, after_commit=True)


def _answer_to(doc, user: str) -> str:
	"""A button or an answer to an open question follows the rules here; the rest is the report by chat."""
	text = doc.get("content") or strip_html(doc.text or "")
	if conversation.active():
		state = _state()
		choosing = state.asked_project or state.asked_day
		if doc.message_type == "Text" and STOP.match(text.strip()) and not _current_question(state) and conversation.leave(user):
			return f"<p>{_('OK, I closed this report. Nothing was sent, and what you wrote is kept.')}</p>"
		late = frappe.flags.dpr_report and conversation.FORGOTTEN.search(text)  # not the answer to a question about the sent report
		if doc.message_type == "Image" or late or not (_current_question(state) or choosing or _is_button(text)):
			taken, html = conversation.take_dm(doc, user)
			if taken or doc.message_type == "Image":
				return html
	return respond(text)


def _is_button(text: str) -> bool:
	return text.strip().lower().replace("’", "'") in {question.lower() for _topic, question, _who in QUESTIONS}


def expect_answers(user: str, project: str, names: list[str], thread: str) -> None:
	state = {"project": project, "questions": names, "total": len(names), "question_at": str(now_datetime())}
	with conversation.talking_in(thread):
		frappe.cache.set_value(_state_key(user), state, expires_in_sec=STATE_SECONDS)


def answer_aside(text: str, project: str) -> str | None:
	"""The answer to a question asked in the middle of a report; None when it is not a question for these rules."""
	if read(text).topic in (None, "fill", "answer"):
		return None
	_remember({"project": project})
	return respond(text)


def ask_for_project(message: str | None = None) -> str:
	"""Somebody wrote about work and has several projects, or wants to change the project."""
	_remember({"asked_project": "fill", "message": message})
	return _which_project(frappe._dict())


def _links_hidden() -> bool:
	"""Who reports by chat gets no links to the form; approvers and managers do."""
	return conversation.active() and not (
		_sees_every_project() or any(approvals.can_approve(part) for part in approvals.STATUS)
	)


@frappe.whitelist(methods=["GET"])
def chat_questions(channel_id: str) -> list[dict]:
	"""[{text, label}] to offer above the message box of this chat; empty in every other chat.

	With ``fill`` a button puts that text in the message box instead of sending its own.
	"""
	if not _own_chat(channel_id):
		return []
	with conversation.talking_in(channel_id):
		state = _state()
		if _current_question(state):
			return [_button("Skip"), _button("Stop")]
		if state.asked_project:
			return [_button(engine._project_label(p)) for p in _likely_projects()] + [_button("Cancel")]
		if state.asked_day:
			return [_button(day.strftime("%a %d-%m-%Y")) for day in _days_to_fill(state.project)] + [_button("Cancel")]
		answers = conversation.quick_answers(frappe.session.user) if conversation.active() else None
		if answers is not None:  # a report is open: only what helps to answer
			lines = conversation.open_format(frappe.session.user)
			one = [{**_button(_("One format")), "fill": conversation.format_html(lines)}] if lines else []
			buttons = [_button(text) for text in answers]
			# The format is for the beginning; later the answers come first, as a phone shows only two or three
			return one + buttons if conversation.is_first_question(frappe.session.user) else buttons + one
		about_it = ("explain", "people", "material", "work")
		return [_button(text) for topic, text in _questions_for_me() if topic in about_it or not frappe.flags.dpr_report]


@frappe.whitelist(methods=["GET"])
def chat_form(channel_id: str) -> dict | None:
	"""The open question of this thread's report as a list to tick (chat_form.py); None when there is none."""
	if not _own_report_chat(channel_id):
		return None
	from construction_management.dpr_bot import chat_form as lists

	with conversation.talking_in(channel_id):
		if not frappe.flags.dpr_report or _current_question(_state()):
			return None
		return lists.form(frappe.session.user)


@frappe.whitelist(methods=["POST"])
def send_chat_form(channel_id: str, report: str, asking: str, picks) -> None:
	"""What was ticked. Only for the report of this thread."""
	if not _own_report_chat(channel_id):
		frappe.throw(_("This is not your chat with Aamaliya."), frappe.PermissionError)
	from construction_management.dpr_bot import chat_form as lists

	with conversation.talking_in(channel_id):
		lists.send(frappe.session.user, report, asking, lists.read_picks(picks))


def _own_chat(channel_id: str) -> bool:
	return is_own_dm(channel_id) and frappe.session.user in _chat_users(dm_of(channel_id))


def _own_report_chat(channel_id: str) -> bool:
	return conversation.active() and _own_chat(channel_id)


def _chat_users(channel) -> set:
	return {
		frappe.db.get_value("Raven User", member, "user") or member for member in (channel.dm_user_1, channel.dm_user_2)
	}


def _button(text: str) -> dict:
	return {"text": text, "label": text}


def _questions_for_me() -> list[tuple[str, str]]:
	audience = {"all"}
	if any(approvals.can_approve(part) for part in approvals.STATUS):
		audience.add("approver")
	if _sees_every_project():
		audience.add("manager")
	return [(topic, text) for topic, text, who in QUESTIONS if who in audience]


# ---------------------------------------------------------------- what the chat remembers


def _state_key(user: str | None = None) -> str:
	"""Each report's thread remembers its own; the main chat too."""
	return f"dpr_chat:{user or frappe.session.user}:{frappe.flags.dpr_report or ''}"


def _state() -> frappe._dict:
	state = frappe._dict(frappe.cache.get_value(_state_key(), expires=True) or {})
	if frappe.flags.dpr_report and not state.project:
		state.project = frappe.db.get_value(REPORT, frappe.flags.dpr_report, "project")
	return state


def _remember(state: dict) -> None:
	frappe.cache.set_value(_state_key(), dict(state), expires_in_sec=STATE_SECONDS)


def _current_question(state) -> str | None:
	"""The question the next message answers."""
	if not state.questions or not state.question_at:
		return None
	age = (now_datetime() - get_datetime(state.question_at)).total_seconds()
	if age >= ANSWER_MINUTES * 60 or not frappe.db.exists(questions.DOCTYPE, state.questions[0]):
		return None
	return state.questions[0]


# ---------------------------------------------------------------- reading a message


def read(text: str) -> frappe._dict:
	"""Topic, day, project and what is left (an item name), from one message."""
	text = " ".join(AI_PREFIX.sub("", text or "").replace("’", "'").split()).strip(" ?.!")
	text = GREETING.sub("", text)
	another_day = bool(ANOTHER_DAY.search(text))
	day, rest = _day(re.sub(r"'s\b", "", ANOTHER_DAY.sub(" ", text)))
	project = None
	for word in re.findall(r"[\w./-]+", rest):
		project = frappe.db.get_value("Project", word) or frappe.db.get_value("Project", {"custom_project_no": word})
		if project:
			label = engine._project_label(project)
			# "1145 VILLA NAD AL SHEBA": the whole label, as sent by a button
			rest = re.sub(re.escape(label), " ", rest, flags=re.IGNORECASE) if label.lower() in rest.lower() else rest
			rest = re.sub(rf"(?<![\w-]){re.escape(word)}(?![\w-])", " ", rest)
			break
	topic = next((key for key, pattern in TOPICS.items() if pattern.search(rest)), "fill" if another_day else None)
	left = TOPICS[topic].sub(" ", rest) if topic else rest
	left = " ".join(FILLER.sub(" ", re.sub(r"[?!,;:]", " ", left)).split())
	return frappe._dict(text=text, topic=topic, day=day, project=project, left=left, another_day=another_day and not day)


def _day(text: str) -> tuple:
	"""(day or None, the text without it)."""
	today = getdate(now_datetime())
	for word, day in (("today", today), ("day before yesterday", add_days(today, -2)), ("yesterday", add_days(today, -1))):
		if re.search(rf"\b{word}\b", text, re.IGNORECASE):
			return getdate(day), re.sub(rf"\b{word}\b", " ", text, flags=re.IGNORECASE)
	found = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b|\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4}|\d{2})\b", text)
	if not found:
		return _day_in_words(text, today)
	y, m, d = found.group(1, 2, 3) if found.group(1) else found.group(6, 5, 4)
	try:
		day = getdate(f"{int(y) + 2000 if len(y) == 2 else y}-{int(m):02d}-{int(d):02d}")
	except Exception:
		frappe.throw(_("{0} is not a date. Use day-month-year.").format(found.group(0)))
	return day, f"{text[: found.start()]} {text[found.end() :]}"


def _day_in_words(text: str, today) -> tuple:
	"""28 Dec, Dec 28 2026, Monday: the last one that has been, as reports are about days that were."""
	found = IN_WORDS.search(text)
	if found:
		number, month, year = (found.group(k) or found.group(f"{k}2") for k in ("day", "month", "year"))
		try:
			day = datetime.date(int(year or today.year), MONTHS.index(month[:3].lower()) + 1, int(number))
			if not year and day > getdate(add_days(today, 180)):  # "28 Dec" in January
				day = day.replace(year=day.year - 1)
		except ValueError:
			return None, text
	else:
		found = WEEKDAY.search(text)
		if not found:
			return None, text
		day = getdate(add_days(today, -((today.weekday() - WEEKDAYS.index(found.group(1).lower())) % 7)))
	return day, f"{text[: found.start()]} {text[found.end() :]}"


def respond(text: str) -> str:
	"""The answer (HTML) to one message of the current user."""
	state = _state()
	request = read(text)
	if STOP.match(request.text) and (state.questions or state.asked_project or state.asked_day):
		_remember({"project": state.project})
		return f"<p>{_('OK. Pick a question below whenever you need me.')}</p>"
	current = _current_question(state)
	if current:
		if SKIP.match(request.text):
			return _next_question(state)
		# A clear request (only known words) is not an answer
		if not request.topic or request.left:
			return _take_answer(state, current, text)

	if state.asked_day and request.topic in (None, "fill") and not request.another_day:
		short = re.fullmatch(r"\D*(\d{1,2})[-/. ](\d{1,2})\D*", request.text)  # 28-12
		day = request.day or (_day(f"{short.group(1)} {MONTHS[int(short.group(2)) - 1]}")[0] if short and 1 <= int(short.group(2)) <= 12 else None)
		if not day:
			return _which_day(state.project, _("I did not understand that date."))
		_remember({"project": state.project})
		return open_dpr(state.project, day, here=True)
	if not request.topic and state.asked_project:
		request.another_day = bool(state.another_day)
		request.topic, request.day = state.asked_project, request.day or (getdate(state.day) if state.day else None)
	if not request.topic and not request.project:
		found = _projects_named(request.left)
		if len(found) != 1:
			return _help(_("I did not understand that."))
		request.project, request.left = found[0], ""
	if not request.topic:
		request.topic = "mine"
	if request.topic in GENERAL:
		if request.project:
			_remember({"project": request.project})
		elif state.asked_project or state.questions:
			_remember({"project": state.project})
		return GENERAL[request.topic](request)

	request.message = state.message if state.asked_project else None
	project = _choose_project(request, state)
	if not project:
		_remember({"project": state.project, "asked_project": request.topic, "day": str(request.day or ""), "message": state.message, "another_day": request.another_day})
		return _which_project(request)
	request.project = project
	_remember({"project": project})
	return PROJECT_TOPICS[request.topic](request)


# ---------------------------------------------------------------- projects


def _sees_every_project() -> bool:
	return api._is_manager() or frappe.session.user == "Administrator"


def my_projects() -> list[str]:
	"""Open projects where the person is on the team or was asked for the report lately."""
	user = frappe.session.user
	employees = frappe.get_all("Employee", filters={"user_id": user}, pluck="name")
	names = set(
		frappe.get_all(
			"Project Team Member",
			filters={"parenttype": "Project", "employee": ["in", employees or [""]]},
			pluck="parent",
		)
	)
	recent = frappe.get_all(
		REPORT,
		filters={"report_date": [">=", add_days(getdate(now_datetime()), -30)], "engineer_users": ["like", f"%{user}%"]},
		fields=["project", "engineer_users"],
	)
	names |= {r.project for r in recent if user in r.engineer_users.splitlines()}
	return frappe.get_all(
		"Project", filters={"name": ["in", list(names) or [""]], "status": "Open"}, pluck="name", order_by="name"
	)


def _likely_projects() -> list[str]:
	"""Projects to offer as buttons: the person's own, else those with a report in the last days."""
	projects = my_projects()
	if not projects and (_sees_every_project() or any(approvals.can_approve(part) for part in approvals.STATUS)):
		since = add_days(getdate(now_datetime()), -api.EDIT_DAYS)
		rows = frappe.get_all(REPORT, filters={"report_date": [">=", since]}, pluck="project", order_by="report_date desc")
		projects = list(dict.fromkeys(rows))
	return projects[:MAX_PROJECTS]


def _projects_named(text: str) -> list[str]:
	"""Open projects with this in the name, among those the person may report on."""
	if len(text or "") < 3:
		return []
	found = frappe.get_all(
		"Project",
		filters={"status": "Open"},
		or_filters=[["custom_project_short_name", "like", f"%{text}%"], ["project_name", "like", f"%{text}%"]],
		pluck="name",
	)
	return [p for p in found if may_report(p)]


def may_report(project: str) -> bool:
	"""The same rule as the report page: the site team, the approvers and the managers."""
	users = frappe.get_all(REPORT, filters={"project": project}, pluck="engineer_users", order_by="report_date desc", limit=1)
	return api.can_access(frappe._dict(project=project, engineer_users=users[0] if users else ""))


def _check_project(project: str, engineers: list[str] | None = None) -> None:
	if not may_report(project) and frappe.session.user not in (engineers or []):
		frappe.throw(
			_("You are not on the site team of {0}. Ask the office to add you to the project team.").format(
				engine._project_label(project)
			),
			frappe.PermissionError,
		)


def _choose_project(request, state) -> str | None:
	if request.project:
		return request.project
	if request.left:
		found = _projects_named(request.left)
		if len(found) == 1:
			request.left = ""
			return found[0]
		if request.topic not in ("explain", "material"):  # there it can be an item
			request.unknown = request.left
			return None
	if state.project:
		return state.project
	mine = my_projects()
	return mine[0] if len(mine) == 1 else None


def _which_project(request) -> str:
	unknown = f"{_('I found no single project for “{0}”.').format(escape(request.unknown))} " if request.unknown else ""
	return f"<p>{unknown}{_('Which project? Pick one below, or type its number or name.')}</p>"


# ---------------------------------------------------------------- fill


def open_dpr(project: str, day=None, here: bool = False, message: str | None = None) -> str:
	"""The link to fill the day's DPR when it was not sent yet, else who sent it and its approvals.

	Who reports by chat is asked there instead. ``here``: this is that chat; ``message``: what was written already.
	"""
	today = getdate(now_datetime())
	day = getdate(day or today)
	if day > today:
		frappe.throw(_("{0} has not come yet.").format(formatdate(day)))
	name = frappe.db.get_value(REPORT, {"project": project, "report_date": day}, "name")
	roster = engine.roster_for(project, day)
	engineers = engine.engineers_for(frappe.get_doc("Project", project), roster) if not name else []
	_check_project(project, engineers)
	heading = f"<strong>{escape(engine._project_label(project))}</strong>, {formatdate(day)}"
	report = frappe.get_doc(REPORT, name) if name else None
	if report and report.status == "Submitted":
		return already_sent(report)
	if day < getdate(add_days(today, -api.EDIT_DAYS)) and not _sees_every_project():
		frappe.throw(
			_("The DPR of {0} can no longer be filled: only the last {1} days are open. Ask the project manager.").format(
				formatdate(day), api.EDIT_DAYS
			)
		)
	if not report:
		if frappe.db.get_value("Project", project, "status") != "Open":
			frappe.throw(_("{0} is not an open project.").format(engine._project_label(project)))
		from construction_management.raven_integrations.project_channel import get_channel_for_project

		report = engine.new_report(project, day, get_channel_for_project(project), roster, engineers)
	user = frappe.session.user
	# Whoever asks here for a DPR fills it here, also a manager or an approver
	if conversation.active() and (here or conversation.is_engineer(project, day, user)):
		if not here:
			conversation.start(report, [user])
			return f"<p>📝 {heading}: {_('I wrote to you in my chat, please answer there.')}</p>{engine._chat_link(report.name)}"
		if message:
			frappe.db.commit()
			conversation.read_messages(report.name, user, message)
		elif not (conversation.read_state(report).turn.get(user) and conversation.thread_of(report.name, user)):
			conversation.begin(report, user)
		return conversation.show_thread(user, report.name)
	started = bool(report.workers or report.work_items)
	status = _("The DPR is started but not sent") if started else _("No site report is sent yet")
	parts = [f"<p>📝 {status}: {heading}</p>"]
	entered = _entered_in_erp(project, day)
	if entered:
		parts.append(f"<p>{_('Already entered in the ERP for this day')}:</p>{_list(entered)}")
	if roster:
		parts.append(f"<p>{_('Roster')}: {roster.workers} {_('workers')}.</p>")
	parts.append(_link(report, _("Continue the DPR") if started else _("Fill the DPR")))
	return "".join(parts)


def already_sent(report) -> str:
	heading = f"<strong>{escape(engine._project_label(report.project))}</strong>, {formatdate(report.report_date)}"
	links = f"{engine.filled_line(report)}<p>{_('To change something, write it in the thread of this report. I pass it to the DPR approver.')}</p>" if _links_hidden() else _sent_links(report)
	return f"<p>✅ {_('The DPR is already sent')}: {heading}</p>{_sent_line(report)}{links}"


def _sent_links(report) -> str:
	"""In one paragraph: chat_status.py rewrites the message up to the paragraph of the first link."""
	links = engine._form_link(report.name, _("Open the DPR"))
	if api.in_edit_days(report) and frappe.db.exists("BOQ Item", {"project": report.project}):
		links += f' · <a href="{escape(engine.form_url(report.name))}?add=1">{escape(_("Add another DPR"))}</a>'
	return f"<p>👉 {links}</p>"


def _entered_in_erp(project: str, day) -> list[str]:
	rows = frappe.get_all(
		DPR,
		filters={"project": project, "date": getdate(day), "docstatus": ["<", 2]},
		fields=["boq_item", "area_covered", "docstatus"],
	)
	labels = _boq_labels([r.boq_item for r in rows])
	return [
		f"{_quantity_of(r.boq_item, labels, r.area_covered)}{'' if r.docstatus else ' (' + _('draft') + ')'}"
		for r in rows[:MAX_ROWS]
	]


def _boq_labels(names) -> dict:
	rows = frappe.get_all(
		"BOQ Item", filters={"name": ["in", [n for n in names if n] or [""]]}, fields=["name", "label", "description", "unit"]
	)
	return {r.name: (api._boq_label(r)[:80], r.unit or "") for r in rows}


def _quantity_of(boq_item, labels: dict, qty) -> str:
	label, unit = labels.get(boq_item, (boq_item or "", ""))
	return f"{escape(label)}: {checks._qty(qty)} {escape(unit)}".strip()


def _sent_line(report) -> str:
	sent = _("Sent by {0} at {1}.").format(
		escape(full_name(report.submitted_by)), get_datetime(report.submitted_at).strftime("%H:%M") if report.submitted_at else "-"
	)
	return f"<p>{sent}<br>{_approval_text(report)}</p>"


def _approval_text(report) -> str:
	names = {approvals.ATTENDANCE: _("Attendance"), approvals.WORK: _("DPR")}
	parts = []
	for part, field in approvals.STATUS.items():
		if report.get(field) == approvals.APPROVED:
			parts.append(f"{names[part]}: {_('approved')} ✅")
		elif report.get(field):
			who = ", ".join(escape(full_name(u)) for u in approvals.approvers(part))
			parts.append(f"{names[part]}: {_('waiting for {0}').format(who) if who else _('waiting for approval')}")
	return "<br>".join(parts)


def _fill(request) -> str:
	if request.another_day:
		return _which_day(request.project)
	return open_dpr(request.project, request.day, here=True, message=request.message)


def _days_to_fill(project: str) -> list:
	"""The last days that can still be filled and were not sent, the latest first."""
	today = getdate(now_datetime())
	days = [getdate(add_days(today, -i)) for i in range(api.EDIT_DAYS + 1)]
	sent = frappe.get_all(REPORT, filters={"project": project, "report_date": ["in", days], "status": "Submitted"}, pluck="report_date")
	return [day for day in days if day not in sent]


def _which_day(project: str, note: str = "") -> str:
	_check_project(project)
	_remember({"project": project, "asked_day": 1})
	label = f"<strong>{escape(engine._project_label(project))}</strong>"
	which = _("Which date for {0}? Pick one below, or type it, for example 28 Dec.").format(label)
	if not _sees_every_project():
		which += " " + _("The last {0} days can be filled.").format(api.EDIT_DAYS)
	return f"<p>{note} {which}</p>"


# ---------------------------------------------------------------- status


def status_words(report) -> str:
	words = {"Pending": _("not sent"), "Missed": _("not sent in time, still to fill")}
	return words.get(report.status) or _("sent; attendance {0}, DPR {1}").format(
		(report.attendance_status or "-").lower(), (report.dpr_status or "-").lower()
	)


def part_names() -> dict:
	return {approvals.ATTENDANCE: _("attendance"), approvals.WORK: _("DPR")}


def waiting_title(count: int) -> str:
	return _("{0} report(s) wait for your approval").format(count)


def _mine(request) -> str:
	rows = api.my_site_reports()
	if request.project:
		names = set(frappe.get_all(REPORT, filters={"project": request.project}, pluck="name"))
		rows = [r for r in rows if r["name"] in names]
	if request.day:
		rows = [r for r in rows if r["report_date_label"] == formatdate(request.day)]
	if not rows:
		return f"<p>{_('No site report in the last {0} days.').format(api.EDIT_DAYS)} {_('To start one, send “Fill today’s DPR”.')}</p>"
	details = {
		r.name: r
		for r in frappe.get_all(
			REPORT,
			filters={"name": ["in", [r["name"] for r in rows]]},
			fields=["name", "status", "attendance_status", "dpr_status"],
		)
	}
	table = []
	for row in rows:
		status = status_words(details[row["name"]])
		table.append([row["report_date_label"], row["project_label"], status, (_("Open"), engine.form_url(row["name"]))])
	columns = 3 if _links_hidden() else 4
	head = [_("Date"), _("Project"), _("Status"), ""]
	return f"<p><strong>{_('Your DPRs')}</strong></p>" + _table(head[:columns], [cells[:columns] for cells in table])


def _waiting(request) -> str:
	if not any(approvals.can_approve(part) for part in approvals.STATUS):
		return f"<p>{_('You do not approve DPRs. Send “My DPR status” to see where yours are.')}</p>"
	names = part_names()
	rows = [
		[r["report_date_label"], r["project_label"], ", ".join(names[p] for p in r["waiting"]), (_("Open"), engine.form_url(r["name"]))]
		for r in api.my_site_reports()
		if r["waiting"]
	]
	if not rows:
		return f"<p>✅ {_('Nothing waits for your approval.')}</p>"
	return f"<p><strong>{waiting_title(len(rows))}</strong></p>" + _table(
		[_("Date"), _("Project"), _("To approve"), ""], rows
	)


def _missing(request) -> str:
	projects = None if _sees_every_project() else my_projects()
	day = request.day or getdate(now_datetime())
	data = engine.status_data(day, projects)
	late = [r for r in data["projects"] if r["status"] != "Submitted"]
	if not data["projects"]:
		return f"<p>{_('No site was asked for a DPR on {0} yet.').format(formatdate(day))}</p>"
	summary = _("{0} of {1} sites sent the DPR of {2}.").format(data["summary"]["submitted"], len(data["projects"]), formatdate(day))
	if not late:
		return f"<p>✅ {summary}</p>"
	return f"<p>{summary} <strong>{_('Not sent')}:</strong></p>" + _table(
		[_("Project"), _("Engineer"), _("Reminders"), _("Days in a row")],
		[[r["label"], ", ".join(r["engineers"]) or _("no engineer set"), r["follow_ups_sent"], r["missed_in_a_row"]] for r in late],
	)


def _help(note: str | None = None) -> str:
	about = {
		"fill": _("opens the DPR of your project, or tells you who sent it"),
		"mine": _("your last DPRs and their approvals"),
		"waiting": _("sent reports that need you"),
		"missing": _("sites whose DPR is not in"),
		"explain": _("today against the usual, and why I ask about it"),
		"answer": _("one question at a time, here in the chat"),
		"people": _("against the roster"),
		"material": _("each material against its usual day"),
		"work": _("today, so far and what is left"),
	}
	shown, items = set(), []
	for topic, text in _questions_for_me():
		if topic in about and topic not in shown:
			shown.add(topic)
			items.append(f"<strong>{escape(text)}</strong>: {escape(about[topic])}")
	intro = note or _("I help with the daily DPR of your site.")
	return (
		f"<p>{intro} {_('Pick a question below, or type it:')}</p>{_list(items)}"
		f"<p>{_('Add a project number or a date when you need another one, for example “material 1145 yesterday”.')}</p>"
	)


# ---------------------------------------------------------------- one report, explained


def report_to_show(project: str, day=None):
	"""The asked day's report; without a day today's when it has entries, else the last one sent."""
	fields = {"project": project}
	if day:
		name = frappe.db.get_value(REPORT, {**fields, "report_date": getdate(day)}, "name")
	else:
		today = getdate(now_datetime())
		name = frappe.db.get_value(REPORT, {**fields, "report_date": today}, "name")
		report = frappe.get_doc(REPORT, name) if name else None
		if not report or not (report.status == "Submitted" or report.workers or report.work_items):
			name = frappe.db.get_value(
				REPORT, {**fields, "report_date": ["<=", today], "status": "Submitted"}, "name", order_by="report_date desc"
			)
	return frappe.get_doc(REPORT, name) if name else _from_dprs(project, day)


def _from_dprs(project: str, day=None):
	"""No site report: the same picture (not saved) from the DPRs entered in the ERP, else None."""
	filters = {"project": project, "docstatus": 1, "date": getdate(day) if day else ["<=", getdate(now_datetime())]}
	last = frappe.db.get_value(DPR, filters, "date", order_by="date desc")
	if not last:
		return None
	dprs = frappe.get_all(DPR, filters={**filters, "date": last}, fields=["name", "boq_item", "area_covered", "project_sites"])
	labels = _boq_labels([d.boq_item for d in dprs])
	roster = engine.roster_for(project, last)
	report = frappe.new_doc(REPORT)
	report.update({"project": project, "report_date": last, "roster_workers": roster.workers if roster else 0})
	for d in dprs:
		label, unit = labels.get(d.boq_item, (d.boq_item, ""))
		report.append(
			"work_items",
			{"boq_item": d.boq_item, "label": label, "unit": unit, "qty": flt(d.area_covered), "project_site": d.project_sites},
		)
	where = {d.name: d for d in dprs}
	for m in frappe.get_all(
		"DPR Material",
		filters={"parenttype": DPR, "parent": ["in", list(where)]},
		fields=["parent", "item_code", "qty"],
	):
		item = frappe.get_cached_value("Item", m.item_code, ["item_name", "stock_uom"], as_dict=True) or frappe._dict()
		report.append(
			"materials",
			{
				"item_code": m.item_code, "item_name": item.item_name, "uom": item.stock_uom, "qty": flt(m.qty),
				"source": "Issued in ERP", "boq_item": where[m.parent].boq_item, "project_site": where[m.parent].project_sites,
			},
		)  # fmt: skip
	report.flags.from_dprs = True
	return report


def _about_report(title: str, build):
	def answer(request) -> str:
		_check_project(request.project)
		report = report_to_show(request.project, request.day)
		label = escape(engine._project_label(request.project))
		if not report:
			when = formatdate(request.day) if request.day else _("the last days")
			return (
				f"<p>{_('There is no site report of {0} for {1}.').format(label, when)} "
				f"{_('To start one, send “Fill today’s DPR”.')}</p>"
			)
		if report.flags.from_dprs:
			state = f"<br>{_('No site report was sent; this is from the DPRs in the ERP.')}"
		else:
			state = "" if report.status == "Submitted" else f" ({_('not sent yet')})"
		heading = f"<p><strong>{escape(title)}</strong><br>{label}, {formatdate(report.report_date)}{state}</p>"
		return heading + build(report, request)

	return answer


def _people(report, request) -> str:
	if report.flags.from_dprs:
		return f"<p>{_('Attendance was not reported. The roster has {0} workers.').format(cint(report.roster_workers))}</p>"
	rows = form_data.workers(report, form_data.roster_people(report.project, report.report_date))
	if not report.workers and report.status != "Submitted":
		return f"<p>{_('Attendance is not marked yet. The roster has {0} workers.').format(cint(report.roster_workers))}</p>" + _link(
			report, _("Mark attendance")
		)
	staff = [f"{w['employee_name']} ({_(w['staff_role'])}{', ' + _('absent') if w['status'] == 'Absent' else ''})" for w in rows if w["staff_role"]]
	extra = [f"{w['employee_name']} {w['extra_hours']:g} h" for w in rows if w["extra_hours"]]
	rows = [w for w in rows if not w["staff_role"]]
	named = len({w["employee"] for w in rows if w["status"] == "Present"})
	present = cint(report.labour_worked) if report.labour_worked is not None else named
	lines = [f"{_('Roster')}: {cint(report.roster_workers)}", f"{_('Present')}: <strong>{present}</strong>"]
	if cint(report.subcontractor_workers):
		lines.append(f"{_('Outside workers')}: {cint(report.subcontractor_workers)}")
	absent = [w["employee_name"] for w in rows if w["status"] == "Absent"]
	moved = [f"{w['employee_name']} → {engine._project_label(w['moved_to'])}" for w in rows if w["status"] == "Moved"]
	arrived = [f"{w['employee_name']} ({_('from')} {w['moved_from']})" for w in rows if w["moved_from"]]
	added = [w["employee_name"] for w in rows if w["status"] == "Present" and not w["on_roster"] and not w["moved_from"]]
	for title, names in (
		(_("Absent"), absent), (_("Moved to another site"), moved), (_("Came from another site"), arrived), (_("Not on the roster"), added),
		(_("Engineer and foreman"), staff), (_("Extra hours"), extra),
	):  # fmt: skip
		if names:
			names = list(dict.fromkeys(names))
			more = f" +{len(names) - MAX_ROWS}" if len(names) > MAX_ROWS else ""
			lines.append(f"{title}: <strong>{len(names)}</strong>: {escape(', '.join(names[:MAX_ROWS]))}{more}")
	return _list(lines)


def material_lines(report, item: str = "") -> list[str]:
	"""Each material in words: how much, for which work, and how that compares with a usual day."""
	cfg = checks.settings_values(engine.get_settings())
	history, _days = checks.material_history(report.project, report.report_date, cfg.days)
	work = {form_data.line_key(w): w for w in report.work_items}
	uses: dict[str, list] = {}
	for m in report.materials:
		row = work.get(form_data.line_key(m))
		if row and flt(row.qty) and flt(m.qty):
			unit, each = row.unit or _("unit"), flt(m.qty) / flt(row.qty)
			rate = _("{0} per {1}").format(f"{each:.3g}", unit) if each >= 1 else _("1 for every {0} {1}").format(f"{1 / each:.3g}", unit)
			uses.setdefault(checks.material_key(m), []).append(
				_("{0} for {1} {2} of {3} ({4})").format(checks._qty(m.qty), checks._qty(row.qty), unit, row.label, rate)
			)
	lines = []
	for key, today in checks.today_materials(report).items():
		if item and item.lower() not in f"{today['label']} {today['item_code'] or ''}".lower():
			continue
		uom = today.get("uom") or ""
		used = history.get(key) or {}
		text = f"<strong>{escape(today['label'] or '')}: {checks._qty(today['qty'])} {escape(uom)}</strong>"
		if len(used) >= 2:
			usual = sum(used.values()) / len(used)
			text += ". " + _("Usual is {0} {1} a day ({2} days in the last {3})").format(
				checks._qty(usual), escape(uom), len(used), cfg.days
			)
			text += f": {_compared(today['qty'], usual, cfg.factor)}"
		elif used:
			text += ". " + _("Used on only 1 other day in the last {0}, too little to compare").format(cfg.days)
		else:
			text += ". " + _("Not used here in the last {0} days").format(cfg.days)
		if uses.get(key):
			text += "".join(f"<br>{escape(use)}" for use in uses[key])
		lines.append(text)
	return lines


def _compared(value: float, usual: float, factor: float) -> str:
	if usual <= 0:
		return _("nothing to compare")
	ratio = value / usual
	if ratio > factor:
		return f"⚠️ <strong>{checks._qty(ratio)}x {_('the usual')}</strong>"
	if ratio < 1 / factor:
		return _("less than usual ({0}%)").format(round(ratio * 100))
	return _("in the usual range")


def _material(report, request) -> str:
	lines = material_lines(report, request.left)
	if not lines:
		if request.left:
			return f"<p>{_('“{0}” is not in this report.').format(escape(request.left))}</p>"
		return f"<p>{_('No material in this report.')}</p>"
	return _list(lines)


def work_lines(report) -> list[str]:
	"""Each work line in words: quantity, people, the usual day, and what is left of the contract."""
	cfg = checks.settings_values(engine.get_settings())
	progress = form_data.boq_progress(report.project)
	sites = form_data.site_names(report.project)
	usual = _usual_work(report.project, report.report_date, cfg.days)
	lines_per_item = Counter(row.boq_item for row in report.work_items)
	lines = []
	for row in report.work_items:
		unit = escape(row.unit or "")
		place = f" ({escape(sites[row.project_site])})" if row.project_site in sites else ""
		text = f"<strong>{escape(row.label or '')}: {checks._qty(row.qty)} {unit}</strong>{place}"
		people = cint(row.worker_count) + cint(row.get("subcontractors"))
		if people and flt(row.qty):
			text += f". {_('{0} people, {1} {2} each').format(people, checks._qty(flt(row.qty) / people), unit)}"
		# The usual is per day for the whole item, so it only compares with a single line
		if usual.get(row.boq_item) and lines_per_item[row.boq_item] == 1:
			days, average = usual[row.boq_item]
			text += f". {_('Usual is {0} {1} a day ({2} days)').format(checks._qty(average), unit, days)}: "
			text += _compared(flt(row.qty), average, cfg.factor)
		about = progress.get(row.boq_item)
		if about and flt(row.qty) > about["total"]:
			text += "<br>" + _("⚠️ The BOQ quantity is only {0} {1}, so there is no balance to show").format(
				checks._qty(about["total"]), unit
			)
		elif about:
			text += "<br>" + _("Approved so far {0} of {1} {2}, balance {3}").format(
				checks._qty(about["done"]), checks._qty(about["total"]), unit, checks._qty(about["balance"])
			)
		lines.append(text)
	return lines


def _usual_work(project: str, day, days: int) -> dict:
	"""{BOQ Item: (days worked, average quantity on those days)} from the submitted DPRs before the day."""
	rows = frappe.db.sql(
		"""select boq_item, date, sum(area_covered) as qty from `tabDaily Progress Record`
		where project = %s and docstatus = 1 and date between %s and %s group by boq_item, date""",
		(project, add_days(day, -days), add_days(day, -1)),
		as_dict=True,
	)
	found: dict[str, list] = {}
	for row in rows:
		if flt(row.qty) > 0:
			found.setdefault(row.boq_item, []).append(flt(row.qty))
	return {item: (len(values), sum(values) / len(values)) for item, values in found.items() if len(values) >= 2}


def _work(report, request) -> str:
	lines = work_lines(report)
	if lines:
		return _list(lines)
	return f"<p>{escape(report.work_done) if report.work_done else _('No work is entered in this report.')}</p>"


def _explain(report, request) -> str:
	if request.left:  # "why so much cement"
		return _material(report, request) + _points(report, request.left)
	parts = []
	if report.workers or report.status == "Submitted":
		parts.append(f"<p><strong>{_('People')}</strong></p>{_people(report, request)}")
	for title, lines in ((_("Work"), work_lines(report)), (_("Material"), material_lines(report))):
		if lines:
			parts.append(f"<p><strong>{title}</strong></p>{_list(lines)}")
	return "".join(parts) + _points(report)


def _points(report, item: str = "") -> str:
	"""What I ask or warn about, why, and the answer the site gave."""
	if report.flags.from_dprs:
		return ""
	if report.status == "Submitted":
		rows = [c.as_dict() for c in report.checks]
	else:
		rows = checks.run_checks(report, engine.get_settings())
	rows = [c for c in rows if c.get("severity") != checks.INFO and (not item or item.lower() in (c.get("detail") or "").lower())]
	if not rows:
		return "" if item else f"<p>✅ {_('Nothing unusual in this report.')}</p>"
	lines, to_answer = [], 0
	for c in rows:
		text = escape(c.get("detail") or "")
		if cint(c.get("needs_answer")):
			text += f"<br><strong>{escape(c.get('question') or '')}</strong> "
			if c.get("answer"):
				text += f"{_('Answer')}: “{escape(c['answer'])}”"
				text += "" if engine._answer_status(frappe._dict(c)) in engine.EXPLAINED else f" ({_('not clear yet')})"
			else:
				text += _("No answer yet.")
			to_answer += engine._answer_status(frappe._dict(c)) not in engine.EXPLAINED
		lines.append(text)
	html = f"<p><strong>⚠️ {_('Points to check')}</strong></p>{_list(lines)}"
	if to_answer and report.status == "Submitted":
		html += f"<p>{_('Send “Answer the open questions” to answer here.')}</p>"
	elif to_answer:
		html += f"<p>{_('I will ask this when you send the report. You can answer in the form before that.')}</p>"
	return html


# ---------------------------------------------------------------- answering questions one by one


def open_questions(project: str | None = None) -> list[str]:
	"""Questions not explained yet, on the reports this person may open; the newest report first."""
	filters = {"employee": engine.employee().key, "status": ["in", [*questions.OPEN_STATES, "Escalated"]], "reference_doctype": REPORT}
	if project:
		filters["project"] = project
	else:
		mine = my_projects()
		if mine or not _sees_every_project():
			filters["project"] = ["in", mine or [""]]
	rows = frappe.get_all(
		questions.DOCTYPE,
		filters=filters,
		fields=["name", "reference_name"],
		order_by="asked_at desc, number asc",
		limit_page_length=50,
	)
	allowed = {}
	for name in {r.reference_name for r in rows}:
		allowed[name] = frappe.db.exists(REPORT, name) and api.can_access(frappe.get_doc(REPORT, name))
	return [r.name for r in rows if allowed[r.reference_name]]


def _answer(request) -> str:
	names = open_questions(request.project)
	state = frappe._dict(project=request.project or _state().project, questions=names, total=len(names))
	if not names:
		_remember({"project": state.project})
		return f"<p>✅ {_('No open question. Thank you.')}</p>"
	return _show_question(state)


def _show_question(state, intro: str = "") -> str:
	"""The first question that is still open; the next message is its answer."""
	while state.questions:
		question = frappe.get_doc(questions.DOCTYPE, state.questions[0])
		if question.status in (*questions.OPEN_STATES, "Escalated"):
			break
		state.questions = state.questions[1:]
	else:
		_remember({"project": state.project})
		return f"{intro}<p>✅ {_('That was the last question. Thank you.')}</p>"
	state.question_at = str(now_datetime())
	_remember(state)
	day = frappe.db.get_value(REPORT, question.reference_name, "report_date")
	number = _("Question {0} of {1}").format(state.total - len(state.questions) + 1, state.total)
	return (
		f"{intro}<p>{number}: {escape(engine._project_label(question.project))}, {formatdate(day)}</p>"
		f"<p>{escape(question.detail or '')}<br><strong>{escape(question.question)}</strong></p>"
		f"<p>{_('Type the reason: which work, where, and why.')}</p>"
	)


def _next_question(state, intro: str = "") -> str:
	state.questions = state.questions[1:]
	if not state.questions:
		_remember({"project": state.project})
		return f"{intro}<p>{_('That was the last question. Thank you.')}</p>"
	return _show_question(state, intro)


def save_answer(name: str, text: str, via: str = "chat"):
	"""Save and judge the person's answer. Returns the question, or None when it needs no answer any more."""
	question = frappe.get_doc(questions.DOCTYPE, name)
	if question.reference_doctype != REPORT or not api.can_access(frappe.get_doc(REPORT, question.reference_name)):
		frappe.throw(_("You are not on the site team of this project."), frappe.PermissionError)
	if question.status not in (*questions.OPEN_STATES, "Escalated"):
		return None
	questions.record_answer(question, text, frappe.session.user, via=via)
	return question


def _take_answer(state, name: str, text: str) -> str:
	numbered = questions.split_answers(text) if len(state.questions) > 1 else {}
	if numbered:  # "1. … 2. …" for the questions sent together
		for number, answer in numbered.items():
			if number <= len(state.questions):
				save_answer(state.questions[number - 1], answer)
		return _show_question(state, f"<p>{_('Noted ✅')}</p>")
	question = save_answer(name, text)
	if not question:  # answered elsewhere meanwhile
		return _show_question(state)
	status = question.status
	if status == "Not Clear" and cint(question.pushbacks) < questions.MAX_PUSHBACKS:
		frappe.db.set_value(questions.DOCTYPE, name, "pushbacks", cint(question.pushbacks) + 1, update_modified=False)
		state.question_at = str(now_datetime())
		_remember(state)
		return (
			f"<p>{escape(question.answer_note or '')} {_('Please say which work and where, and why it was different')}: "
			f"<strong>{escape(question.question)}</strong></p>"
		)
	return _next_question(state, f"<p>{_('Saved.') if status == 'Not Clear' else _('Noted ✅')}</p>")


# ---------------------------------------------------------------- html


def _list(items: list[str]) -> str:
	"""Items are HTML already."""
	more = f"<li>… +{len(items) - MAX_ROWS}</li>" if len(items) > MAX_ROWS else ""
	return "<ul>" + "".join(f"<li>{i}</li>" for i in items[:MAX_ROWS]) + more + "</ul>"


def _table(headers: list[str], rows: list[list]) -> str:
	"""Cells are escaped; (text, url) is a link."""

	def cell(value) -> str:
		if isinstance(value, tuple):
			return f'<a href="{escape(value[1])}">{escape(value[0])}</a>'
		return escape(str(value))

	head = "".join(f"<th>{escape(h)}</th>" for h in headers)
	body = "".join("<tr>" + "".join(f"<td>{cell(v)}</td>" for v in row) + "</tr>" for row in rows[:MAX_ROWS])
	more = f"<p>… +{len(rows) - MAX_ROWS}</p>" if len(rows) > MAX_ROWS else ""
	return f"<table><tbody><tr>{head}</tr>{body}</tbody></table>{more}"


def _link(report, label: str) -> str:
	if _links_hidden():
		return ""
	return f"<p>👉 {engine._form_link(report.name, label)}</p>"


GENERAL = {"help": lambda request: _help(), "mine": _mine, "waiting": _waiting, "missing": _missing, "answer": _answer}
PROJECT_TOPICS = {
	"fill": _fill,
	"explain": _about_report(_("The numbers explained"), _explain),
	"people": _about_report(_("Present and absent"), _people),
	"material": _about_report(_("Material used and the usual"), _material),
	"work": _about_report(_("Work done and balance"), _work),
}
