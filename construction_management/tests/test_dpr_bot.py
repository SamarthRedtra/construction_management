# Copyright (c) 2026, Construction Management
# License: MIT

"""DPR Assistant: ask, follow up, submit, CEO report, all on a patched clock."""

import unittest
from datetime import datetime
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, today

from construction_management.ai_employees import questions, registry
from construction_management.dpr_bot import api, engine

MRG = "M R G INSULATION WORKS L.L.C"
DAY = getdate(today())  # the edit window and "late" are measured from the real date


def at(hhmm: str, day=DAY) -> datetime:
	return datetime.combine(getdate(day), datetime.strptime(hhmm, "%H:%M").time())


def _user(email: str, first_name: str) -> str:
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{"doctype": "User", "email": email, "first_name": first_name, "send_welcome_email": 0, "enabled": 1}
		).insert(ignore_permissions=True)
	from construction_management.raven_integrations.project_channel import _ensure_raven_user_for_user

	_ensure_raven_user_for_user(email)
	return email


def _employee(first_name: str, user: str | None = None) -> str:
	existing = frappe.db.get_value("Employee", {"first_name": first_name, "company": MRG})
	if existing:
		return existing
	doc = frappe.get_doc(
		{
			"doctype": "Employee",
			"first_name": first_name,
			"gender": "Male",
			"date_of_birth": "1990-01-01",
			"date_of_joining": "2024-01-01",
			"company": MRG,
			"status": "Active",
			"user_id": user,
		}
	)
	doc.flags.ignore_mandatory = True
	doc.insert(ignore_permissions=True)
	return doc.name


class DPRBotTestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Company", MRG) or not engine.ready():
			raise unittest.SkipTest("Needs MRG, Raven and the DPR Assistant DocTypes")
		if not frappe.db.exists("DocType", "Daily Roster"):
			raise unittest.SkipTest("Needs Daily Roster")
		suffix = frappe.generate_hash(length=6)
		cls.engineer = _user(f"dpr-engineer-{suffix}@example.com", "Ravi")
		cls.coordinator = _user(f"dpr-coordinator-{suffix}@example.com", "Asha")
		cls.ceo = _user(f"dpr-ceo-{suffix}@example.com", "Chief")
		cls.outsider = _user(f"dpr-outsider-{suffix}@example.com", "Omar")
		cls.engineer_employee = _employee(f"DPR Engineer {suffix}", cls.engineer)
		cls.coordinator_employee = _employee(f"DPR Coordinator {suffix}", cls.coordinator)
		cls.worker = _employee(f"DPR Worker {suffix}")

		project = frappe.get_doc({"doctype": "Project", "project_name": f"TEST-DPR-BOT-{suffix}", "company": MRG})
		project.insert(ignore_permissions=True)
		project.append("custom_project_team", {"role": "Engineer", "employee": cls.engineer_employee})
		project.append("custom_project_team", {"role": "Project Coordinator", "employee": cls.coordinator_employee})
		project.save(ignore_permissions=True)
		cls.project = project.name
		cls.idle_project = frappe.get_doc(
			{"doctype": "Project", "project_name": f"TEST-DPR-IDLE-{suffix}", "company": MRG}
		).insert(ignore_permissions=True).name

		roster = frappe.get_doc(
			{
				"doctype": "Daily Roster",
				"date": DAY,
				"project": cls.project,
				"company": MRG,
				"engineer": cls.engineer_employee,
				"workers": [{"employee": cls.worker}],
			}
		)
		roster.flags.ignore_mandatory = True
		roster.insert(ignore_permissions=True)
		if frappe.db.has_column("Daily Roster", "custom_total_workers"):
			roster.db_set("custom_total_workers", 10)
		cls.roster_workers = 10 if frappe.db.has_column("Daily Roster", "custom_total_workers") else 1

		cls.saved_settings = frappe.get_single(engine.SETTINGS).as_dict()
		frappe.db.commit()

	@classmethod
	def tearDownClass(cls):
		for name in frappe.get_all(engine.REPORT, filters={"project": ["in", [cls.project, cls.idle_project]]}, pluck="name"):
			frappe.delete_doc(engine.REPORT, name, force=True, ignore_permissions=True)
		for project in (cls.project, cls.idle_project):
			frappe.db.delete(questions.DOCTYPE, {"project": project})
			frappe.db.delete("AI Employee Activity", {"project": project})
		frappe.db.delete("AI Employee Activity", {"reference_doctype": engine.SUMMARY, "project": ["is", "not set"]})
		for day in (DAY, add_days(DAY, 1)):
			if frappe.db.exists(engine.SUMMARY, str(day)):
				frappe.delete_doc(engine.SUMMARY, str(day), force=True, ignore_permissions=True)
		settings = frappe.get_single(engine.SETTINGS)
		for key in ("enabled", "pilot_mode", "require_roster", "skip_days", "ask_time", "follow_up_times",
					"escalate_on_last_follow_up", "ceo_report_time", "bot", "ask_for_explanations",
					"baseline_days", "spike_factor", "roster_tolerance_percent"):
			settings.set(key, cls.saved_settings.get(key))
		settings.set("pilot_projects", [{"project": r.project} for r in cls.saved_settings.get("pilot_projects") or []])
		settings.set("ceo_users", [{"user": r.user} for r in cls.saved_settings.get("ceo_users") or []])
		settings.flags.ignore_validate = True
		settings.save(ignore_permissions=True)
		frappe.db.commit()
		super().tearDownClass()

	def setUp(self):
		frappe.set_user("Administrator")
		for name in frappe.get_all(engine.REPORT, filters={"project": ["in", [self.project, self.idle_project]]}, pluck="name"):
			frappe.delete_doc(engine.REPORT, name, force=True, ignore_permissions=True)
		if frappe.db.exists(engine.SUMMARY, str(DAY)):
			frappe.delete_doc(engine.SUMMARY, str(DAY), force=True, ignore_permissions=True)
		from construction_management.raven_integrations.project_channel import get_channel_for_project

		for project in (self.project, self.idle_project):
			channel = get_channel_for_project(project)
			if channel:
				frappe.db.delete("Raven Message", {"channel_id": channel, "bot": "DPR Assistant"})
			frappe.db.delete(questions.DOCTYPE, {"project": project})
			frappe.db.delete("AI Employee Activity", {"project": project})
		dm = self._ceo_dm()
		if dm:
			frappe.db.delete("Raven Message", {"channel_id": dm})
		engine.update_settings(
			{
				"enabled": True,
				"pilot_mode": True,
				"pilot_projects": [self.project, self.idle_project],
				"require_roster": True,
				"skip_days": "",
				"ask_time": "17:00",
				"follow_up_times": "18:30, 20:00",
				"escalate_on_last_follow_up": True,
				"ceo_report_time": "21:00",
				"ceo_users": [self.ceo],
				"ask_for_explanations": True,
				"baseline_days": 14,
				"spike_factor": 2,
				"roster_tolerance_percent": 20,
			}
		)

	def tearDown(self):
		frappe.set_user("Administrator")

	# -------------------------------------------------------------- helpers

	def _report(self):
		name = frappe.db.get_value(engine.REPORT, {"project": self.project, "report_date": DAY})
		return frappe.get_doc(engine.REPORT, name) if name else None

	def _tick(self, hhmm: str, day=DAY):
		with patch.object(engine, "now_datetime", return_value=at(hhmm, day)):
			engine.tick()

	def _bot_messages(self, channel_id):
		return frappe.get_all(
			"Raven Message",
			filters={"channel_id": channel_id, "is_bot_message": 1, "bot": "DPR Assistant"},
			fields=["name", "text", "is_reply", "linked_message"],
			order_by="creation asc",
		)

	def _ask(self):
		self._tick("17:05")
		return self._report()

	def _ceo_dm(self):
		return engine.get_bot(engine.get_settings()).get_dm_channel_id(self.ceo)

	def _ceo_messages(self):
		dm = self._ceo_dm()
		return frappe.get_all("Raven Message", filters={"channel_id": dm}, pluck="text", order_by="creation asc") if dm else []

	def _reply(self, user, parent, text):
		frappe.set_user(user)
		report = self._report()
		frappe.get_doc(
			{
				"doctype": "Raven Message",
				"channel_id": report.channel_id,
				"text": f"<p>{text}</p>",
				"message_type": "Text",
				"is_reply": 1,
				"linked_message": parent,
			}
		).insert(ignore_permissions=True)
		frappe.set_user("Administrator")


class TestDPRBot(DPRBotTestCase):
	# -------------------------------------------------------------- settings

	def test_times_are_parsed_and_checked(self):
		self.assertEqual([t.strftime("%H:%M") for t in engine.parse_times("20:00, 18:30")], ["18:30", "20:00"])
		with self.assertRaises(frappe.ValidationError):
			engine.parse_times("half past six")
		with self.assertRaises(frappe.ValidationError):
			engine.update_settings({"follow_up_times": "16:00"})  # before the ask time

	def test_cannot_enable_without_ceo_recipient(self):
		with self.assertRaises(frappe.ValidationError):
			engine.update_settings({"ceo_users": []})

	# -------------------------------------------------------------- ask

	def test_nothing_happens_before_the_ask_time(self):
		self._tick("16:55")
		self.assertIsNone(self._report())

	def test_asks_rostered_projects_once_with_mention_and_form_link(self):
		report = self._ask()
		self.assertIsNotNone(report)
		self.assertEqual(report.status, "Pending")
		self.assertEqual(report.roster_workers, self.roster_workers)
		self.assertIn(self.engineer, report.engineer_users.splitlines())
		messages = self._bot_messages(report.channel_id)
		self.assertEqual(len(messages), 1)
		self.assertIn(f'data-id="{self.engineer}"', messages[0].text)
		self.assertIn(f"/site-report/{report.name}", messages[0].text)
		mentioned = frappe.get_all("Raven Mention", filters={"parent": messages[0].name}, pluck="user")
		self.assertIn(self.engineer, mentioned)
		# The idle project has no roster: not asked
		self.assertFalse(frappe.db.exists(engine.REPORT, {"project": self.idle_project}))
		# A second tick does not ask again
		self._tick("17:10")
		self.assertEqual(len(self._bot_messages(report.channel_id)), 1)

	def test_explicit_run_asks_a_project_without_roster(self):
		with patch.object(engine, "now_datetime", return_value=at("10:00")):
			result = engine.run_step("ask", DAY, self.idle_project)
		self.assertEqual(result["results"][0]["result"], "asked")

	def test_skip_days_are_respected(self):
		engine.update_settings({"skip_days": engine.WEEKDAYS[DAY.weekday()].title()})
		self._tick("17:05")
		self.assertIsNone(self._report())

	# -------------------------------------------------------------- follow up

	def test_follow_ups_then_escalation(self):
		report = self._ask()
		self._tick("18:00")
		self.assertEqual(len(self._bot_messages(report.channel_id)), 1)
		self._tick("18:35")
		self._tick("18:40")
		messages = self._bot_messages(report.channel_id)
		self.assertEqual(len(messages), 2)
		self.assertEqual(messages[1].linked_message, report.ask_message)
		self.assertNotIn(self.coordinator, messages[1].text)
		self._tick("20:05")
		messages = self._bot_messages(report.channel_id)
		self.assertEqual(len(messages), 3)
		self.assertIn(f'data-id="{self.coordinator}"', messages[2].text)
		report.reload()
		self.assertEqual(report.follow_ups_sent, 2)
		self.assertTrue(report.escalated)

	# -------------------------------------------------------------- submit

	def test_engineer_submits_and_bot_acknowledges(self):
		report = self._ask()
		frappe.set_user(self.engineer)
		with patch.object(api, "now_datetime", return_value=at("19:00")):
			payload = api.submit_site_report(
				report.name,
				{
					"labour_worked": 9,
					"staff_on_site": 2,
					"work_done": "Ducting insulation level 3, 120 m2 completed",
					"materials": [{"item_name": "Glasswool roll", "qty": 4, "uom": "Nos"}],
					"overheads": [{"category": "Transport", "description": "Bus", "amount": 150}],
				},
			)
		frappe.set_user("Administrator")
		self.assertEqual(payload["status"], "Submitted")
		self.assertTrue(payload["on_time"])
		self.assertIn("No site photos attached.", payload["quality_flags"])
		report.reload()
		self.assertEqual(report.total_overheads, 150)
		self.assertEqual(report.submitted_by, self.engineer)
		messages = self._bot_messages(report.channel_id)
		self.assertIn("Received", messages[-1].text)
		# Submitted reports get no more follow-ups
		self._tick("20:05")
		self.assertEqual(len(self._bot_messages(report.channel_id)), len(messages))

	def test_submit_needs_labour_and_work_done(self):
		report = self._ask()
		frappe.set_user(self.engineer)
		with self.assertRaises(frappe.ValidationError):
			api.submit_site_report(report.name, {"work_done": ""})

	def test_outsider_cannot_open_or_submit(self):
		report = self._ask()
		frappe.set_user(self.outsider)
		with self.assertRaises(frappe.PermissionError):
			api.get_site_report(report.name)
		with self.assertRaises(frappe.PermissionError):
			api.submit_site_report(report.name, {"labour_worked": 1, "work_done": "x" * 30})

	def test_coordinator_on_the_team_can_open(self):
		report = self._ask()
		frappe.set_user(self.coordinator)
		self.assertEqual(api.get_site_report(report.name)["name"], report.name)

	# -------------------------------------------------------------- CEO report and missed

	def test_ceo_report_is_sent_once_and_lists_missing_sites(self):
		report = self._ask()
		self._tick("21:05")
		summary = frappe.get_doc(engine.SUMMARY, str(DAY))
		self.assertEqual(summary.missing, 1)
		self.assertIn(self.ceo, summary.recipients)
		dms = self._ceo_messages()
		self.assertEqual(len(dms), 1)
		self.assertIn("Not submitted", dms[0])
		self._tick("21:10")
		self.assertEqual(len(self._ceo_messages()), 1)
		# No asking after the report went out
		self.assertEqual(report.name, self._report().name)

	def test_pending_reports_become_missed_next_day(self):
		report = self._ask()
		self._tick("00:05", add_days(DAY, 1))
		report.reload()
		self.assertEqual(report.status, "Missed")

	def test_status_data_counts(self):
		self._ask()
		data = engine.status_data(DAY, [self.project])
		self.assertEqual(data["summary"]["asked"], 1)
		self.assertEqual(data["summary"]["not_submitted"], 1)
		self.assertEqual(data["projects"][0]["engineers"], ["Ravi"])


class ReportHelpers:
	def _past(self, days_ago, item="Glasswool roll", qty=5, blockers="", overheads=0):
		doc = frappe.get_doc(
			{
				"doctype": engine.REPORT,
				"project": self.project,
				"report_date": add_days(DAY, -days_ago),
				"status": "Submitted",
				"labour_worked": 9,
				"work_done": f"Insulation work on level {days_ago}, ducts and pipes",
				"blockers": blockers,
				"materials": [{"item_name": item, "qty": qty, "uom": "Nos", "source": "Reported by site"}],
				"overheads": [{"category": "Transport", "amount": overheads}] if overheads else [],
			}
		)
		doc.insert(ignore_permissions=True)
		return doc

	def _submit(self, **data):
		report = self._ask()
		payload = {
			"labour_worked": self.roster_workers,
			"work_done": "Ducting insulation level 3, 120 m2 completed",
			"materials": [{"item_name": "Glasswool roll", "qty": 5, "uom": "Nos"}],
		}
		payload.update(data)
		frappe.set_user(self.engineer)
		with patch.object(api, "now_datetime", return_value=at("19:00")):
			out = api.submit_site_report(report.name, payload)
		frappe.set_user("Administrator")
		return report, out

	def _keys(self, out):
		return {c["key"].split(":")[0]: c for c in out["checks"]}


class TestDPRBotChecks(ReportHelpers, DPRBotTestCase):
	"""The analysis on submitted reports: compared with the project's own history."""

	def test_material_far_above_usual_is_questioned(self):
		for days_ago in (1, 2, 3):
			self._past(days_ago, qty=5)
		report, out = self._submit(materials=[{"item_name": "Glasswool roll", "qty": 20, "uom": "Nos"}])
		check = self._keys(out)["material-spike"]
		self.assertIn("usually 5", check["detail"])
		self.assertIn("4x", check["detail"])
		self.assertTrue(check["question"])
		# The bot's reply asks the question
		texts = [m.text for m in self._bot_messages(report.channel_id)]
		self.assertTrue(any("question" in t and "Glasswool" in t for t in texts))

	def test_usual_material_is_not_questioned(self):
		for days_ago in (1, 2, 3):
			self._past(days_ago, qty=5)
		_, out = self._submit(materials=[{"item_name": "Glasswool roll", "qty": 6, "uom": "Nos"}])
		self.assertNotIn("material-spike", self._keys(out))
		self.assertNotIn("material-new", self._keys(out))

	def test_new_material_is_questioned_once_there_is_history(self):
		for days_ago in (1, 2, 3):
			self._past(days_ago)
		_, out = self._submit(
			materials=[{"item_name": "Glasswool roll", "qty": 5, "uom": "Nos"}, {"item_name": "Aluminium tape", "qty": 10, "uom": "Nos"}]
		)
		self.assertIn("Aluminium tape", self._keys(out)["material-new"]["detail"])

	def test_answer_in_raven_is_saved_and_shown_to_the_ceo(self):
		for days_ago in (1, 2, 3):
			self._past(days_ago, qty=5)
		report, out = self._submit(materials=[{"item_name": "Glasswool roll", "qty": 20, "uom": "Nos"}], labour_worked=3)
		report.reload()
		self.assertTrue(report.questions_message)
		self.assertEqual(len([c for c in out["checks"] if c["question"]]), 2)  # labour vs roster + material
		frappe.set_user(self.engineer)
		frappe.get_doc(
			{
				"doctype": "Raven Message",
				"channel_id": report.channel_id,
				"text": "<p>1. Rest of the team was on leave 2. Rework on level 3 after the leak test</p>",
				"message_type": "Text",
				"is_reply": 1,
				"linked_message": report.questions_message,
			}
		).insert(ignore_permissions=True)
		frappe.set_user("Administrator")
		report.reload()
		answers = [c.answer for c in report.checks if c.needs_answer]
		self.assertEqual(answers, ["Rest of the team was on leave", "Rework on level 3 after the leak test"])
		self.assertIn("all questions answered", self._bot_messages(report.channel_id)[-1].text)
		self._tick("21:05")
		html = frappe.db.get_value(engine.SUMMARY, str(DAY), "message")
		self.assertIn("Needs your attention", html)
		self.assertIn("Rework on level 3 after the leak test", html)

	def test_unanswered_question_gets_one_reminder(self):
		for days_ago in (1, 2, 3):
			self._past(days_ago, qty=5)
		report, _ = self._submit(materials=[{"item_name": "Glasswool roll", "qty": 20, "uom": "Nos"}])
		count = len(self._bot_messages(report.channel_id))
		self._tick("20:05")  # first follow-up time after the 19:00 submission
		self._tick("20:10")
		messages = self._bot_messages(report.channel_id)
		self.assertEqual(len(messages), count + 1)
		self.assertIn("Still need a proper answer", messages[-1].text)
		self._tick("21:05")
		self.assertIn("no answer yet", frappe.db.get_value(engine.SUMMARY, str(DAY), "message"))

	def test_same_blocker_three_reports_running_is_flagged(self):
		self._past(1, blockers="Scaffolding not available on level 4")
		self._past(2, blockers="Scaffolding still not available level 4")
		_, out = self._submit(blockers="Scaffolding not available on level 4 again")
		self.assertIn("3 reports in a row", self._keys(out)["repeated-blockers"]["detail"])

	def test_explanations_can_be_switched_off(self):
		engine.update_settings({"ask_for_explanations": False})
		for days_ago in (1, 2, 3):
			self._past(days_ago, qty=5)
		report, out = self._submit(materials=[{"item_name": "Glasswool roll", "qty": 20, "uom": "Nos"}])
		self.assertIn("material-spike", self._keys(out))
		self.assertFalse(any(c["question"] for c in out["checks"]))
		report.reload()
		self.assertFalse(report.questions_message)

	def test_answers_from_the_form_are_kept_when_the_report_is_updated(self):
		for days_ago in (1, 2, 3):
			self._past(days_ago, qty=5)
		report, out = self._submit(materials=[{"item_name": "Glasswool roll", "qty": 20, "uom": "Nos"}])
		key = next(c["key"] for c in out["checks"] if c["question"])
		frappe.set_user(self.engineer)
		api.save_site_report(report.name, {"answers": {key: "Double layer needed on chilled water line"}})
		out = api.save_site_report(report.name, {"plan_for_tomorrow": "Level 4"})
		frappe.set_user("Administrator")
		self.assertEqual(next(c["answer"] for c in out["checks"] if c["key"] == key), "Double layer needed on chilled water line")


class TestAIEmployeeQuestions(ReportHelpers, DPRBotTestCase):
	"""Unclear or missing answers: asked again, escalated to the CEO's personal chat, closed."""

	def test_answers_are_judged(self):
		for vague in ("ok", "As per site requirement", "required for work", "will check", "", "Glasswool"):
			self.assertTrue(questions.judge(vague, "Why was more Glasswool used today?"), vague)
		for real in ("Rework on level 3 after the leak test", "Second layer on chilled water pipes, consultant comment"):
			self.assertIsNone(questions.judge(real, "Why was more Glasswool used today?"), real)

	def _spike(self):
		for days_ago in (1, 2, 3):
			self._past(days_ago, qty=5)
		report, _ = self._submit(materials=[{"item_name": "Glasswool roll", "qty": 20, "uom": "Nos"}])
		report.reload()
		question = frappe.get_doc(questions.DOCTYPE, {"reference_name": report.name})
		return report, question

	def _row(self, report):
		report.reload()
		return next(c for c in report.checks if c.question_ref)

	def test_vague_answer_is_asked_again_once(self):
		report, question = self._spike()
		self._reply(self.engineer, report.questions_message, "as per site requirement")
		question.reload()
		self.assertEqual(question.status, "Not Clear")
		self.assertEqual(question.pushbacks, 1)
		self.assertEqual(self._row(report).answer_status, "Not Clear")
		messages = self._bot_messages(report.channel_id)
		self.assertIn("does not explain it yet", messages[-1].text)
		# Still vague: no second push-back, just noted as open
		self._reply(self.engineer, messages[-1].name, "needed for work")
		question.reload()
		self.assertEqual(question.status, "Not Clear")
		self.assertEqual(question.pushbacks, 1)
		# A real reason closes it
		self._reply(self.engineer, report.questions_message, "Rework on level 3 after the leak test failed")
		question.reload()
		self.assertEqual(question.status, "Answered")
		self.assertEqual(self._row(report).answer_status, "Answered")

	def test_not_explained_goes_to_ceo_personal_chat_and_late_answer_follows(self):
		report, question = self._spike()
		self._reply(self.engineer, report.questions_message, "ok")
		self._tick("21:05")
		dms = self._ceo_messages()
		self.assertEqual(len(dms), 2)  # the daily summary, then what was not explained
		self.assertIn("1 point(s) not explained", dms[0])
		self.assertIn("Not explained", dms[1])
		self.assertIn("Glasswool", dms[1])
		self.assertIn("“ok”", dms[1])
		self.assertIn("/raven/", dms[1])
		question.reload()
		self.assertEqual(question.status, "Escalated")
		self.assertIn(self.ceo, question.escalated_to)
		self.assertTrue(question.escalation_message)
		self.assertEqual(self._row(report).answer_status, "Escalated")
		self.assertIn("passed it to management", self._bot_messages(report.channel_id)[-1].text)
		# Not escalated twice
		self._tick("21:10")
		self.assertEqual(len(self._ceo_messages()), 2)
		# The engineer explains late: the CEO is told
		self._reply(self.engineer, report.questions_message, "Rework on level 3 after the leak test failed")
		question.reload()
		self.assertEqual(question.status, "Answered")
		self.assertIn("Now explained", self._ceo_messages()[-1])
		actions = frappe.get_all("AI Employee Activity", filters={"project": self.project}, pluck="action")
		actions += frappe.get_all("AI Employee Activity", filters={"reference_name": str(DAY)}, pluck="action")
		for action in ("Asked for site report", "Site report received", "Asked", "Answer not clear",
					   "Escalated to CEO", "CEO report sent", "Answered"):
			self.assertIn(action, actions)

	def test_question_asked_just_before_the_report_waits_for_the_next_day(self):
		for days_ago in (1, 2, 3):
			self._past(days_ago, qty=5)
		report = self._ask()
		frappe.set_user(self.engineer)
		with patch.object(api, "now_datetime", return_value=at("20:45")):
			api.submit_site_report(report.name, {
				"labour_worked": self.roster_workers, "work_done": "Ducting insulation level 3, 120 m2 completed",
				"materials": [{"item_name": "Glasswool roll", "qty": 20, "uom": "Nos"}],
			})
		frappe.set_user("Administrator")
		self._tick("21:05")
		self.assertEqual(len(self._ceo_messages()), 1)
		self.assertEqual(frappe.db.get_value(questions.DOCTYPE, {"reference_name": report.name}, "status"), "Open")

	def test_ceo_closes_a_question(self):
		report, question = self._spike()
		self._tick("21:05")
		result = questions.resolve(question.name, "Spoke to the engineer, double layer approved", self.ceo)
		self.assertEqual(result["status"], "Resolved")
		self.assertEqual(self._row(report).answer_status, "Resolved")
		self.assertIn("closed by", self._bot_messages(report.channel_id)[-1].text)

	def test_form_answer_to_an_asked_question_is_judged(self):
		report, question = self._spike()
		frappe.set_user(self.engineer)
		out = api.save_site_report(report.name, {"answers": {question.key: "same"}})
		frappe.set_user("Administrator")
		question.reload()
		self.assertEqual(question.status, "Not Clear")
		self.assertEqual(next(c for c in out["checks"] if c["key"] == question.key)["answer_status"], "Not Clear")
		self.assertIn("does not explain it yet", self._bot_messages(report.channel_id)[-1].text)

	def test_registry_and_describe(self):
		employee = registry.get_employee("DPR Assistant")
		self.assertEqual(employee.key, "dpr_assistant")
		self.assertIn(self.ceo, employee.escalation_recipients())
		info = employee.describe()
		self.assertIs(info["installed"], True)
		self.assertTrue(info["enabled"])
		self.assertIn("17:00", info["schedule"])
		with patch.object(registry, "now_datetime", return_value=at("17:05")):
			registry.tick_all()
		self.assertIsNotNone(self._report())
