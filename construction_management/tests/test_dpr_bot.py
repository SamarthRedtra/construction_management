# Copyright (c) 2026, Construction Management
# License: MIT

"""DPR Assistant: ask, follow up, submit, CEO report, all on a patched clock."""

import time
import unittest
from datetime import datetime
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, today

from construction_management.ai_employees import questions, registry
from construction_management.ai_employees.raven import as_bot_runner
from construction_management.dpr_bot import api, approvals, chat, chat_status, checkins, engine

MRG = "M R G INSULATION WORKS L.L.C"
DAY = getdate(today())  # the edit window and "late" are measured from the real date


def at(hhmm: str, day=DAY) -> datetime:
	return datetime.combine(getdate(day), datetime.strptime(hhmm, "%H:%M").time())


def _remove_threads(report: str) -> None:
	for thread in frappe.get_all("Raven Channel", {"linked_doctype": engine.REPORT, "linked_document": report}, pluck="name"):
		frappe.delete_doc("Raven Channel", thread, force=True, ignore_permissions=True)
		frappe.db.delete("Raven Message", {"name": thread})


def _user(email: str, first_name: str) -> str:
	if not frappe.db.exists("User", email):
		# Frappe stops at 60 new users an hour, which a few test runs in a row reach.
		with patch.dict(frappe.local.conf, {"throttle_user_limit": 1000}):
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
		suffix = cls.suffix = frappe.generate_hash(length=6)
		# Jobs would go to the site's real worker, which then works on the same records as the tests
		cls.enterClassContext(patch("frappe.enqueue"))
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
		frappe.set_user("Administrator")
		frappe.db.commit()
		for attempt in range(5):  # the real worker may still be answering a test chat
			try:
				cls._clean_up()
				frappe.db.commit()
				break
			except frappe.QueryDeadlockError:
				frappe.db.rollback()
				if attempt == 4:
					raise
				time.sleep(1)
		super().tearDownClass()

	@classmethod
	def _clean_up(cls):
		# The site's own settings first, whatever happens to the rest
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
		for name in frappe.get_all(engine.REPORT, filters={"project": ["in", [cls.project, cls.idle_project]]}, pluck="name"):
			_remove_threads(name)
			frappe.delete_doc(engine.REPORT, name, force=True, ignore_permissions=True)
		for project in (cls.project, cls.idle_project):
			frappe.db.delete(questions.DOCTYPE, {"project": project})
			frappe.db.delete("AI Employee Activity", {"project": project})
		frappe.db.delete("AI Employee Activity", {"reference_doctype": engine.SUMMARY, "project": ["is", "not set"]})
		for day in (DAY, add_days(DAY, 1)):
			if frappe.db.exists(engine.SUMMARY, str(day)):
				frappe.delete_doc(engine.SUMMARY, str(day), force=True, ignore_permissions=True)
		cls._remove_records()

	@classmethod
	def _remove_records(cls):
		"""Everything setUpClass made, and what the bot wrote about it (real approvers get those messages too)."""
		projects = [cls.project, cls.idle_project]
		users = [cls.engineer, cls.coordinator, cls.ceo, cls.outsider]
		channels = frappe.get_all("Raven Channel", {"linked_doctype": "Project", "linked_document": ["in", projects]}, pluck="name")
		channels += frappe.get_all(
			"Raven Channel", {"is_direct_message": 1}, or_filters={"dm_user_1": ["in", users], "dm_user_2": ["in", users]}, pluck="name"
		)
		frappe.db.delete("Raven Message", {"is_bot_message": 1, "text": ["like", f"%TEST-DPR-%-{cls.suffix}%"]})
		frappe.db.delete("Raven Message", {"channel_id": ["in", channels]})
		employees = [cls.engineer_employee, cls.coordinator_employee, cls.worker]
		for doctype, names in (
			("Raven Channel", channels),
			("Daily Roster", frappe.get_all("Daily Roster", {"project": ["in", projects]}, pluck="name")),
			("Project", projects),
			("Employee", employees),
			("Raven User", frappe.get_all("Raven User", {"user": ["in", users]}, pluck="name")),
			("User", users),
		):
			for name in names:
				frappe.delete_doc(doctype, name, force=True, ignore_permissions=True, ignore_missing=True)

	def setUp(self):
		frappe.set_user("Administrator")
		# The form with links is tested here, whatever is switched on at this site; test_dpr_conversation tests the chat
		self.addCleanup(frappe.db.commit)
		self.addCleanup(
			frappe.db.set_single_value, engine.SETTINGS, "chat_report", frappe.db.get_single_value(engine.SETTINGS, "chat_report") or 0
		)
		frappe.db.set_single_value(engine.SETTINGS, "chat_report", 0)
		for name in frappe.get_all(engine.REPORT, filters={"project": ["in", [self.project, self.idle_project]]}, pluck="name"):
			_remove_threads(name)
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
		self.assertEqual(summary.missing, frappe.db.count(engine.REPORT, {"report_date": DAY, "status": ["!=", "Submitted"], "project": ["in", [self.project, self.idle_project]]}))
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
		# The real reports of the site are not part of the test
		others = frappe.get_all(engine.REPORT, filters={"status": "Pending", "name": ["!=", report.name]}, pluck="name")
		try:
			self._tick("00:05", add_days(DAY, 1))
		finally:
			for name in others:
				frappe.db.set_value(engine.REPORT, name, "status", "Pending", update_modified=False)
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
		with self.assertRaises(frappe.PermissionError):  # sent: answers only
			api.save_site_report(report.name, {"plan_for_tomorrow": "Level 4"})
		frappe.set_user("Administrator")
		out = api.save_site_report(report.name, {"plan_for_tomorrow": "Level 4"})
		self.assertEqual(next(c["answer"] for c in out["checks"] if c["key"] == key), "Double layer needed on chilled water line")


class TestApprovals(ReportHelpers, DPRBotTestCase):
	"""After sending: locked for the engineer, attendance and DPR approved by different people."""

	def setUp(self):
		super().setUp()
		settings = frappe.get_single(engine.SETTINGS)
		self.kept = {f: [{"user": r.user} for r in settings.get(f)] for f in ("attendance_approvers", "dpr_approvers")}
		settings.set("attendance_approvers", [{"user": self.coordinator}])
		settings.set("dpr_approvers", [{"user": self.outsider}])
		settings.save(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.delete("Employee Checkin", {"employee": self.worker})
		frappe.db.delete("Attendance", {"employee": self.worker})
		settings = frappe.get_single(engine.SETTINGS)
		for field, rows in self.kept.items():
			settings.set(field, rows)
		settings.save(ignore_permissions=True)
		super().tearDown()

	def _sent(self, **data):
		return self._submit(workers=[{"employee": self.worker, **data}], day_in="07:00", day_out="17:00")

	def _as(self, user, fn, *args):
		frappe.set_user(user)
		try:
			return fn(*args)
		finally:
			frappe.set_user("Administrator")

	def test_site_times_are_needed_to_send(self):
		with self.assertRaises(frappe.ValidationError):
			self._submit(workers=[{"employee": self.worker}])

	def test_engineer_cannot_change_or_approve_after_sending(self):
		report, out = self._sent()
		self.assertFalse(out["can_edit"] or out["approve_attendance"] or out["approve_dpr"])
		self.assertEqual((out["attendance_status"], out["dpr_status"]), ("Waiting", "Waiting"))
		for call in (
			lambda: api.save_site_report(report.name, {"workers": []}),
			lambda: api.submit_site_report(report.name, {"work_done": "Something else entirely"}),
			lambda: api.approve_attendance(report.name),
			lambda: api.approve_dpr(report.name),
		):
			with self.assertRaises(frappe.PermissionError):
				self._as(self.engineer, call)

	def test_each_approver_has_only_their_part(self):
		report, _out = self._sent()
		with self.assertRaises(frappe.PermissionError):
			self._as(self.coordinator, api.approve_dpr, report.name)
		with self.assertRaises(frappe.PermissionError):
			self._as(self.outsider, api.save_site_report, report.name, {"day_in": "08:00"})
		out = self._as(self.coordinator, api.approve_attendance, report.name)
		self.assertEqual((out["attendance_status"], out["dpr_status"]), ("Approved", "Waiting"))
		out = self._as(self.outsider, api.approve_dpr, report.name)
		self.assertEqual(out["dpr_status"], "Approved")
		self.assertFalse(frappe.db.exists("Attendance", {"employee": self.worker, "attendance_date": DAY}))

	def test_approver_edits_are_recorded(self):
		report, _out = self._sent()
		out = self._as(
			self.coordinator, api.approve_attendance, report.name,
			{"workers": [{"employee": self.worker, "status": "Absent"}]},
		)
		self.assertEqual(out["labour_worked"], 0)
		self.assertIn("Absent", out["history"][0]["text"])

	# -------------------------------------------------------------- employee check-ins

	def _checkins(self, **filters):
		frappe.clear_messages()
		rows = frappe.get_all(
			"Employee Checkin", filters={"employee": self.worker, **filters}, fields=["log_type", "time", "project"], order_by="time asc"
		)
		return [(r.log_type, f"{r.time:%H:%M}", (r.time.date() - DAY).days, r.project) for r in rows]

	def _hr_checkin(self, log_type, hhmm, day=DAY):
		return frappe.get_doc(
			{"doctype": "Employee Checkin", "employee": self.worker, "log_type": log_type, "time": at(hhmm, day), "project": self.idle_project}
		).insert(ignore_permissions=True)

	def _approve(self, report, create=1, data=None):
		return self._as(self.coordinator, api.approve_attendance, report.name, data, create)

	def test_check_ins_only_when_asked_and_only_once(self):
		report, _out = self._sent()
		self._approve(report, create=0)
		self.assertEqual(self._checkins(), [])
		expected = [("IN", "07:00", 0, self.project), ("OUT", "17:00", 0, self.project)]
		self.assertEqual(self._approve(report)["checkin_result"]["created"], 1)
		self.assertEqual(self._checkins(device_id=report.name), expected)
		self.assertEqual(self._approve(report)["checkin_result"], {"created": 0, "removed": 0, "kept": 1, "skipped": []})
		self.assertEqual(self._checkins(), expected)

	def test_night_shift_ends_the_next_day(self):
		report, _out = self._submit(workers=[{"employee": self.worker, "shift": "Night"}, {"employee": self.worker, "status": "Absent"}], night_in="19:00", night_out="05:00")
		self._approve(report)
		self.assertEqual([c[:3] for c in self._checkins()], [("IN", "19:00", 0), ("OUT", "05:00", 1)])

	def test_a_correction_replaces_the_reports_own_check_ins(self):
		report, _out = self._sent()
		self._approve(report)
		self._approve(report, 0, {"workers": [{"employee": self.worker, "time_out": "19:00"}]})
		self.assertEqual([c[1] for c in self._checkins()], ["07:00", "19:00"])
		out = self._approve(report, 0, {"workers": [{"employee": self.worker, "status": "Absent"}]})
		self.assertEqual((out["checkin_result"]["removed"], self._checkins()), (1, []))

	def test_check_ins_used_in_attendance_stay(self):
		report, _out = self._sent()
		self._approve(report)
		frappe.db.set_value("Employee Checkin", {"device_id": report.name}, "attendance", "HR-ATT-X")
		out = self._approve(report, 0, {"workers": [{"employee": self.worker, "status": "Absent"}]})
		self.assertEqual(len(out["checkin_result"]["skipped"]), 1)
		self.assertEqual(len(self._checkins()), 2)

	def test_check_ins_entered_by_hr_are_never_doubled(self):
		self._hr_checkin("IN", "06:00")
		self._hr_checkin("OUT", "17:00")
		report, _out = self._sent()
		result = self._approve(report)["checkin_result"]
		self.assertEqual(result["created"], 0)
		self.assertIn("06:00–17:00", result["skipped"][0]["reason"])
		self.assertEqual(len(self._checkins()), 2)

	def test_last_nights_out_does_not_stop_todays_check_in(self):
		self._hr_checkin("IN", "19:00", add_days(DAY, -1))
		self._hr_checkin("OUT", "05:00")
		report, _out = self._sent()
		self.assertEqual(self._approve(report)["checkin_result"]["created"], 1)

	def test_leave_stops_a_check_in_but_plain_present_does_not(self):
		report, _out = self._sent()
		attendance = frappe.get_doc(
			{"doctype": "Attendance", "employee": self.worker, "attendance_date": DAY, "status": "Present", "company": MRG}
		).insert(ignore_permissions=True)
		attendance.db_set({"docstatus": 1, "status": "On Leave"})
		self.assertEqual(len(self._approve(report)["checkin_result"]["skipped"]), 1)
		attendance.db_set("status", "Present")
		self.assertEqual(self._approve(report)["checkin_result"]["created"], 1)

	def test_all_sites_page_lists_people_by_project_and_approves(self):
		report, _out = self._sent()
		for user in (self.engineer, self.outsider):
			with self.assertRaises(frappe.PermissionError):
				self._as(user, api.attendance_overview, str(DAY))
			with self.assertRaises(frappe.PermissionError):
				self._as(user, api.approve_site_attendance, report.name, 1)

		def mine():
			sites = self._as(self.coordinator, api.attendance_overview, str(DAY))["sites"]
			return next(s for s in sites if s["project"] == self.project)

		site = mine()
		self.assertEqual((site["approved"], site["present"], site["to_create"]), (False, 1, 1))
		self.assertEqual((site["workers"][0]["employee"], site["workers"][0]["time"]), (self.worker, "07:00–17:00"))
		out = self._as(self.coordinator, api.approve_site_attendance, report.name, 1)
		self.assertEqual((out["site"]["approved"], out["site"]["created"], out["checkin_result"]["created"]), (True, 1, 1))
		self.assertEqual(mine()["workers"][0]["checkin"], checkins.DONE)

	def test_a_site_that_sent_nothing_is_listed(self):
		self._ask()
		sites = self._as(self.coordinator, api.attendance_overview, str(DAY))["sites"]
		site = next(s for s in sites if s["project"] == self.project)
		self.assertEqual((site["sent"], site["on_roster"]), (False, self.roster_workers))

	def test_nothing_to_approve_before_it_is_sent(self):
		report = self._ask()
		with self.assertRaises(frappe.ValidationError):
			self._as(self.coordinator, api.approve_attendance, report.name)

	def test_move_corrects_both_sites(self):
		report, _out = self._sent(status="Absent")
		other = frappe.get_doc(
			{"doctype": engine.REPORT, "project": self.idle_project, "report_date": DAY, "status": "Submitted", "attendance_status": "Approved"}
		).insert(ignore_permissions=True)
		move = {"workers": [{"employee": self.worker, "status": "Moved", "moved_to": self.idle_project}]}
		self._as(self.coordinator, api.save_site_report, report.name, move)
		other.reload()
		self.assertEqual([(w.employee, w.status, w.moved_from) for w in other.workers], [(self.worker, "Present", self.project)])
		self.assertEqual((other.labour_worked, other.attendance_status), (1, "Waiting"))
		# Taken back
		self._as(self.coordinator, api.save_site_report, report.name, {"workers": [{"employee": self.worker}]})
		other.reload()
		self.assertEqual(other.workers, [])

	def test_a_site_not_sent_yet_shows_the_people_moved_to_it(self):
		self._sent(status="Moved", moved_to=self.idle_project)
		other = frappe.get_doc(
			{"doctype": engine.REPORT, "project": self.idle_project, "report_date": DAY, "status": "Pending"}
		).insert(ignore_permissions=True)
		people = api.get_site_report(other.name)["workers"]
		self.assertEqual([(w["employee"], w["moved_from"]) for w in people], [(self.worker, self.project)])


	# -------------------------------------------------------------- old chat messages

	def _message(self, user, starts):
		"""The bot's latest personal message to somebody about this test's report, with that start."""
		channel = engine.get_bot(engine.get_settings()).create_direct_message_channel(user)
		rows = frappe.get_all("Raven Message", {"channel_id": channel, "is_bot_message": 1}, ["name", "text", "content", "is_edited"], order_by="creation desc")
		return next((m for m in rows if m.content.startswith(starts)), None)

	def test_old_chat_messages_follow_the_approvals(self):
		report, _out = self._sent()
		self.assertIn("Open and approve", self._message(self.outsider, "DPR to approve").text)
		self._as(self.coordinator, api.approve_attendance, report.name)
		with patch.object(chat_status.frappe, "publish_realtime") as live:
			chat_status.refresh(report.name)
		# An open chat redraws a message only when "modified" is new
		edits = [c.args[1]["message_details"] for c in live.call_args_list if c.args[0] == "message_edited"]
		self.assertTrue(edits and all(e.get("modified") for e in edits))
		self.assertIn("All sites of the day", self._message(self.coordinator, "✅ Attendance approved by Asha").text)
		self.assertTrue(self._message(self.outsider, "DPR to approve"))  # the other part still waits
		self._as(self.outsider, api.approve_dpr, report.name)
		chat_status.refresh(report.name)
		message = self._message(self.outsider, "✅ DPR approved by Omar")
		self.assertNotIn("Open and approve", message.text)
		self.assertFalse(message.is_edited)
		self.assertEqual(chat_status.refresh(report.name), 0)  # nothing more to change
		# Approval undone: it asks again
		report.reload()
		approvals.set_approved(report, approvals.WORK, False)
		chat_status.refresh(report.name)
		self.assertIn("Open and approve", self._message(self.outsider, "DPR to approve").text)

	def test_old_fill_message_says_the_dpr_was_sent(self):
		html = self._as(self.engineer, chat.open_dpr, self.project, DAY)
		bot = engine.get_bot(engine.get_settings())
		message = engine.post(bot, bot.create_direct_message_channel(self.engineer), html)
		self._ask()  # the question in the project's group
		asked = self._report().ask_message
		chat_status.refresh(self._report().name)
		self.assertIn("Fill the DPR", frappe.db.get_value("Raven Message", message, "text"))
		report, _out = self._sent()
		chat_status.refresh(report.name)
		for name, gone in ((message, "Fill the DPR"), (asked, "Open today's site report")):
			text = frappe.db.get_value("Raven Message", name, "text")
			self.assertNotIn(gone, text)
			self.assertEqual(text.count("already sent"), 1)
			self.assertIn("waiting for Omar", text)
		self._as(self.outsider, api.approve_dpr, report.name)
		chat_status.refresh(report.name)
		for name in (message, asked):
			text = frappe.db.get_value("Raven Message", name, "text")
			self.assertIn("DPR: approved ✅", text)
			self.assertEqual(text.count("already sent"), 1)

	def test_old_lists_and_deleted_reports(self):
		report, _out = self._sent()
		channel = engine.get_bot(engine.get_settings()).create_direct_message_channel(self.outsider)
		names = []
		for text in ("What waits for my approval", "My DPR status"):
			html = self._as(self.outsider if "waits" in text else self.engineer, chat.respond, text)
			names.append(engine.post(engine.get_bot(engine.get_settings()), channel, html))
		self._as(self.outsider, api.approve_dpr, report.name)
		chat_status.refresh(report.name)
		waiting, status = (frappe.db.get_value("Raven Message", n, "text") for n in names)
		row = next(r for r in waiting.split("<tr>") if report.name in r)
		self.assertIn("approved ✅", row)
		self.assertIn("sent; attendance waiting, DPR approved", status)
		frappe.delete_doc(engine.REPORT, report.name, force=True, ignore_permissions=True)
		chat_status.refresh(report.name)
		self.assertIn("(report deleted)", frappe.db.get_value("Raven Message", names[1], "text"))

	def test_every_change_of_a_sent_report_updates_the_chat(self):
		with patch.object(chat_status, "_enqueue") as queued:
			report = self._ask()
			queued.assert_not_called()
			report, _out = self._sent()
			for change in (
				lambda: self._as(self.coordinator, api.approve_attendance, report.name),
				lambda: self._as(self.outsider, api.approve_dpr, report.name),
				lambda: frappe.delete_doc(engine.REPORT, report.name, force=True, ignore_permissions=True),
			):
				queued.reset_mock()
				change()
				queued.assert_called()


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


class TestChat(ReportHelpers, DPRBotTestCase):
	"""Personal chat with the DPR Assistant."""

	def setUp(self):
		super().setUp()
		for user in (self.engineer, self.outsider, self.ceo):
			frappe.set_user(user)
			chat._remember({})
		frappe.set_user("Administrator")

	def _say(self, text, user=None):
		frappe.set_user(user or self.engineer)
		return chat.respond(text)

	def _offered(self, user=None):
		frappe.set_user("Administrator")
		channel = engine.get_bot(engine.get_settings()).create_direct_message_channel(user or self.engineer)
		frappe.set_user(user or self.engineer)
		return [q["text"] for q in chat.chat_questions(channel)]

	def test_every_offered_question_is_understood(self):
		for topic, text, _who in chat.QUESTIONS:
			request = chat.read(text)
			self.assertEqual((request.topic, request.left, request.project), (topic, "", None), text)

	def test_words_people_type(self):
		for text, topic, left in (
			("hi", "help", ""),
			("why so much cement", "explain", "cement"),
			("material used yesterday", "material", ""),
			("who is absent?", "people", ""),
			("AI DPR", "fill", ""),
			("DPR status", "mine", ""),
			("balance work", "work", ""),
		):
			request = chat.read(text)
			self.assertEqual((request.topic, request.left), (topic, left), text)
		self.assertEqual(chat.read(f"fill {self.project} yesterday").project, self.project)
		self.assertEqual(chat.read("fill dpr yesterday").day, add_days(DAY, -1))

	def test_fill_opens_the_report_then_says_who_sent_it(self):
		html = self._say("Fill today's DPR")  # one project: no need to ask which
		report = self._report()
		self.assertIn(f"/site-report/{report.name}", html)
		self.assertEqual((report.status, report.engineer_users), ("Pending", self.engineer))
		self._say("Fill today's DPR")
		self.assertEqual(frappe.db.count(engine.REPORT, {"project": self.project}), 1)
		self._submit()
		html = self._say("Fill today's DPR")
		self.assertIn("already sent", html)
		self.assertIn("Attendance", html)

	def test_not_for_other_sites_or_the_future(self):
		with self.assertRaises(frappe.PermissionError):
			self._say(f"fill {self.project}", self.outsider)
		with self.assertRaises(frappe.PermissionError):
			self._say(f"material {self.project}", self.outsider)
		self.assertIsNone(self._report())
		with self.assertRaises(frappe.ValidationError):
			self._say(f"fill {add_days(DAY, 2)}")
		with self.assertRaises(frappe.ValidationError):
			self._say(f"fill {add_days(DAY, -10)}")
		self.assertNotIn(self.project, self._say("who has not sent the DPR", self.outsider))

	def test_bot_still_asks_when_the_site_opened_the_report_itself(self):
		self._say("Fill today's DPR")
		frappe.set_user("Administrator")
		self.assertEqual(engine.status_data(DAY, [self.project])["projects"], [])  # nobody missed it yet
		name = self._report().name
		report = self._ask()
		self.assertEqual(report.name, name)
		self.assertTrue(report.ask_message)
		self.assertEqual(len(engine.status_data(DAY, [self.project])["projects"]), 1)

	def test_asks_which_project_when_there_are_several(self):
		frappe.set_user("Administrator")
		with patch.object(chat, "my_projects", return_value=[self.idle_project, self.project]):
			self.assertIn("Which project", self._say("Fill today's DPR"))
			offered = self._offered()
			self.assertTrue(any(text.startswith(self.project) for text in offered))
			self.assertIn("Cancel", offered)
			html = self._say(next(text for text in offered if text.startswith(self.project)))
		self.assertIn(f"/site-report/{self._report().name}", html)
		# The project is remembered for the next question
		self.assertIn(frappe.utils.escape_html(engine._project_label(self.project)), self._say("Who was present and absent"))

	def test_material_is_compared_with_the_usual_and_the_reason_is_taken(self):
		self._ask()
		for days_ago in (1, 2, 3):
			self._past(days_ago)
		self._submit(materials=[{"item_name": "Glasswool roll", "qty": 20, "uom": "Nos"}])
		html = self._say("Explain the numbers")
		for text in ("Glasswool roll: 20", "4x the usual", "Points to check", "No answer yet"):
			self.assertIn(text, html)
		self.assertIn("20", self._say("why so much glasswool"))

		html = self._say("Answer the open questions")
		self.assertIn("Why was this much Glasswool roll needed today?", html)
		self.assertEqual(self._offered(), ["Skip", "Stop"])
		self.assertIn("Please say which work", self._say("site requirement"))
		# Has the word "material", but it is the answer
		self._say("extra material for the lobby walls on second floor, area doubled")
		frappe.set_user("Administrator")
		row = next(c for c in self._report().checks if c.key.startswith("material-spike"))
		self.assertEqual((row.answer_status, row.answered_by), ("Answered", self.engineer))
		self.assertIn("lobby walls", self._say("Explain the numbers"))
		self.assertIn("Fill today's DPR", self._offered())

	def test_a_question_instead_of_an_answer_is_not_saved(self):
		self._ask()
		for days_ago in (1, 2, 3):
			self._past(days_ago)
		self._submit(materials=[{"item_name": "Glasswool roll", "qty": 20, "uom": "Nos"}])
		self._say("Answer the open questions")
		self.assertIn("Glasswool", self._say("Material used and the usual"))
		self._say("Stop")
		self._say("lobby walls on the second floor")
		frappe.set_user("Administrator")
		self.assertFalse([c.answer for c in self._report().checks if c.answer])

	def test_only_the_dpr_chat_is_answered_and_offered_questions(self):
		offered = self._offered()
		self.assertIn("Fill today's DPR", offered)
		self.assertNotIn("What waits for my approval", offered)
		frappe.set_user("Administrator")
		dm = engine.get_bot(engine.get_settings()).create_direct_message_channel(self.engineer)
		frappe.set_user(self.outsider)
		self.assertEqual(chat.chat_questions(dm), [])  # somebody else's chat
		group = self._ask_channel()
		with patch.object(frappe, "enqueue") as enqueue:
			for channel, calls in ((group, 0), (dm, 1)):
				enqueue.reset_mock()
				frappe.set_user(self.engineer)
				chat.on_raven_message(
					frappe._dict(message_type="Text", owner=self.engineer, channel_id=channel, name="x", is_reply=0)
				)
				self.assertEqual(enqueue.call_count, calls)

	def test_answer_is_posted_in_the_chat(self):
		frappe.set_user("Administrator")
		dm = engine.get_bot(engine.get_settings()).create_direct_message_channel(self.engineer)
		frappe.set_user(self.engineer)
		message = frappe.get_doc(
			{"doctype": "Raven Message", "channel_id": dm, "message_type": "Text", "text": "<p>Fill today's DPR</p>"}
		).insert()
		chat.reply(message.name, self.engineer)
		frappe.set_user("Administrator")
		self.assertIn(self._report().name, self._bot_messages(dm)[-1].text)

	def test_posting_as_the_bot_keeps_the_persons_session(self):
		frappe.set_user(self.engineer)
		data = frappe._dict(csrf_token="abc")
		frappe.local.session.sid, frappe.local.session.data = "their-session", data
		with as_bot_runner():
			self.assertEqual(frappe.session.user, "Administrator")
		self.assertEqual((frappe.session.user, frappe.session.sid), (self.engineer, "their-session"))
		self.assertIs(frappe.session.data, data)

	def _ask_channel(self):
		frappe.set_user("Administrator")
		return self._ask().channel_id
