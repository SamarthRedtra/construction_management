# Copyright (c) 2026, Construction Management
# License: MIT

"""The DPR Assistant as an AI employee (registered in hooks.py ``ai_employees``)."""

from __future__ import annotations

import frappe
from frappe.utils import getdate, now_datetime

from construction_management.ai_employees.base import AIEmployee
from construction_management.dpr_bot import engine


class DPRAssistant(AIEmployee):
	key = "dpr_assistant"
	title = engine.BOT_SHORT
	other_names = (engine.BOT_NAME, engine.BOT_TITLE)
	description = (
		"Every evening asks the site engineer of each active project (Daily Roster) for the daily site report "
		"in the project's Raven channel, checks it against the project's last days, asks why when material, "
		"overheads or labour look wrong, follows up, escalates what is not explained to the CEO and sends the "
		"CEO a daily summary."
	)
	settings_doctype = engine.SETTINGS
	steps = engine.STEPS

	def installed(self) -> bool:
		return bool(engine.ready())

	def bot_name(self) -> str:
		return self.settings().get("bot") or engine.BOT_NAME

	def escalation_recipients(self) -> list[str]:
		return [row.user for row in self.settings().ceo_users if row.user]

	def schedule(self) -> str:
		view = engine.settings_view()
		follow = ", ".join(view["follow_up_times"]) or "none"
		scope = "pilot projects only" if view["pilot_mode"] else "all open projects"
		return f"asks at {view['ask_time']}, reminders {follow}, CEO report {view['ceo_report_time']} ({scope})"

	def settings_view(self) -> dict:
		return engine.settings_view()

	def update_settings(self, changes: dict) -> dict:
		return engine.update_settings(changes)

	def tick(self, now=None) -> None:
		engine.tick(now)

	def run(self, step: str, day=None, project: str | None = None) -> dict:
		return engine.run_step(step, day, project)

	def status(self, day=None, projects: list[str] | None = None) -> dict:
		return engine.status_data(getdate(day) if day else now_datetime().date(), projects)

	def on_answer(self, question) -> None:
		engine.mirror_answer(question)


def shown_name(doc, method=None) -> None:
	"""Raven User before_validate: saving the Raven Bot writes its record name back; people see BOT_TITLE."""
	if doc.type == "Bot" and doc.bot == engine.BOT_NAME and doc.full_name == engine.BOT_NAME:
		doc.full_name = doc.first_name = engine.BOT_TITLE
