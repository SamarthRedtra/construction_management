"""What every AI employee implements.

An AI employee is a Raven bot with a job: on a schedule it asks people for something, checks what
they send, follows up, asks "why?" when something looks wrong, escalates what is not explained to
the CEO's personal chat, and reports. Subclass ``AIEmployee`` and register the class in hooks.py:

    ai_employees = ["my_app.my_bot.employee.MyBot"]

The framework gives you Raven helpers (``raven``), the question lifecycle (``questions``) and the
activity timeline (``activity``); the registry runs ``tick()`` every 5 minutes for enabled employees
and exposes every employee to Claude (status, escalations, activity, run a step).
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import now_datetime


class AIEmployee:
	#: Short, stable id, e.g. "dpr_assistant" (used by Claude and in the logs).
	key: str = ""
	#: Earlier or longer names that are accepted too.
	other_names: tuple = ()
	#: What people see, e.g. "Aamaliya".
	title: str = ""
	#: One or two sentences: the job this employee does.
	description: str = ""
	#: Single DocType with this employee's settings (must have ``enabled`` and ``bot``).
	settings_doctype: str | None = None
	#: Steps that can be run on demand (Desk / Claude), e.g. ("ask", "follow_up", "ceo_report").
	steps: tuple[str, ...] = ()

	# ------------------------------------------------------------ settings

	def settings(self):
		return frappe.get_single(self.settings_doctype) if self.settings_doctype else frappe._dict()

	def installed(self) -> bool:
		from construction_management.ai_employees.raven import raven_ready

		return raven_ready() and (not self.settings_doctype or bool(frappe.db.exists("DocType", self.settings_doctype)))

	def enabled(self) -> bool:
		return self.installed() and bool(frappe.utils.cint(self.settings().get("enabled")))

	def bot_name(self) -> str:
		return self.settings().get("bot") or self.title

	def shown_to(self, user: str) -> bool:
		"""Whether this person sees the bot in Raven's sidebar without looking for it."""
		return True

	def bot(self):
		from construction_management.ai_employees.raven import get_bot

		return get_bot(self.bot_name())

	def escalation_recipients(self) -> list[str]:
		"""Who gets what people did not explain (the CEO). Override to change."""
		return []

	def schedule(self) -> str:
		"""Plain words: when this employee works, e.g. "asks at 17:00, reminders 18:30, 20:00"."""
		return ""

	def settings_view(self) -> dict:
		return {"enabled": self.enabled()}

	def update_settings(self, changes: dict) -> dict:
		frappe.throw(_("{0} has no settings that can be changed here.").format(self.title))

	# ------------------------------------------------------------ work

	def tick(self, now=None) -> None:
		"""Called every 5 minutes while enabled. Must be idempotent."""

	def run(self, step: str, day=None, project: str | None = None) -> dict:
		"""Run one step now (from Desk or Claude), ignoring the clock."""
		frappe.throw(_("{0} has no step {1}.").format(self.title, step))

	def status(self, day=None, projects: list[str] | None = None) -> dict:
		"""What happened on a day: {"summary": {...}, ...}."""
		return {"summary": {}}

	def on_answer(self, question) -> None:
		"""A question this employee asked got an answer (or a new status). Mirror it if needed."""

	# ------------------------------------------------------------ for Claude

	def describe(self, day=None) -> dict:
		from construction_management.ai_employees import questions

		day = day or now_datetime().date()
		try:
			summary = self.status(day).get("summary") if self.installed() else None
		except Exception:
			frappe.log_error(title=f"AI employee {self.key}: status failed")
			summary = None
		return {
			"key": self.key,
			"title": self.title,
			"description": self.description,
			"installed": self.installed(),
			"enabled": self.enabled(),
			"bot": self.bot_name() if self.installed() else None,
			"schedule": self.schedule() if self.installed() else "",
			"steps": list(self.steps),
			"settings": self.settings_doctype,
			"today": summary,
			"open_escalations": questions.count_open(self.key, escalated_only=True),
			"waiting_for_answers": questions.count_open(self.key),
		}
