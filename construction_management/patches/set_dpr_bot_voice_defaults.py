# Copyright (c) 2026, Construction Management
# License: MIT

"""DPR Bot Settings already exists, so the defaults of its new voice fields are not filled in by themselves."""

import frappe

from construction_management.dpr_bot.openrouter import SETTINGS
from construction_management.dpr_bot.voice import DEFAULT_MODEL


def execute():
	if not frappe.db.get_single_value(SETTINGS, "voice_model"):
		frappe.db.set_single_value(SETTINGS, {"voice_model": DEFAULT_MODEL, "voice_notes": 1})
