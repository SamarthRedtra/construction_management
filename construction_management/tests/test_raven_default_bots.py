# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from construction_management.ai_employees import registry


class TestRavenDefaultBots(IntegrationTestCase):
	def test_enabled_assistants_are_marked_for_every_raven_user(self):
		from raven.api.raven_users import get_list

		expected = {e.bot().raven_user for e in registry.get_employees().values() if e.enabled()}
		self.assertTrue(expected)
		self.assertEqual({u["name"] for u in get_list() if u["is_default_bot"]}, expected)

	def test_chat_members_still_load(self):
		from raven.api.chat import get_channel_members

		member = frappe.get_all("Raven Channel Member", filters={"user_id": "DPR Assistant"}, fields=["channel_id"], limit=1)
		if not member:
			self.skipTest("Needs a chat with the DPR Assistant")
		self.assertIn("DPR Assistant", get_channel_members(member[0].channel_id))

	def test_switched_off_assistant_is_not_shown(self):
		dpr = registry.get_employee("dpr_assistant")
		bot = dpr.bot().raven_user
		with patch.object(type(dpr), "enabled", return_value=False):
			self.assertNotIn(bot, registry.raven_default_bots())

	def test_a_failing_hook_does_not_stop_raven(self):
		from raven.api.raven_users import get_default_bots

		with patch.object(frappe, "get_hooks", return_value=["no.such.method"]), patch.object(frappe, "log_error"):
			self.assertEqual(get_default_bots(), set())

	def test_people_see_the_new_name_and_the_old_one_still_works(self):
		from construction_management.dpr_bot import engine

		bot = frappe.get_doc("Raven Bot", engine.BOT_NAME)
		bot.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Raven User", bot.raven_user, "full_name"), engine.BOT_TITLE)
		for name in ("dpr_assistant", "DPR Assistant", "Aamaliya", "aamaliya (operations bot)"):
			self.assertEqual(registry.get_employee(name).key, "dpr_assistant")
