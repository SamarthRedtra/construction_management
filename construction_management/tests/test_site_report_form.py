# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.dpr_bot import api, checkins, checks, form_data


def _report(**values):
	report = frappe._dict({"project": "1001", "report_date": "2026-12-28", "status": "Pending", "company": "SKADA", **values})
	report.set = lambda field, rows: report.update({field: [frappe._dict(r) for r in rows]})
	return report


def _roster(*employees, external=0):
	return frappe._dict(found=True, employees=list(employees), external=external, external_names="", engineer="", foreman="")


def _details(*employees, company="SKADA"):
	return {e: frappe._dict(name=e, employee_name=e, designation="Mason", company=company) for e in employees}


def _worker(employee, status="Present", **values):
	return frappe._dict({"employee": employee, "employee_name": employee, "status": status, "on_roster": 1, **values})


class TestSiteReportForm(UnitTestCase):
	def _workers(self, report, roster, arrivals=None):
		with (
			patch.object(form_data, "employee_details", return_value=_details("E1", "E2", "E9")),
			patch.object(form_data, "moved_here", return_value=arrivals or {}),
		):
			return form_data.workers(report, roster)

	def test_everyone_on_the_roster_is_present_until_marked_absent(self):
		rows = self._workers(_report(workers=[_worker("E2", "Absent")]), _roster("E1", "E2"))
		self.assertEqual([(r["employee"], r["shift"], r["status"]) for r in rows], [("E1", "Day", "Present"), ("E2", "Day", "Absent")])

	def test_worker_taken_off_the_roster_leaves_a_pending_report_only(self):
		saved = [_worker("E3")]
		self.assertEqual(self._workers(_report(workers=saved), _roster()), [])
		self.assertEqual(len(self._workers(_report(workers=saved, status="Submitted"), _roster())), 1)

	def test_people_moved_here_are_listed_while_the_move_stands(self):
		row = self._workers(_report(), _roster(), {("E9", "Night"): "1200"})[0]
		self.assertEqual((row["employee"], row["shift"], row["moved_from"]), ("E9", "Night", "1200"))
		saved = [_worker("E9", on_roster=0, shift="Night", moved_from="1200")]
		self.assertEqual(self._workers(_report(workers=saved), _roster()), [])

	def _apply(self, report, rows, roster, details):
		with (
			patch.object(form_data, "roster_people", return_value=roster),
			patch.object(form_data, "employee_details", return_value=details),
			patch.object(form_data, "moved_here", return_value={}),
		):
			form_data.apply_workers(report, rows)

	def test_labour_count_follows_the_present_people(self):
		report = _report(labour_worked=99)
		self._apply(
			report,
			[{"employee": "E1"}, {"employee": "E1", "shift": "Night"}, {"employee": "E2", "status": "Absent"}, {"employee": "X"}],
			_roster("E1", "E2", external=3),
			_details("E1", "E2"),
		)
		self.assertEqual([(w.employee, w.shift) for w in report.workers], [("E1", "Day"), ("E1", "Night"), ("E2", "Day")])
		self.assertEqual((report.labour_worked, report.roster_workers), (1, 5))

	def _roster_with_staff(self):
		return frappe._dict({**_roster("E1"), "staff": {"E9": "Engineer"}, "staff_not_found": []})

	def test_the_engineer_is_listed_but_is_not_labour(self):
		roster = self._roster_with_staff()
		rows = self._workers(_report(), roster)
		self.assertEqual([(r["employee"], r["staff_role"]) for r in rows], [("E1", ""), ("E9", "Engineer")])
		report = _report(day_in="07:00:00")
		self._apply(report, [{"employee": "E1"}, {"employee": "E9", "staff_role": ""}], roster, _details("E1", "E9"))
		self.assertEqual((len(report.workers), report.labour_worked, form_data.counts(report)["Present"]), (2, 1, 1))
		self.assertEqual(len(form_data.missing_times(report)), 1)

	def test_only_hr_and_project_managers_add_people(self):
		add = lambda: self._apply(_report(), [{"employee": "E1"}, {"employee": "X"}], _roster("E1"), _details("E1", "X", company="OTHER"))  # noqa: E731
		with patch.object(form_data, "can_add_people", return_value=False), self.assertRaises(frappe.PermissionError):
			add()
		report = _report()
		self._apply(report, [{"employee": "E1"}, {"employee": "X"}], _roster("E1"), _details("E1", "X", company="OTHER"))
		self.assertEqual([(w.employee, w.on_roster) for w in report.workers], [("E1", 1), ("X", 0)])

	def test_extra_hours_are_for_the_labour_shift(self):
		rows = [{"employee": "E1", "extra_hours": 2.5}, {"employee": "E2", "status": "Absent", "extra_hours": 3}]
		report = _report(day_in="06:00:00", day_out="17:00:00")
		with patch.object(form_data, "labour_shift", return_value={"E1", "E2"}):
			self._apply(report, rows, _roster("E1", "E2"), _details("E1", "E2"))
			with self.assertRaises(frappe.ValidationError):
				self._apply(report, [{"employee": "E1", "extra_hours": 13}], _roster("E1"), _details("E1"))
		self.assertEqual([w.extra_hours for w in report.workers], [2.5, 0])
		self.assertEqual(str(checkins.shift_times(report, report.workers[0])[1]), "2026-12-28 19:30:00")
		with patch.object(form_data, "labour_shift", return_value=set()), self.assertRaises(frappe.ValidationError):
			self._apply(report, rows, _roster("E1", "E2"), _details("E1", "E2"))

	def test_subcontractor_workers_of_a_line(self):
		report = _report(subcontractor_workers=4)
		line = {"boq_item": "B1", "qty": 5, "project_site": "S1"}
		self._apply_lines(report, [line, {**line, "activity": 2, "subcontractors": 1}, {**line, "activity": 3, "subcontractors": 9}])
		self.assertEqual([w.subcontractors for w in report.work_items], [4, 1, 4])

	def test_moved_needs_another_site(self):
		for moved_to in (None, "1001"):
			with self.assertRaises(frappe.ValidationError):
				self._apply(_report(), [{"employee": "E1", "status": "Moved", "moved_to": moved_to}], _roster("E1"), _details("E1"))

	def test_site_times_are_needed_for_shifts_somebody_worked(self):
		report = _report(workers=[_worker("E1", shift="Day"), _worker("E2", "Absent", shift="Night")], day_in="07:00:00")
		self.assertEqual(len(form_data.missing_times(report)), 1)
		report.workers[0].time_out = "17:00:00"
		self.assertEqual(form_data.missing_times(report), [])

	def _apply_lines(self, report, lines, draft=False):
		with (
			patch.object(api.frappe, "get_all", return_value=[frappe._dict(name="B1", label="Roof", unit="M2")]),
			patch.object(form_data, "site_names", return_value={"S1": "Block A", "S2": "Block B"}),
		):
			api._apply_work_items(report, lines, draft)

	def test_line_keeps_site_and_only_present_workers(self):
		report = _report(workers=[frappe._dict(employee="E1", status="Present"), frappe._dict(employee="E2", status="Absent")])
		self._apply_lines(report, [{"boq_item": "B1", "qty": 5, "project_site": "S1", "workers": ["E1", "E2"]}])
		self.assertEqual((report.work_items[0].workers, report.work_items[0].worker_count), ("E1", 1))
		self.assertEqual(report.work_done, "Roof: 5.0 M2 (Block A)")

	def test_site_of_another_project_is_not_kept(self):
		report = _report()
		self._apply_lines(report, [{"boq_item": "B1", "qty": 5, "project_site": "ELSEWHERE"}])
		self.assertIsNone(report.work_items[0].project_site)

	def test_same_service_on_two_sites_but_not_twice_on_one(self):
		report = _report()
		line = {"boq_item": "B1", "qty": 5, "project_site": "S1"}
		self._apply_lines(report, [line, {**line, "project_site": "S2"}])
		self.assertEqual(len(report.work_items), 2)
		with self.assertRaises(frappe.ValidationError):
			self._apply_lines(report, [line, line])

	def test_line_without_quantity_stays_in_a_draft_and_blocks_submit(self):
		report = _report()
		self._apply_lines(report, [{"boq_item": "B1", "qty": ""}], draft=True)
		self.assertEqual(len(report.work_items), 1)
		with patch.object(form_data.frappe.db, "exists", return_value="S1"):
			self.assertEqual(len(form_data.incomplete_lines(report)), 2)

	def test_absent_workers_explain_the_roster_difference(self):
		def keys(absent, present):
			workers = [frappe._dict(employee=f"A{i}", status="Absent") for i in range(absent)]
			report = _report(roster_workers=10, labour_worked=present, workers=workers, work_done="x" * 30, photos=[1])
			with (
				patch.object(checks, "previous_reports", return_value=[]),
				patch.object(checks, "material_history", return_value=({}, set())),
				patch.object(checks, "overhead_history", return_value=[]),
			):
				return {c["key"]: c["severity"] for c in checks.run_checks(report, frappe._dict())}

		self.assertNotIn("labour-roster", keys(absent=5, present=5))
		self.assertEqual(keys(absent=5, present=5)["absent"], "Warning")
		self.assertEqual(keys(absent=1, present=9)["absent"], "Info")
		self.assertIn("labour-roster", keys(absent=0, present=5))
