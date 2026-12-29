# Copyright (c) 2026, Construction Management
# License: MIT

"""Several DPRs for the same BOQ item, site and day, entered through Bulk DPR Entry or the site report."""

import unittest
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, today

from construction_management.api.boq_tree import get_item_actual_costs
from construction_management.construction_management.doctype.daily_progress_record.daily_progress_record import (
	MAX_DPRS_PER_DAY,
)
from construction_management.construction_management.page.bulk_dpr_entry.bulk_dpr_entry import (
	cancel_bulk_dpr,
	get_repeat_dprs,
	save_bulk_dpr,
)
from construction_management.dpr_bot import api, approvals, chat, chat_status, engine

COMPANY = "M R G INSULATION WORKS L.L.C"
DPR = "Daily Progress Record"


class TestMultipleDPRsPerDay(IntegrationTestCase):
	"""Nothing is committed: each test is undone at its end."""

	def setUp(self):
		root = frappe.db.get_value("Warehouse", {"company": COMPANY, "is_group": 1, "parent_warehouse": ["is", "not set"]})
		self.item = frappe.db.get_value(
			"Item", {"is_stock_item": 1, "disabled": 0, "is_fixed_asset": 0, "has_batch_no": 0, "has_serial_no": 0, "has_variants": 0}
		)
		if not root or not self.item:
			raise unittest.SkipTest("Needs MRG and a stock item")
		for target in ("frappe.enqueue", "frappe.db.commit"):
			patcher = patch(target)
			patcher.start()
			self.addCleanup(patcher.stop)
		self.addCleanup(frappe.db.rollback)
		key = frappe.generate_hash(length=6)
		self.warehouse = self._new("Warehouse", warehouse_name=f"TEST-MULTI-{key}", company=COMPANY, parent_warehouse=root)
		self.project = self._new("Project", project_name=f"TEST-MULTI-{key}", company=COMPANY, site_location=self.warehouse)
		self.sites = [self._new("Project Sites", project=self.project, site_name=f"V-{n}") for n in (56, 58)]
		boq = self._new("Project BOQ", project=self.project, company=COMPANY, boq_name=key)
		bill = self._new("BOQ Bill", project_boq=boq, project=self.project, bill_no="1", label="Roof")
		self.boq_item = self._new(
			"BOQ Item", parent_bill=bill, project_boq=boq, project=self.project, label="Roof", description="Roof",
			unit="Nos", total_qty=1000, rate=50,
		)  # fmt: skip
		stock = frappe.get_doc(
			{
				"doctype": "Stock Entry", "stock_entry_type": "Material Receipt", "company": COMPANY,
				"items": [{"item_code": self.item, "qty": 100, "t_warehouse": self.warehouse, "basic_rate": 10}],
			}
		)  # fmt: skip
		stock.insert(ignore_permissions=True, ignore_mandatory=True)
		stock.submit()

	def _new(self, doctype, **values):
		return frappe.get_doc({"doctype": doctype, **values}).insert(ignore_permissions=True, ignore_mandatory=True).name

	def _row(self, area, qty, remarks="", site=0):
		return {
			"boq_item": self.boq_item, "site": self.sites[site], "area_covered": area, "remarks": remarks,
			"materials": [{"item_code": self.item, "qty": qty, "rate": 10}],
		}  # fmt: skip

	def _submit(self, *rows):
		return save_bulk_dpr(self.project, today(), list(rows), submit=True)

	def _warnings(self):
		return [m.message for m in frappe.local.message_log if "This is DPR" in m.message]

	def _count(self):
		return frappe.db.count(DPR, {"project": self.project, "docstatus": 1})

	def test_three_activities_submit_together_and_add_up(self):
		drafts = save_bulk_dpr(
			self.project, today(), [self._row(114, 2, "primer"), self._row(206, 3, "first coat"), self._row(50, 1, "top coat")]
		)["saved_names"]
		rows = [{**self._row(a, q, r), "name": n} for n, (a, q, r) in zip(drafts, ((114, 2, "primer"), (206, 3, "first coat"), (50, 1, "top coat")), strict=True)]
		out = self._submit(*rows)
		self.assertEqual((sorted(out["saved_names"]), out["errors"]), (sorted(drafts), []))
		self.assertEqual(self._count(), 3)
		self.assertEqual(flt(frappe.db.get_value("Bin", {"item_code": self.item, "warehouse": self.warehouse}, "actual_qty")), 94)
		self.assertEqual(get_item_actual_costs(self.boq_item)["material"], 60)  # 6 pieces at 10

	def test_the_limit_is_per_item_site_and_day(self):
		names = self._submit(*[self._row(n, 1) for n in range(1, MAX_DPRS_PER_DAY + 1)])["saved_names"]
		with self.assertRaisesRegex(frappe.ValidationError, "limit is 3 per day"):
			save_bulk_dpr(self.project, today(), [self._row(9, 1)])
		self.assertEqual(self._submit(self._row(1, 1, site=1))["errors"], [])  # another site has its own count
		cancel_bulk_dpr(names[:1])
		self.assertEqual(self._submit(self._row(9, 1))["errors"], [])  # a cancelled one frees its place

	def test_an_exact_copy_is_refused(self):
		self._submit(self._row(114, 2, "Primer"))
		with self.assertRaisesRegex(frappe.ValidationError, "exact copy"):
			save_bulk_dpr(self.project, today(), [self._row(114, 2, " primer ")])
		self.assertEqual(self._submit(self._row(114, 2, "Second coat"))["errors"], [])
		self.assertEqual(self._count(), 2)

	def test_people_are_told_it_is_the_second_or_third(self):
		frappe.clear_messages()
		first = self._submit(self._row(1, 1))["saved_names"][0]
		self.assertEqual(self._warnings(), [])
		draft = save_bulk_dpr(self.project, today(), [self._row(2, 1)])["saved_names"][0]
		self.assertEqual(len(self._warnings()), 1)
		self.assertIn("DPR 2 of 3", self._warnings()[0])
		self.assertIn(first, self._warnings()[0])
		# Bulk DPR Entry, before submitting: the saved draft, a new row for the same work, and another site
		rows = [{**self._row(2, 1), "name": draft}, self._row(3, 1), self._row(4, 1, site=1), self._row(5, 1)]
		asked = get_repeat_dprs(today(), rows)
		self.assertEqual([(r["number"], r["site"]) for r in asked["repeats"]], [(2, "V-56"), (3, "V-56"), (4, "V-56")])
		self.assertEqual((asked["repeats"][0]["before"], asked["limit"]), ([first], 3))
		frappe.clear_messages()
		self._submit(rows[0], rows[1])
		self.assertEqual(self._warnings(), [])  # already asked

	# -------------------------------------------------------------- the site report (DPR Assistant)

	def _line(self, qty, used, site=0, **more):
		return {
			"boq_item": self.boq_item, "project_site": self.sites[site], "qty": qty,
			"materials": [{"item_code": self.item, "qty": used}], **more,
		}  # fmt: skip

	def _sent_report(self, qty=5, used=2):
		"""A report with one line, sent; its materials are at report level, as the page sends them."""
		report = engine.new_report(self.project, today(), None, None, [])
		line = self._line(qty, used)
		materials = [{**m, "boq_item": self.boq_item, "project_site": self.sites[0]} for m in line.pop("materials")]
		with patch.object(approvals, "notify"):
			api.submit_site_report(report.name, {"labour_worked": 3, "work_items": [line], "materials": materials})
		return report.name

	def _add(self, name, *lines):
		with patch.object(approvals, "notify") as told:
			out = api.add_dpr(name, {"work_items": list(lines)})
		self.assertEqual(told.call_args.kwargs["parts"], ("dpr",))  # not the attendance approver again
		return out

	def _stock(self):
		return flt(frappe.db.get_value("Bin", {"item_code": self.item, "warehouse": self.warehouse}, "actual_qty"))

	def test_another_dpr_on_an_approved_report(self):
		name = self._sent_report()
		api.approve_attendance(name)
		first = api.approve_dpr(name)
		self.assertEqual((first["dpr_status"], self._stock(), first["can_add_dpr"]), ("Approved", 98, True))
		out = self._add(name, self._line(7, 3))
		self.assertEqual((out["attendance_status"], out["dpr_status"]), ("Approved", "Waiting"))
		self.assertEqual([(w["qty"], w["activity"], w["approved"]) for w in out["work_items"]], [(5, 1, True), (7, 2, False)])
		self.assertEqual(out["work_items"][0], first["work_items"][0])
		self.assertEqual([(m["qty"], m["activity"]) for m in out["materials"]], [(2, 1), (3, 2)])
		self.assertIn("activity 2", out["history"][0]["text"])
		self.assertIn("1 already approved, 1 to approve", approvals.approver_message(frappe.get_doc(engine.REPORT, name), "dpr"))
		done = api.approve_dpr(name)
		self.assertEqual((done["dpr_status"], self._stock(), self._count()), ("Approved", 95, 2))

	def test_the_same_quantity_again_is_a_dpr_of_its_own(self):
		name = self._sent_report()
		api.approve_dpr(name)
		self._add(name, self._line(5, 2))
		done = api.approve_dpr(name)
		self.assertEqual((done["dpr_status"], len({w["dpr"] for w in done["work_items"]})), ("Approved", 2))

	def test_the_report_keeps_to_the_daily_limit(self):
		self._submit(self._row(1, 1, "entered in the ERP"))
		name = self._sent_report()  # its line takes over the DPR of the ERP
		self._submit(self._row(2, 1, "also entered in the ERP"))
		out = self._add(name, self._line(3, 1))
		self.assertEqual([d["qty"] for d in out["other_dprs"]], [2])
		for lines in ([self._line(4, 1)], [self._line(4, 1, site=1), self._line(5, 1)]):
			with self.assertRaisesRegex(frappe.ValidationError, "limit"):
				self._add(name, *lines)
		self.assertEqual(api.approve_dpr(name)["dpr_status"], "Approved")
		self.assertEqual(self._count(), 3)

	def test_an_added_dpr_is_not_linked_to_one_entered_in_the_erp(self):
		name = self._sent_report()
		self._submit(self._row(2, 1, "in the ERP", site=1))
		line = self._add(name, self._line(3, 1, site=1))["work_items"][1]
		self.assertEqual((line["activity"], line["dpr_existing"], line["dpr_note"]), (2, 0, ""))

	def test_an_added_dpr_must_be_complete_and_in_time(self):
		name = self._sent_report()
		for line in ({}, self._line(0, 1), self._line(3, 1, project_site=None)):
			with self.assertRaises(frappe.ValidationError):
				self._add(name, line)
		with patch.object(api, "_is_manager", return_value=False), patch.dict(frappe.session, user="someone@example.com"):
			report = frappe.get_doc(engine.REPORT, name)
			self.assertTrue(api.can_add_dpr(report))
			report.report_date = frappe.utils.add_days(today(), -api.EDIT_DAYS - 1)
			self.assertFalse(api.can_add_dpr(report))

	def test_an_approver_with_an_old_page_does_not_lose_the_added_dpr(self):
		name = self._sent_report()
		old = api.get_site_report(name)
		seen = [f"{w['boq_item']}|{w['project_site']}|{w['activity']}" for w in old["work_items"]]
		self._add(name, self._line(3, 1))
		page = {"known_lines": seen, "work_items": old["work_items"], "materials": old["materials"]}
		with self.assertRaisesRegex(frappe.ValidationError, "Reload"):
			api.approve_dpr(name, page)
		now = api.get_site_report(name)
		page = {"known_lines": [f"{w['boq_item']}|{w['project_site']}|{w['activity']}" for w in now["work_items"]], "work_items": now["work_items"], "materials": now["materials"]}
		self.assertEqual(api.approve_dpr(name, page)["dpr_status"], "Approved")
		self.assertEqual(self._stock(), 97)

	def test_moving_a_dpr_to_the_other_site_keeps_the_lines_apart(self):
		name = self._sent_report()
		out = self._add(name, self._line(3, 1, site=1))
		dpr = frappe.get_doc(DPR, out["work_items"][1]["dpr"])
		dpr.project_sites = self.sites[0]
		dpr.save(ignore_permissions=True)
		now = api.get_site_report(name)
		self.assertEqual([(w["project_site"], w["activity"]) for w in now["work_items"]], [(self.sites[0], 1), (self.sites[0], 2)])
		self.assertEqual([(m["qty"], m["activity"]) for m in now["materials"]], [(2, 1), (1, 2)])

	def test_the_chat_offers_another_dpr_once(self):
		name = self._sent_report()
		report = frappe.get_doc(engine.REPORT, name)
		html = chat.already_sent(report)
		self.assertIn(f"/site-report/{name}?add=1", html)
		self.assertEqual(chat_status.render(html, "x"), str(chat_status.BeautifulSoup(html, "html.parser")))

	def test_claude_adds_another_dpr_after_a_preview(self):
		if "erp_ai" not in frappe.get_installed_apps():
			self.skipTest("Needs erp_ai")
		from erp_ai.api import site_report

		name = self._sent_report()
		asked = {
			"project": self.project, "work": [{"boq_item": self.boq_item, "qty": 7, "site": "V-56"}],
			"materials": [{"item": self.item, "qty": 3}],
		}  # fmt: skip
		with patch.object(approvals, "notify"):
			preview = site_report.dpr_add(**asked)
			self.assertIn("DPR 2 of 3", str(preview))
			self.assertEqual(len(api.get_site_report(name)["work_items"]), 1)  # nothing saved yet
			done = site_report.dpr_add(**asked, confirm=True)
		self.assertEqual((done["done"], done["dpr_approval"], [w["qty"] for w in done["work"]]), (True, "Waiting", [5, 7]))
		self.assertEqual([(m["qty"], m["activity"]) for m in done["materials"]], [(2, 1), (3, 2)])
