# Copyright (c) 2026, Construction Management
# License: MIT

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt


class SiteDailyReport(Document):
	def validate(self):
		duplicate = frappe.db.get_value(
			"Site Daily Report",
			{"project": self.project, "report_date": self.report_date, "name": ["!=", self.name]},
		)
		if duplicate:
			frappe.throw(
				_("{0} already has a site report for {1}: {2}").format(
					self.project, frappe.format(self.report_date, "Date"), duplicate
				),
				frappe.DuplicateEntryError,
			)
		self.total_overheads = sum(flt(row.amount) for row in self.overheads)

	def on_change(self):
		from construction_management.dpr_bot import chat_status

		chat_status.on_report_change(self)

	def on_trash(self):
		from construction_management.dpr_bot import chat_status

		if chat_status.engine.ready():
			chat_status.close_threads(self)

	def after_delete(self):
		from construction_management.dpr_bot import chat_status

		chat_status.on_report_deleted(self)
