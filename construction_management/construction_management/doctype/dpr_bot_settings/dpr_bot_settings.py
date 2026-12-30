# Copyright (c) 2026, Construction Management
# License: MIT

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, get_time


class DPRBotSettings(Document):
	def validate(self):
		from construction_management.dpr_bot.engine import parse_times, skip_days

		follow_ups = parse_times(self.follow_up_times)
		self.follow_up_times = ", ".join(t.strftime("%H:%M") for t in follow_ups)
		skip_days(self)
		ask_at = get_time(self.ask_time or "17:00:00")
		report_at = get_time(self.ceo_report_time or "21:00:00")
		if report_at <= ask_at:
			frappe.throw(_("The CEO report time must be after the ask time."))
		if any(t <= ask_at or t >= report_at for t in follow_ups):
			frappe.throw(_("Follow-up times must be between the ask time and the CEO report time."))
		if cint(self.chat_report) and not self.openrouter_api_key:
			frappe.throw(_("Enter the OpenRouter API key to take the report by chat."))
		if cint(self.enabled):
			if cint(self.pilot_mode) and not [r for r in self.pilot_projects if r.project]:
				frappe.throw(_("Add at least one pilot project, or turn pilot mode off."))
			if not [r for r in self.ceo_users if r.user]:
				frappe.throw(_("Add at least one user to send the CEO report to."))
			if not frappe.db.exists("Raven Bot", self.bot or "DPR Assistant"):
				frappe.throw(_("Raven Bot {0} does not exist.").format(self.bot or "DPR Assistant"))
