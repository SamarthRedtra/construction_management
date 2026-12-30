# Copyright (c) 2026, Construction Management
# License: MIT

"""DPR Bot Settings already exists, so the defaults of its new AI fields are not filled in by themselves."""

import frappe

from construction_management.dpr_bot.openrouter import DEFAULT_MODEL, SETTINGS


def execute():
	# No model yet: nobody has set these fields, a stored 0 only means the settings were saved since
	if not frappe.db.get_single_value(SETTINGS, "ai_model"):
		frappe.db.set_single_value(SETTINGS, {"ai_model": DEFAULT_MODEL, "ai_zero_retention": 1})
