# Copyright (c) 2026, Construction Management
# License: MIT

"""The site report by chat. The AI model is replaced by prepared answers; nothing leaves the site."""

import array
import io
import json
import wave
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import add_days, getdate, today

from construction_management.dpr_bot import api, approvals, chat, chat_form, chat_status, checks, conversation, engine, openrouter, voice
from construction_management.tests import test_multiple_dprs_per_day as boq_tests
from construction_management.tests.test_dpr_bot import DAY, DPRBotTestCase, _user


def _work(**values):
	return {
		"place": "G-75", "site": None, "site_options": [], "activity": "membrane", "boq": None, "boq_options": [],
		"done_today": True, "quantity": None, "unit": None, "no_quantity_reason": None, "finished": None,
		"workers": [], "worker_count": None, **values,
	}  # fmt: skip


def _material(**values):
	return {"name": "membrane", "item": None, "item_options": [], "quantity": None, "unit": None, "left_on_site": None, "left_unit": None, "work_number": None, **values}


def _draft(**values):
	return {**json.loads(json.dumps(conversation.EMPTY)), **values}


def _messages(*texts):
	return [{"text": t, "time": "", "new": True} for t in texts]


def _lists(**values):
	boq = {"boq_item": "BOQ-1", "label": "Roof membrane", "unit": "M2"}
	return frappe._dict(
		**{
			"form": {"workers": [], "has_roster": True, "external_workers": 10, "boq_progress": {}},
			"people": {}, "sites": {"S1": {"name": "SITE-1", "label": "G-75"}}, "boq": {"B1": boq}, "items": {},
			"site_in": "07:00", "site_out": "17:00", **values,
		}
	)  # fmt: skip


COMPLETE = {
	"nobody_absent": True, "no_material_used": True, "tomorrow_plan": "G-79 wet area", "tomorrow_workers": 6,
	"nothing_needed": True, "no_problems": True,
}  # fmt: skip


class TestReading(UnitTestCase):
	def test_only_figures_the_engineer_wrote_are_kept(self):
		draft = _draft(work=[_work(quantity=85), _work(place="G-49", quantity=12)], present_count=8)
		out = conversation._checked(draft, _messages("G-75 85 m2 done, total 8 ppl"))
		self.assertEqual([w["quantity"] for w in out["work"]], [85, None])
		self.assertEqual(out["present_count"], 8)

	def test_numbers_in_messages(self):
		said = conversation.said_numbers(_messages("area 1,250.5 m2, 85sqm", "two masons"))
		self.assertEqual(said, {1250.5, 85, 2})

	def test_names_not_in_the_lists_are_dropped(self):
		draft = _draft(work=[_work(boq="B1", site="S9", boq_options=["B1", "B7"])], absent=["E5"])
		out = conversation._translate(draft, _lists(), to_ids=True)
		self.assertEqual((out["work"][0]["boq"], out["work"][0]["site"], out["work"][0]["boq_options"]), ("BOQ-1", None, ["BOQ-1"]))
		self.assertEqual(out["absent"], [])

	def test_names_and_earlier_dprs_decide(self):
		self.assertEqual(conversation.plain_place("Villa no.- 71"), conversation.plain_place("V-71"))
		self.assertEqual(conversation.plain_place("Z6-V106"), conversation.plain_place("Z6 - 106"))
		self.assertNotEqual(conversation.plain_place("G-71,75"), conversation.plain_place("G-71"))
		lists = _lists()
		matched = conversation._matched(_draft(work=[_work(place="Villa G-75"), _work(place="G-80")]), lists)
		self.assertEqual([w["site"] for w in matched["work"]], ["SITE-1", None])
		self.assertEqual(conversation.plain_place("villa 95to98, Town house roof"), conversation.plain_place("V-95 to 98  Townhouse roof"))

	def test_the_boq_item_is_suggested_and_only_in_the_same_unit(self):
		boq = {f"B{i}": {"boq_item": f"BOQ-{i}", "label": "Roof", "unit": u} for i, u in ((1, "M2"), (2, "M2"), (3, "LM"))}
		lists = _lists(boq=boq, done_before={"SITE-1": ["BOQ-2"], None: ["BOQ-2", "BOQ-3"]})
		line = {"site": "SITE-1", "unit": "sqm"}
		pick = lambda **w: conversation._boq_for(_work(**w), lists)  # noqa: E731
		self.assertEqual(pick(boq="BOQ-1", **line), ("BOQ-1", False))
		self.assertEqual(pick(boq_options=["BOQ-1", "BOQ-2"], **line), ("BOQ-2", True))  # done there before
		self.assertEqual(pick(boq_options=["BOQ-1"], **line), ("BOQ-1", True))
		self.assertEqual(pick(site="SITE-1", unit="Rm"), (None, False))  # only done elsewhere: not a guess to make
		self.assertEqual(pick(**line), ("BOQ-2", True))  # done at this place before
		self.assertEqual(pick(site="SITE-1", unit="Kg"), (None, False))

	def test_layers_of_one_boq_item_stay_separate(self):
		line = {"boq": "BOQ-1", "site": "SITE-1", "unit": "m2"}
		draft = _draft(work=[_work(activity=a, quantity=60, **line) for a in ("primer", "geotextile", "membrane", "screed")])
		draft = conversation._checked(draft, _messages("60"))
		placed = conversation._placed(draft, _lists())
		self.assertEqual([p["activity"] for p in placed.values()], [1, 2, 3])
		self.assertIn("screed", conversation._missing(draft, _lists())[0])

	def test_the_usual_product_is_suggested(self):
		items = {f"M{i}": {"item_code": f"I{i}", "item_name": f"Item {i}", "uom": u} for i, u in ((1, "Nos"), (2, "Nos"), (3, "ZZ"))}
		lists = _lists(items=items, stock={"I1": 5, "I2": 50})
		pick = lambda boq=None, **m: conversation._item_for(_material(quantity=9, unit="roll", **m), boq, lists)  # noqa: E731
		options = {"item_options": ["I3", "I1", "I2"]}
		self.assertEqual((pick(**options)[0]["item_code"], pick(**options)[2]), ("I2", True))  # the most in store
		lists.used_lately = {"I1": 3}
		self.assertEqual(pick(**options)[0]["item_code"], "I1")  # what the project uses, before the stock
		lists.used_lately = {}
		lists.form["usual_materials"] = {"BOQ-1": [{"item_code": "I1"}]}
		self.assertEqual(pick("BOQ-1", **options)[0]["item_code"], "I1")
		self.assertEqual((pick(item="I2")[0]["item_code"], pick(item="I2")[2]), ("I2", False))
		self.assertEqual(pick(item="I3"), (None, None, False))

	def test_the_same_work_twice_becomes_one_line(self):
		line = {"boq": "BOQ-1", "site": "SITE-1"}
		draft = _draft(work=[_work(quantity=40, **line), _work(quantity=45, **line)], materials=[_material(work_number=2)])
		out = conversation._checked(draft, _messages("40 and then 45"))
		self.assertEqual([w["quantity"] for w in out["work"]], [85])
		self.assertEqual(out["materials"][0]["work_number"], 1)

	def test_times_must_be_said(self):
		out = conversation._checked(_draft(site_in="07:00", site_out="17:00"), _messages("7 to 5"))
		self.assertEqual((out["site_in"], out["site_out"]), ("07:00", "17:00"))
		self.assertIsNone(conversation._checked(_draft(site_in="07:00"), _messages("full day"))["site_in"])


class TestQuestions(UnitTestCase):
	def _keys(self, draft, lists=None):
		return [p[1] for p in conversation._open_points(draft, lists or _lists())]

	def test_order_and_nothing_left(self):
		self.assertEqual(self._keys(_draft()), ["work", "absent", "material", "tomorrow", "needed", "problems"])
		done = _draft(work=[_work(boq="BOQ-1", site="SITE-1", quantity=85, unit="sqm")], **COMPLETE)
		self.assertEqual(self._keys(done), [])

	def test_a_morning_plan_is_not_finished_work(self):
		plan = _draft(work=[_work(boq="BOQ-1", site="SITE-1", quantity=85, done_today=False)], **COMPLETE)
		self.assertEqual(self._keys(plan), ["qty:G-75 membrane"])
		self.assertEqual(conversation._placed(plan, _lists()), {})

	def test_other_unit_and_too_much_are_questioned(self):
		line = {"boq": "BOQ-1", "site": "SITE-1", "quantity": 85}
		self.assertEqual(self._keys(_draft(work=[_work(**line, unit="LM")], **COMPLETE)), ["unit:G-75 membrane"])
		lists = _lists()
		lists.form["boq_progress"] = {"BOQ-1": {"balance": 50}}
		self.assertEqual(self._keys(_draft(work=[_work(**line)], **COMPLETE), lists), ["once:G-75 membrane:85"])

	def test_a_count_that_does_not_match_the_roster(self):
		draft = _draft(work=[_work(boq="BOQ-1", site="SITE-1", quantity=85)], **{**COMPLETE, "nobody_absent": False}, present_count=8)
		self.assertEqual(self._keys(draft), ["absent"])
		self.assertEqual(self._keys({**draft, "absent_not_in_list": ["A", "B"]}), [])

	def test_a_reason_replaces_the_quantity(self):
		draft = _draft(work=[_work(boq="BOQ-1", site="SITE-1", no_quantity_reason="rain")], **COMPLETE)
		self.assertEqual(self._keys(draft), [])
		self.assertIn("rain", conversation._missing(draft, _lists())[0])

	def test_a_question_is_not_asked_forever(self):
		state = frappe._dict(draft=_draft(**COMPLETE), asked={}, skipped=[])
		self.assertTrue(all(conversation._next(state, _lists()) for _i in range(conversation.MAX_ASKED)))
		self.assertEqual(conversation._next(state, _lists()), "")

	def test_material_in_a_unit_the_erp_does_not_know(self):
		item = {"item_code": "ZZ-NONE", "item_name": "Membrane roll", "uom": "Nos"}
		lists = _lists(items={"M1": item})
		draft = _draft(materials=[_material(item="ZZ-NONE", quantity=9, unit="Ltr")])
		row = conversation._split_materials(draft, lists)[0]
		self.assertEqual((row["item_code"], row["said"]), (None, "membrane 9 Ltr"))

	def test_one_message_for_everything_of_a_kind(self):
		site = {"site": "SITE-1", "boq": "BOQ-1"}
		draft = _draft(work=[_work(**site), _work(place="G-49", activity="foam", **site), _work(place="X-1")], **COMPLETE)
		state = frappe._dict(draft=draft, asked={}, skipped=[])
		html = conversation._next(state, _lists())
		for text in ("How much was completed today", "G-75 membrane (m²)", "G-49 foam (m²)", "I do not find “X-1”"):
			self.assertIn(text, html)
		state = frappe._dict(draft=_draft(), asked={}, skipped=[])
		groups = {p[0] for p in conversation._open_points(_draft(), _lists())}
		self.assertLessEqual(len(groups), 5)

	def test_a_roll_is_one_piece(self):
		item = {"item_code": "ZZ-NONE", "uom": "Nos"}
		self.assertEqual(conversation._stock_qty({"quantity": 9, "unit": "rolls"}, item), 9)
		self.assertIsNone(conversation._stock_qty({"quantity": 80, "unit": "Ltr"}, item))

	def test_pieces_of_a_roll_item_are_rolls_to_check(self):
		items = {"M1": {"item_code": "I1", "item_name": "Membrane", "uom": "M2"}}
		pick = lambda **m: conversation._item_for(_material(quantity=9, item="I1", **m), None, _lists(items=items))  # noqa: E731
		row = lambda uom, factor: frappe._dict(uom=uom, conversion_factor=factor)  # noqa: E731
		with patch.object(frappe, "get_all", return_value=[row("M2", 1), row("ROLL", 10)]):
			self.assertEqual(pick(unit="pcs")[1:], (90, True))
			self.assertEqual(pick(unit="roll")[1:], (90, False))
		with patch.object(frappe, "get_all", return_value=[row("ROLL", 10), row("BOX", 40)]):
			self.assertEqual(pick(unit="pcs"), (None, None, False))

	def test_the_engineer_is_not_asked_about_a_product_the_bot_picked(self):
		row = {"item_code": "I1", "item_name": "BRAND X 4MM", "qty": 90, "uom": "M2", "said": "membrane 9 pcs"}
		today_of = lambda **v: checks.today_materials(frappe._dict(materials=[{**row, **v}]))  # noqa: E731
		picked, sure = today_of(suggested=1)["I1"], today_of(suggested=0)["I1"]
		self.assertEqual((picked["bot_match"], picked["label"]), (True, "membrane"))
		self.assertEqual((sure["bot_match"], sure["label"]), (False, "BRAND X 4MM"))

	def test_people_and_material_of_every_layer(self):
		line = {"boq": "BOQ-1", "site": "SITE-1", "unit": "sqm"}
		layers = [_work(activity=a, quantity=60, **line) for a in ("primer", "membrane")]
		draft = _draft(work=layers, materials=[_material(name="membrane", quantity=6, unit="roll")], **COMPLETE)
		draft["no_material_used"] = False
		keys = lambda: [p[1] for p in conversation._open_points(draft, _lists())]  # noqa: E731
		self.assertEqual(keys(), ["ppl:G-75 primer", "ppl:G-75 membrane", "where:membrane", "once:left:membrane"])
		state = frappe._dict(draft=draft, asked={}, skipped=[])
		self.assertEqual(conversation._next(state, _lists()).count("How many people worked on each"), 1)
		layers[0]["worker_count"], layers[1]["worker_count"] = 2, 4
		draft["materials"][0].update(work_number=2, left_on_site=0)
		self.assertEqual(keys(), [])
		draft["work"] = layers[1:]
		layers[1]["worker_count"] = None
		self.assertEqual(keys(), [])  # one work: it was everybody

	def test_the_plan_for_tomorrow_is_not_work_of_today(self):
		done, plan = _work(quantity=85), _work(place="G-79", activity="wet area", done_today=False, worker_count=6)
		state = frappe._dict(asking="tomorrow", draft=_draft(work=[done]))
		draft = _draft(work=[plan, done], materials=[_material(work_number=2)])
		conversation._plan_is_not_work(state, draft)
		self.assertEqual((draft["work"], draft["materials"][0]["work_number"]), ([done], 1))
		self.assertEqual((draft["tomorrow_plan"], draft["tomorrow_workers"]), ("G-79 wet area", 6))
		state.asking, draft = "work", _draft(work=[done, plan])
		conversation._plan_is_not_work(state, draft)
		self.assertEqual(len(draft["work"]), 2)

	def test_a_finished_material_is_a_count_of_nothing(self):
		draft = _draft(materials=[_material(quantity=5, left_on_site=0), _material(quantity=5, left_on_site=7)])
		out = conversation._checked(draft, _messages("5 rolls used, nothing left"))
		self.assertEqual([m["left_on_site"] for m in out["materials"]], [0, None])

	def test_what_starts_a_report(self):
		found = [bool(conversation.WORK_TEXT.search(t)) for t in ("85 sqm done", "20 ppl on site", "9 rolls", "hello", "1171", "my status")]
		self.assertEqual(found, [True, True, True, False, False, False])

	def test_outside_labour_is_as_rostered_unless_written(self):
		counts = [conversation._outside_labour(_draft(subcontractor_workers=n), _lists()) for n in (None, 0, 4)]
		self.assertEqual(counts, [10, 0, 4])

	def test_confirm_words(self):
		for text in ("ok", "OK sir", "yes, correct", "haan", "okay thanks"):
			self.assertTrue(conversation.CONFIRM_WORDS.match(text), text)
		for text in ("ok but 90", "not ok", "yes 85", "okay tomorrow"):
			self.assertFalse(conversation.CONFIRM_WORDS.match(text), text)


class TestTickLists(UnitTestCase):
	"""What is ticked ends in the draft as if the AI had read it."""

	def _lists(self):
		people = {f"E{i}": {"employee": f"EMP-{i}", "employee_name": f"Worker {i}", "staff_role": None, "overtime": i == 1} for i in (1, 2)}
		items = {"M1": {"item_code": "I1", "item_name": "Membrane roll", "uom": "M2", "available_qty": 777}}
		return _lists(people=people, items=items, done_before={}, used_lately={}, left_before={"I1": 200})

	def _apply(self, asking, draft, picks):
		lists = self._lists()
		with patch.object(chat_form, "_units", return_value={"I1": {"ROLL": 10, "M2": 1}}):
			_title, sections = chat_form.FORMS[asking](draft, lists)
		self.assertNotIn("777", json.dumps(sections))  # only as what was there before, see below
		return chat_form.APPLY[asking](draft, chat_form._rows(sections, picks), lists)

	def test_several_layers_of_one_work(self):
		draft = _draft()
		entries = [{"site": "SITE-1", "layer": "primer", "quantity": "60", "people": "2"}, {"site": "SITE-1", "layer": "membrane", "quantity": "85", "people": "4"}]
		lines = self._apply("work", draft, {"work": {"BOQ-1": entries, "BOQ-9": [{}]}})
		self.assertEqual([(w["activity"], w["quantity"], w["worker_count"]) for w in draft["work"]], [("primer", 60, 2), ("membrane", 85, 4)])
		self.assertEqual(lines[0], "Roof membrane: G-75, primer, 60 m², 2 people")
		self.assertEqual([p["activity"] for p in conversation._placed(draft, _lists()).values()], [1, 2])
		self.assertEqual([p[1] for p in conversation._open_points(draft, _lists()) if p[0] == "work"], [])

	def test_only_what_is_missing(self):
		draft = _draft(work=[_work(quantity=60, unit="sqm", site="SITE-1", activity="primer"), _work(site="SITE-1")])
		lines = self._apply("work", draft, {"missing": {"1": [{"people": "2"}], "2": [{"quantity": "85", "people": "4"}]}})
		self.assertEqual([(w["quantity"], w["worker_count"]) for w in draft["work"]], [(60, 2), (85, 4)])
		self.assertEqual(len(lines), 2)

	def test_people_material_and_tomorrow(self):
		draft = _draft(work=[_work(quantity=85, unit="sqm", site="SITE-1", boq="BOQ-1")])
		self.assertEqual(self._apply("people", draft, {"overtime": {"EMP-1": [{"hours": "2"}]}}), ["Nobody absent", "Overtime: Worker 1 2 h"])
		self.assertTrue(draft["nobody_absent"])
		self._apply("material", draft, {"material": {"I1": [{"quantity": "9", "unit": "ROLL", "left": "0"}]}})
		material = draft["materials"][0]
		self.assertEqual((material["item"], material["quantity"], material["unit"], material["left_on_site"], material["work_number"]), ("I1", 9, "ROLL", 0, 1))
		self._apply("tomorrow", draft, {"places": {"SITE-1": [{}]}, "total": {"total": [{"people": "6"}]}})
		self._apply("needs", draft, {"needed": {"I1": [{"quantity": "20", "unit": "ROLL", "date": "2027-01-02"}]}, "problem": {"problem": [{}]}})
		self.assertIn("Membrane roll 20 ROLL", draft["material_needed"])
		self.assertEqual(list(conversation._open_points(draft, _lists())), [])
		self.assertEqual(self._apply("material", _draft(), {}), ["No material used today"])

	def test_what_is_left_is_worked_out_from_the_stock(self):
		draft = _draft(work=[_work(quantity=85, unit="sqm", site="SITE-1", boq="BOQ-1")])
		with patch.object(chat_form, "_units", return_value={"I1": {"ROLL": 10, "M2": 1}}):
			option = chat_form._material_form(draft, self._lists())[1][0]["options"][0]
		self.assertEqual(option["before"], {"ROLL": 20, "M2": 200})
		self.assertEqual((option["stock"], option["stock_unit"]), (20, "ROLL"))  # as the site counts it
		pick = {"quantity": "9", "unit": "ROLL", "left": "11", "left_auto": "1"}
		self.assertIn("11 ROLL left on site (calculated)", self._apply("material", draft, {"material": {"I1": [pick]}})[0])
		item = {"item_code": "I1", "uom": "ROLL"}
		self.assertIsNone(conversation._left_qty(draft["materials"][0], item))  # not a count to compare with the ERP
		self.assertNotIn("left", " ".join(p[1] for p in conversation._open_points(draft, _lists())))
		counted = _draft(work=draft["work"])
		self._apply("material", counted, {"material": {"I1": [{**pick, "left": "10", "left_auto": ""}]}})
		self.assertEqual(conversation._left_qty(counted["materials"][0], item), 10)
		typed = _material(item="I1", quantity=30, unit="M2", work_number=1)
		self.assertEqual(chat_form._before(typed, self._lists()), {"before": {"": 200}, "used": 30})

	def _two_works(self):
		return _draft(work=[_work(quantity=85, unit="sqm", site="SITE-1", boq="BOQ-1"), _work(quantity=20, unit="sqm", site="SITE-1", boq="BOQ-2", activity="primer")])

	def test_every_material_names_its_boq_service(self):
		one = _draft(work=[_work(quantity=85, unit="sqm", site="SITE-1", boq="BOQ-1")])
		field = lambda draft, lists: next(f for f in chat_form._material_form(draft, lists)[1][0]["options"][0]["fields"] if f["key"] == "work")  # noqa: E731
		self.assertEqual(field(one, self._lists())["default"], "1")
		lists = self._lists()
		self.assertNotIn("default", field(self._two_works(), lists))
		lists.form["usual_materials"] = {"BOQ-2": [{"item_code": "I1"}]}
		self.assertEqual(field(self._two_works(), lists)["default"], "2")

	def test_one_material_on_two_boq_services(self):
		draft = self._two_works()
		entries = [{"quantity": "9", "unit": "ROLL", "left": "11", "work": "1"}, {"quantity": "2", "unit": "M2", "left": "5", "work": "2"}, {"work": "2"}]
		self._apply("material", draft, {"material": {"I1": entries}})
		self.assertEqual(
			[(m["quantity"], m["unit"], m["left_on_site"], m["work_number"]) for m in draft["materials"]], [(9, "ROLL", 11, 1), (2, "ROLL", None, 2)]
		)
		self.assertEqual([p[1] for p in conversation._open_points(draft, _lists()) if p[0] == "material"], [])

	def test_material_stands_below_its_work_in_the_summary(self):
		row = lambda said, boq: {"said": said, "boq_item": boq, "project_site": "SITE-1", "activity": 1}  # noqa: E731
		placed = {n: {"boq_item": f"BOQ-{n}", "project_site": "SITE-1", "activity": 1} for n in (1, 2)}
		self.assertEqual(
			conversation._by_work([row("membrane", "BOQ-1"), row("primer", "BOQ-2"), {"said": "tape"}], placed), ({1: ["membrane"], 2: ["primer"]}, ["tape"])
		)
		self.assertEqual(conversation._by_work([{"said": "tape"}], {1: placed[1]}), ({1: ["tape"]}, []))

	def test_materials_in_stock_come_first_with_their_stock(self):
		lists = self._lists()
		lists["items"] = {k: {"item_code": k, "item_name": k, "uom": "ROLL"} for k in ("A", "B", "C")}
		lists.left_before, lists.used_lately = {"A": 0, "B": 4, "C": -2}, {"A": 9}
		options = chat_form._item_options(lists, "quantity", [("Used today",)], in_stock_first=True)
		self.assertEqual([(o["value"], o["stock"]) for o in options], [("B", 4), ("A", 0), ("C", 0)])
		lists.left_before = {}  # a project without a store
		self.assertNotIn("stock", chat_form._item_options(lists, "quantity", [("Used today",)], in_stock_first=True)[0])

	def test_new_site_is_the_first_choice_also_without_any_site(self):
		for sites in ({}, _lists().sites):
			fields = chat_form._work_form(_draft(), _lists(sites=sites, done_before={}))[1][0]["fields"]
			self.assertEqual(next(f for f in fields if f["key"] == "site")["options"][0]["value"], chat_form.NEW_SITE)

	def test_impossible_numbers(self):
		for entry in ({"quantity": "-5"}, {"people": "2.5"}):
			with self.assertRaises(frappe.ValidationError):
				self._apply("work", _draft(), {"work": {"BOQ-1": [entry]}})


class TestOpenRouter(UnitTestCase):
	def test_the_answer_format_stays_within_the_providers_limit(self):
		self.assertLessEqual(json.dumps(conversation.SCHEMA).count('"null"'), 16)

	def test_the_providers_reason_is_shown(self):
		raw = json.dumps({"error": {"message": "too many fields"}})
		error = {"message": "Provider returned error", "metadata": {"raw": raw}}
		self.assertIn("too many fields", self._complete(400, {"error": error})[0])

	def _complete(self, status, body):
		with patch.object(openrouter, "_post", return_value=(status, body)) as post:
			try:
				return openrouter.complete("s", "c", {"required": ["a"]}), post.call_args[0][0]
			except openrouter.AIError as e:
				return str(e), post.call_args[0][0]

	def test_answers_and_errors(self):
		good = {"choices": [{"message": {"content": '{"a": 1}'}}]}
		answer, payload = self._complete(200, good)
		self.assertEqual(answer, {"a": 1})
		self.assertEqual(payload["provider"]["data_collection"], "deny")
		self.assertIn("No credits", self._complete(402, {"error": {"message": "No credits"}})[0])
		self.assertIn("form", self._complete(200, {"choices": [{"message": {"content": "hello"}}]})[0])

	def test_without_a_key_nothing_is_sent(self):
		settings = frappe._dict(get_password=lambda *a, **k: None)
		with patch.object(frappe, "get_single", return_value=settings), patch.object(openrouter.requests, "post") as post:
			self.assertEqual(openrouter._post({})[0], 0)
		post.assert_not_called()


def conversation_buttons(case) -> list[str]:
	frappe.set_user(case.engineer)
	try:
		return [b["text"] for b in chat.chat_questions(case._talk())]
	finally:
		frappe.set_user("Administrator")


class TestDaysWithoutWork(UnitTestCase):
	def _keys(self, draft, lists=None):
		return [p[1] for p in conversation._open_points(draft, lists or _lists())]

	def test_only_what_matters_is_asked(self):
		rain = _draft(no_work_reason="rain")
		self.assertEqual(self._keys(rain), ["came", "tomorrow", "needed", "problems"])
		self.assertEqual(self._keys(_draft(no_work_reason="rain", present_count=0)), ["tomorrow", "needed", "problems"])
		self.assertEqual(self._keys(_draft(no_work_reason="rain", nobody_absent=True)), ["once:hours", "tomorrow", "needed", "problems"])
		self.assertEqual(self._keys(_draft(no_work_reason="weekly off", present_count=0)), ["tomorrow"])
		self.assertEqual(self._keys(_draft(no_work_reason="not said", present_count=0))[0], "once:why")

	def test_work_before_the_rain_is_a_normal_day(self):
		draft = _draft(work=[_work(boq="BOQ-1", site="SITE-1", quantity=85)], no_work_reason="rain", **COMPLETE)
		self.assertFalse(conversation._no_work(draft))
		self.assertEqual(conversation._missing(draft, _lists()), [])

	def test_nobody_is_zero_only_without_work(self):
		self.assertEqual(conversation._checked(_draft(no_work_reason="rain", present_count=0), _messages("rain"))["present_count"], 0)
		self.assertIsNone(conversation._checked(_draft(present_count=0), _messages("x"))["present_count"])

	def test_an_inspection_is_work_without_a_quantity(self):
		draft = _draft(work=[_work(activity="flood test", site="SITE-1", no_quantity_reason="inspection")], **COMPLETE)
		self.assertEqual((self._keys(draft), conversation._missing(draft, _lists())), ([], []))

	def test_the_people_left_when_the_rain_stopped_the_work(self):
		draft = _draft(work=[_work(boq="BOQ-1", site="SITE-1", quantity=85)], notes="Work stopped at 13:00, rain", **COMPLETE)
		self.assertEqual(self._keys(draft), ["once:out"])
		self.assertEqual(self._keys({**draft, "site_out": "13:00"}), [])

	def test_names_of_holidays(self):
		label = lambda text, off=0: conversation.holidays._label(frappe._dict(description=text, weekly_off=off))  # noqa: E731
		self.assertEqual(label("Sunday", 1), "weekly off")
		self.assertEqual(label("رأس السنة الميلادية"), "New Year")
		self.assertEqual(label("عيد الفطر (المقدرة)"), "Eid al-Fitr, date to be confirmed")
		self.assertEqual((label("عطلة"), label("Company day")), ("public holiday", "Company day"))


class TestWithoutARoster(UnitTestCase):
	"""Nobody is asked to count people, and the site's time is there to tap."""

	def _lists(self, **values):
		form = {"workers": [], "has_roster": False, "external_workers": 0, "boq_progress": {}}
		return _lists(form=form, site_in="", site_out="", usual_time=["07:00", "17:00"], **values)

	def _state(self, draft):
		state = frappe._dict(draft=draft, asked={}, skipped=[])
		state.html = conversation._next(state, self._lists())
		return state

	def test_only_the_time_is_asked(self):
		line = {"boq": "BOQ-1", "site": "SITE-1", "unit": "sqm", "quantity": 60}
		draft = _draft(work=[_work(activity=a, **line) for a in ("primer", "membrane")], **COMPLETE)
		self.assertEqual([p[1] for p in conversation._open_points(draft, self._lists())], ["times"])
		self.assertEqual(conversation._missing(draft, self._lists()), [])
		state = self._state(draft)
		self.assertIn("Usually 07:00 to 17:00", state.html)
		answers = conversation._shortcut("07:00 to 17:00", state)
		conversation._settle(state, draft, answers)
		self.assertEqual((draft["site_in"], draft["site_out"]), ("07:00", "17:00"))
		self.assertEqual(self._state(draft).html, "")

	def test_a_number_that_was_written_is_kept(self):
		one = _draft(work=[_work(quantity=60, worker_count=4)])
		self.assertEqual(conversation._own_labour(one, self._lists()), 4)
		two = _draft(work=[_work(quantity=60, worker_count=4), _work(activity="primer", worker_count=4)])
		self.assertEqual(conversation._own_labour(two, self._lists()), 0)  # maybe the same four people
		self.assertEqual(conversation._own_labour({**two, "present_count": 6}, self._lists()), 6)

	def test_yes_to_the_offered_time(self):
		draft = lambda: _draft(site_in="07:00", site_out="17:00")  # noqa: E731
		self.assertIsNone(conversation._checked(draft(), _messages("yes"))["site_in"])
		self.assertEqual(conversation._checked(draft(), _messages("yes"), ["07:00", "17:00"])["site_in"], "07:00")

	def test_the_time_in_the_list_is_already_chosen(self):
		draft, lists = _draft(), self._lists(asked={"times"})
		_title, sections = chat_form._people_form(draft, lists)
		self.assertEqual([s["key"] for s in sections], ["time"])
		self.assertEqual([f["default"] for f in sections[0]["fields"]], ["07:00", "17:00"])
		rows = chat_form._rows(sections, {"time": {"time": [{"start": "08:00", "end": "17:30"}]}})
		self.assertEqual(chat_form._apply_people(draft, rows, lists), ["Site time: 08:00 to 17:30"])
		self.assertEqual((draft["site_in"], draft["site_out"], draft["nobody_absent"]), ("08:00", "17:30", False))
		with self.assertRaises(frappe.ValidationError):
			chat_form._rows(sections, {"time": {"time": [{"start": "25:00"}]}})
		_title, sections = chat_form._people_form(draft, self._lists(asked={"once:out"}))
		self.assertEqual(sections[0]["fields"][1]["default"], "17:30")

	def test_the_office_sees_that_the_number_is_not_known(self):
		report = {"labour_worked": 0, "roster_workers": 0}
		self.assertEqual(engine._labour(report), "not given")
		self.assertEqual(engine._labour({**report, "work_done": "No work today: rain"}), "0")
		self.assertEqual(engine._labour({**report, "roster_workers": 8}), "0")


class TestNewSites(UnitTestCase):
	def _state(self, place="Villa 99"):
		draft = _draft(work=[_work(place=place, boq="BOQ-1", quantity=85, unit="sqm")], **COMPLETE)
		state = frappe._dict(draft=draft, asked={}, skipped=[])
		state.html = conversation._next(state, _lists())
		return state

	def test_only_a_place_that_is_not_there_is_offered(self):
		state = self._state()
		self.assertEqual(conversation._buttons(state)[0][0], "Add “Villa 99” as new site")
		self.assertEqual(conversation._unknown_places(self._state("Plot G75").draft, _lists()), {})  # written another way
		self.assertEqual(conversation._unknown_places(self._state("Villa").draft, _lists()), {})  # no name at all

	def test_what_means_a_new_site(self):
		state = self._state()
		for text in ("new site", "yes", "add it", "its a new villa", "Add"):
			self.assertTrue(conversation._says_new(state, text), text)
		for text in ("not a new site", "it is G-75", "no"):
			self.assertFalse(conversation._says_new(state, text), text)
		state.draft["work"][0]["site_options"] = ["SITE-1"]  # "which of these is it?"
		self.assertEqual([conversation._says_new(state, t) for t in ("yes", "new site")], [False, True])
		self.assertFalse(conversation._says_new(frappe._dict(points=[("work", "")]), "new site"))

	def test_the_tap_makes_it_once(self):
		state = self._state()
		conversation._settle(state, state.draft, conversation._shortcut("Add “Villa 99” as new site", state))
		with patch.object(api, "add_site", return_value={"name": "SITE-9", "label": "Villa 99", "created": True}) as add:
			html = conversation._add_places(frappe._dict(name="R"), state, state.draft)
			self.assertEqual(conversation._add_places(frappe._dict(name="R"), state, state.draft), "")
		add.assert_called_once_with("R", "Villa 99")
		self.assertIn("New site added: Villa 99", html)
		self.assertEqual((state.draft["work"][0]["site"], state.new_sites), ("SITE-9", ["Villa 99"]))

	def test_new_site_in_the_work_list(self):
		draft, state = _draft(), frappe._dict()
		lists = _lists(done_before={})
		_title, sections = chat_form._work_form(draft, lists)
		rows = chat_form._rows(sections, {"work": {"BOQ-1": [{"site": "+new", "new_site": "Villa 99", "quantity": "85"}]}})
		with patch.object(api, "add_site", return_value={"name": "SITE-9", "label": "Villa 99", "created": True}):
			self.assertTrue(chat_form._add_sites(frappe._dict(name="R"), state, rows))
		lists.sites["S2"] = {"name": "SITE-9", "label": "Villa 99"}
		self.assertEqual(chat_form._apply_work(draft, rows, lists), ["Roof membrane: Villa 99, 85 m²"])
		self.assertEqual((draft["work"][0]["place"], draft["work"][0]["site"]), ("Villa 99", "SITE-9"))
		ignored = chat_form._rows(sections, {"work": {"BOQ-1": [{"site": "SITE-1", "new_site": "Villa 99"}]}})
		self.assertFalse(chat_form._add_sites(frappe._dict(name="R"), state, ignored))


class TestConversation(DPRBotTestCase):
	"""Whole conversations on a test project without BOQ items: the work is kept as text."""

	def setUp(self):
		super().setUp()
		self.answers, self.sent, self.heard, self.listened = [], [], [], []
		from construction_management.raven_integrations.project_channel import get_channel_for_project

		frappe.db.delete("Raven Message", {"channel_id": get_channel_for_project(self.project) or "", "message_type": "Text"})
		frappe.db.set_single_value(engine.SETTINGS, "chat_report", 1)
		for target, name, value in (
			(openrouter, "has_key", lambda: True),
			(openrouter, "complete", self._ai),
			(conversation.holidays, "day_off", lambda *_args: None),  # else the tests differ on the eve of a holiday
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def tearDown(self):
		super().tearDown()
		frappe.db.commit()

	def _ai(self, system, content, schema, name, **options):
		if name == "voice_note":
			self.listened.append(options["model"])
			return self.heard.pop(0)
		self.sent.append(json.loads(content))
		answer = self.answers.pop(0)
		if isinstance(answer, Exception):
			raise answer
		return answer

	def _run_jobs(self):
		"""The background jobs of the bot, as the workers would run them. Returns how many there were."""
		jobs = {
			"conversation.start_with": conversation.start_with, "conversation.read_messages": conversation.read_messages,
			"chat.reply": chat.reply, "voice.hear": voice.hear,
		}  # fmt: skip
		calls, count = list(frappe.enqueue.call_args_list), 0
		frappe.enqueue.reset_mock()
		for call in calls:
			job = next((fn for end, fn in jobs.items() if call.args and call.args[0].endswith(end)), None)
			if job:
				job(**{k: v for k, v in call.kwargs.items() if k in ("report", "user", "message")})
				frappe.set_user("Administrator")
				count += 1
		return count

	def _ask(self):
		report = super()._ask()
		self._run_jobs()
		return report

	def _channel(self, user=None):
		return engine.get_bot(engine.get_settings()).create_direct_message_channel(user or self.engineer)

	def _talk(self, user=None):
		"""Where this person talks about the report: its thread, else the main chat."""
		user = user or self.engineer
		now = conversation.current_report(user) or self._report()
		return now and conversation.thread_of(now.name, user) or self._channel(user)

	def _write(self, text, draft=None, intent="report", user=None, group=False, main=False, **values):
		"""One message to the bot (or in the project group), and what the AI makes of it."""
		if draft is not None:
			self.answers.append(draft if isinstance(draft, Exception) else {"intent": intent, "draft": draft})
		user = user or self.engineer
		channel = self._report().channel_id if group else self._channel(user) if main else self._talk(user)
		frappe.set_user(user)
		frappe.enqueue.reset_mock()
		frappe.get_doc(
			{"doctype": "Raven Message", "channel_id": channel, "text": f"<p>{text}</p>", "message_type": "Text", **values}
		).insert(ignore_permissions=True)
		frappe.set_user("Administrator")
		frappe.db.commit()
		return self._run_jobs()

	def _said(self, user=None):
		return [m.text for m in self._bot_messages(self._talk(user))]

	def _last(self):
		return self._said()[-1]

	def _group(self):
		return [m.text for m in self._bot_messages(self._report().channel_id)]

	def _filled(self, **values):
		return _draft(work=[_work(quantity=85, unit="sqm")], **{**COMPLETE, **values})

	def test_from_the_first_question_to_the_sent_report(self):
		report = self._ask()
		self.assertIn("What work was done today", self._last())
		self.assertEqual(len(self._group()), 1)
		self.assertIn("/dpr-chat", self._group()[0])  # tagged, with the way to the bot's chat
		self.assertIn(self.engineer, self._group()[0])
		self.assertTrue(self._write("G-75 membrane - 5 ppl", _draft(work=[_work(worker_count=5)])))
		self.assertIn("G-75 membrane: how much was completed today", self._last())
		self._write("85 sqm, all present, 7 to 5. tomorrow G-79 wet area 6 ppl", self._filled(site_in="07:00", site_out="17:00"))
		self.assertIn("G-75 membrane: 85", self._last())
		self.assertIn("Is this correct", self._last())
		self.assertEqual(self._report().status, "Pending")
		self._write("ok")  # no AI answer is prepared: agreeing needs none
		report = self._report()
		self.assertEqual((report.status, report.submitted_by), ("Submitted", self.engineer))
		self.assertIn("85", report.work_done)
		self.assertEqual(report.plan_for_tomorrow, "G-79 wet area, 6 people")
		said, group = self._said(), self._group()
		self.assertNotIn("site-report", "".join([group[0], *said[:-1]]))  # no link while it is being filled
		for text in (said[-1], group[-1], conversation.card(report)):  # the thread, the group and the card
			self.assertIn("The DPR is filled", text)
			self.assertIn(f"/site-report/{report.name}", text)
		self.assertEqual(len(group), 2)
		self.assertIn("G-75 membrane: 85", self._group()[1])  # only the result goes back to the group

	def test_a_correction_is_not_an_agreement(self):
		self._ask()
		said = {"site_in": "07:00", "site_out": "17:00"}
		self._write("85 sqm 7 to 5, 6 tomorrow", self._filled(**said))
		self._write("ok but it is 90", _draft(**{**self._filled(**said), "work": [_work(quantity=90, unit="sqm")]}), intent="confirm")
		self.assertEqual(self._report().status, "Pending")
		self.assertIn("G-75 membrane: 90", self._last())

	def test_the_group_is_read_and_answered_in_the_bots_chat(self):
		self._ask()
		self.assertTrue(self._write("G-75 membrane", _draft(work=[_work()]), group=True))
		self.assertIn("G-75 membrane: how much was completed today", self._last())
		count = len(self._said())
		self.assertTrue(self._write("Altaf please call me", _draft(), intent="other", group=True))
		self.assertFalse(self._write("G-75 done", user=self.outsider, group=True))
		self.assertFalse(self._write("AI stock 1188", group=True))
		self.assertEqual((len(self._said()), len(self._group())), (count, 1))

	def test_something_else_in_the_chat_comes_back_to_the_question(self):
		self._ask()
		self._write("how is the weather", _draft(), intent="other")
		self.assertIn("found nothing for the report", self._last())
		self.assertIn("What work was done today", self._last())

	def test_every_project_has_its_own_thread(self):
		first = self._ask()
		other = engine.new_report(self.idle_project, DAY, first.channel_id, None, [self.engineer])
		conversation.start(other, [self.engineer])
		self._run_jobs()
		mine, second = (conversation.thread_of(r.name, self.engineer) for r in (first, other))
		self.assertTrue(mine and second and mine != second)
		self.assertIn(self.idle_project, self._bot_messages(second)[-1].text)
		# both are answered at the same time, each in its own place
		for thread, name, amount in ((second, other.name, 40), (mine, first.name, 85)):
			with patch.object(self, "_talk", return_value=thread):
				self._write(f"G-75 membrane {amount} sqm", _draft(work=[_work(quantity=amount, unit="sqm")]))
				self.assertIn(f"G-75 membrane, {amount}", self._last())
			state = conversation.read_state(frappe.get_doc(engine.REPORT, name))
			self.assertEqual(state.draft["work"][0]["quantity"], amount)
		count = len(self._bot_messages(second))
		self._write(f"i want to fill the dpr of {self.idle_project}", main=True)  # opens that thread, asks nothing twice
		self.assertIn(second, self._bot_messages(self._channel())[-1].text)
		self.assertEqual(len(self._bot_messages(second)), count)
		self.assertIsNotNone(conversation.current_report(self.engineer))
		# in the main chat it must be clear which one is meant
		self._write("all present", main=True)
		self.assertIn("Which project", self._bot_messages(self._channel())[-1].text)
		self._write("cancel", main=True)
		members = frappe.get_all("Raven Channel Member", {"channel_id": mine}, pluck="user_id")
		self.assertEqual(set(members), {self.engineer, engine.get_bot(engine.get_settings()).raven_user})

	def test_another_date(self):
		self._ask()
		old = getdate(add_days(DAY, -2))
		with patch.object(chat, "_likely_projects", return_value=[self.project]), patch.object(chat, "my_projects", return_value=[self.project]):
			self._write("Fill another date", main=True)
			self.assertIn("Which date for", self._bot_messages(self._channel())[-1].text)
			frappe.set_user(self.engineer)
			offered = [b["text"] for b in chat.chat_questions(self._channel())]
			frappe.set_user("Administrator")
			self.assertIn(old.strftime("%a %d-%m-%Y"), offered)
			self.assertEqual(len(offered), api.EDIT_DAYS + 2)
			self._write("sometime", main=True)
			self.assertIn("did not understand that date", self._bot_messages(self._channel())[-1].text)
			self._write(old.strftime("%a %d-%m-%Y"), main=True)
		report = frappe.get_doc(engine.REPORT, {"project": self.project, "report_date": old})
		thread = conversation.thread_of(report.name, self.engineer)
		words = conversation.formatdate(old, "d MMMM")
		self.assertIn(f"What work was done on {words}?", self._bot_messages(thread)[-1].text)
		with patch.object(self, "_talk", return_value=thread):
			said = {"site_in": "07:00", "site_out": "17:00", "tomorrow_plan": None, "tomorrow_workers": None, "present_count": 8}
			self._write("85 sqm all 8 present 7 to 5", self._filled(**said))
			self.assertIn("Is this correct", self._last())  # the day after is over: no plan is asked
			self.assertNotIn("Plan for tomorrow", self._last())
		# work of that day written in today's thread goes to that day's report
		today_thread = conversation.thread_of(self._report().name, self.engineer)
		self.answers.append({"intent": "other", "draft": _draft()})
		with patch.object(self, "_talk", return_value=today_thread):
			self._write(f"on {words} G-75 membrane 90 sqm", {**self._filled(**said), "work": [_work(quantity=90, unit="sqm")]})
			self.assertIn("Continue in the thread", self._last())
		self.assertIn("G-75 membrane, 90", self._bot_messages(thread)[-1].text)
		self.assertEqual(conversation.read_state(self._report()).draft["work"], [])

	def test_the_card_in_the_main_chat(self):
		report = self._ask()
		thread = conversation.thread_of(report.name, self.engineer)
		card = lambda: frappe.db.get_value("Raven Message", thread, ["text", "is_edited", "channel_id"], as_dict=True)  # noqa: E731
		self.assertIn("not sent yet", card().text)
		self.assertEqual(card().channel_id, self._channel())
		self._write("85 sqm, 7 to 5, 6 tomorrow", self._filled(site_in="07:00", site_out="17:00"), main=True)  # only one report is open
		self.assertIn("Is this correct", self._last())
		self.assertIn("Continue in the thread", self._bot_messages(self._channel())[-1].text)
		self._write("ok")
		chat_status.refresh(report.name)
		self.assertIn("Sent by", card().text)
		self.assertFalse(card().is_edited)
		frappe.set_user(self.engineer)
		self.assertNotIn("Fill today's DPR", [b["text"] for b in chat.chat_questions(thread)])
		self.assertIsNone(chat.chat_form(self._channel()))
		frappe.set_user("Administrator")
		self._write("", message_type="Image", file="/private/files/late.jpg")
		self.assertIn("already sent", self._last())
		frappe.db.delete("AI Employee Question", {"reference_name": report.name})
		frappe.db.delete("AI Employee Activity", {"reference_name": report.name})
		frappe.delete_doc(engine.REPORT, report.name, ignore_permissions=True)
		self.assertIn("report deleted", card().text)
		self.assertIsNone(conversation.report_in(thread))
		frappe.delete_doc("Raven Channel", thread, force=True, ignore_permissions=True)
		frappe.db.delete("Raven Message", {"name": thread})

	def test_a_message_starts_the_report_without_a_question(self):
		with patch.object(chat, "my_projects", return_value=[self.project]):
			self._write("hello")
			self.assertIsNone(self._report())
			self._write("G-75 membrane 85 sqm done", _draft(work=[_work(quantity=85, unit="sqm")]))
		self.assertIn("G-75 membrane, 85", self._last())
		self.assertEqual(self._group(), [])

	def test_a_photo_in_the_chat_belongs_to_the_report(self):
		self._ask()
		count = len(self._said())
		self._write("", message_type="Image", file="/private/files/chat-photo.jpg")
		report = self._report()
		self.assertEqual(conversation._photo_messages(report), ["/private/files/chat-photo.jpg"])
		self.assertEqual(len(self._said()), count)

	def _speak(self, *heard, draft=None, intent="report", user=None, **values):
		"""A voice note as Raven sends it: first the message, then its file. ``heard``: what each model hears."""
		self.heard += [{"speech": bool(text), "text": text} for text in heard]
		if draft is not None:
			self.answers.append({"intent": intent, "draft": draft})
		user = user or self.engineer
		frappe.set_user(user)
		frappe.enqueue.reset_mock()
		doc = frappe.get_doc(
			{"doctype": "Raven Message", "channel_id": self._talk(user), "message_type": "File", "content": "voice-note.wav", **values}
		).insert(ignore_permissions=True)
		self.assertFalse(frappe.enqueue.call_args_list and self._run_jobs())
		frappe.set_user(user)
		file = frappe.get_doc(
			{"doctype": "File", "file_name": "voice-note.wav", "content": b"RIFF\xff\xfe" + doc.name.encode(), "is_private": 1,
			"attached_to_doctype": "Raven Message", "attached_to_name": doc.name, "attached_to_field": "file"}
		).insert(ignore_permissions=True)  # fmt: skip
		self.addCleanup(frappe.db.commit)
		self.addCleanup(frappe.delete_doc, "File", file.name, force=True, ignore_permissions=True, ignore_missing=True)
		doc.reload()
		doc.file = file.file_url
		doc.save(ignore_permissions=True)
		frappe.set_user("Administrator")
		frappe.db.commit()
		self._run_jobs()
		return doc.reload()

	def test_a_voice_note_is_read_like_a_typed_message(self):
		self._ask()
		text = "G-75 membrane 85 sqm done, 5 men"
		doc = self._speak(text, text, draft=_draft(work=[_work(quantity=85, unit="sqm", worker_count=5)]))
		self.assertEqual((doc.content, doc.is_edited), (text, 0))
		self.assertEqual(self.listened, [voice.SPEECH_MODEL, voice.DEFAULT_MODEL])
		self.assertEqual(self.sent[-1]["messages"][-1]["text"], text)
		self.assertIn("G-75 membrane, 85", self._last())
		self.assertFalse([m for m in self._said() if "I was not sure" in m])
		self._write("all present, 7 to 5, tomorrow 6 ppl", self._filled(site_in="07:00", site_out="17:00"))
		self._speak("Ok.", "Ok.")  # agreeing works by voice as well
		self.assertEqual(self._report().status, "Submitted")

	def test_silence_is_never_a_report(self):
		self._ask()
		doc = self._speak("")  # the better model, which invents words, is not even asked
		self.assertEqual(len(self.listened), 1)
		self.assertFalse(doc.text)
		self.assertIn("could not hear any words", self._last())
		self.assertEqual(conversation.read_state(self._report()).messages, [])

	def test_a_silent_recording_is_not_sent_to_the_ai(self):
		def sound(level):
			file = io.BytesIO()
			with wave.open(file, "wb") as out:
				out.setnchannels(1)
				out.setsampwidth(2)
				out.setframerate(16000)
				out.writeframes(array.array("h", [level, -level] * 800).tobytes())
			return file.getvalue()

		self.assertEqual(voice.write_down(sound(5), "wav", self.engineer), ("", set()))
		self.assertEqual(self.listened, [])
		self.assertFalse(voice._is_silent(sound(2000)))
		self.assertFalse(voice._is_silent(b"not a recording"))

	def test_unsure_numbers_are_shown_to_the_engineer(self):
		self._ask()
		self._speak("primer 7 sqm", "primer 60 sqm", draft=_draft(work=[_work(quantity=60, unit="sqm")]))
		self.assertTrue([m for m in self._said() if "I was not sure" in m and "<strong>60</strong>" in m])

	def test_voice_notes_only_where_switched_on(self):
		self._ask()
		channel = self._talk()
		frappe.set_user(self.engineer)
		self.assertTrue(voice.can_record(channel))
		self.assertFalse(voice.can_record(self._report().channel_id))
		frappe.set_user(self.outsider)
		self.assertFalse(voice.can_record(channel))
		frappe.set_user("Administrator")
		frappe.db.set_single_value(engine.SETTINGS, "voice_notes", 0)
		self.addCleanup(frappe.db.set_single_value, engine.SETTINGS, "voice_notes", 1)
		self._speak()
		self.assertEqual(self.listened, [])

	def test_a_photo_as_raven_uploads_it_and_words_with_it(self):
		self._ask()
		for number, caption in ((1, None), (2, "G-75 membrane 85 sqm done")):
			frappe.set_user(self.engineer)
			frappe.enqueue.reset_mock()
			doc = frappe.get_doc(
				{"doctype": "Raven Message", "channel_id": self._talk(), "message_type": "File", "text": caption,
				"content": None if caption else "photo.jpg"}
			).insert(ignore_permissions=True)  # fmt: skip
			doc.reload()
			doc.update({"file": f"/private/files/photo-{number}.jpg", "message_type": "Image"})
			if caption:
				self.answers.append({"intent": "report", "draft": _draft(work=[_work(quantity=85, unit="sqm")])})
			doc.save(ignore_permissions=True)
			frappe.set_user("Administrator")
			frappe.db.commit()
			self.assertEqual(self._run_jobs(), 1)
		self.assertEqual(len(conversation._photo_messages(self._report())), 2)
		self.assertIn("G-75 membrane, 85", self._last())
		self.assertEqual([m["text"] for m in self.sent[-1]["messages"]], ["G-75 membrane 85 sqm done"])

	def test_an_admin_fills_it_in_the_chat_and_can_leave(self):
		admin = _user("dpr-chat-admin@example.com", "Dpr Chat Admin")  # not a real one: that person may have a report open
		frappe.get_doc("User", admin).add_roles("System Manager", *list(api.MANAGER_ROLES)[:1])
		self.addCleanup(frappe.cache.delete_value, chat._state_key(admin))
		self._write(f"hii i want to fill the dpr {self.project}", user=admin)
		self.assertIn("What work was done today", self._said(admin)[-1])
		self.assertIn("change project", self._said(admin)[-1])
		self.assertNotIn("site-report", self._said(admin)[-1])
		self._write("stop", user=admin)
		self.assertIn("I closed this report", self._said(admin)[-1])
		self.assertIsNone(conversation.current_report(admin))
		self._write(f"fill {self.project}", user=admin)
		self._write("85 sqm, 7 to 5, 6 tomorrow", self._filled(site_in="07:00", site_out="17:00"), user=admin)
		self._write("ok", user=admin)
		self.assertEqual((self._report().status, self._report().submitted_by), ("Submitted", admin))

	def _settled(self, text, *settled, draft=None, intent="report", **values):
		self.answers.append({"intent": intent, "draft": draft or _draft(), "settled": " ".join(f"{q}:{h}" for q, h in settled)})
		self._write(text, **values)

	def _until_tomorrow(self, **values):
		self._ask()
		draft = self._filled(site_in="07:00", site_out="17:00", tomorrow_plan=None, tomorrow_workers=None, nothing_needed=False, no_problems=False)
		self._write("85 sqm all present 7 to 5, no material", {**draft, **values})
		return {**draft, **values}

	def test_no_plan_for_tomorrow_is_an_answer(self):
		draft = self._until_tomorrow()
		self.assertIn("What is planned for tomorrow", self._last())
		self._settled("no plan for tomorrow", ("Q1", "none"), draft=draft, intent="other")
		self.assertIn("Is any material needed", self._last())
		self._write("No material needed, no problem")  # a button: no AI answer is prepared
		self.assertIn("Tomorrow: No work planned", self._last())
		self.assertIn("Is this correct", self._last())

	def test_what_was_answered_is_not_asked_again(self):
		draft = self._until_tomorrow()
		self._write("2 people", {**draft, "tomorrow_workers": 2})
		self.assertIn("2 people for tomorrow. What work is planned", self._last())
		self.assertNotIn("Sorry", self._last())
		self._settled("no need of this", ("Q1", "skip"), draft={**draft, "tomorrow_workers": 2})
		self.assertIn("Is any material needed", self._last())

	def test_skip_but_not_what_the_erp_needs(self):
		self._ask()
		self._write("skip")
		self.assertIn("cannot be sent without this", self._last())
		self.assertIn("What work was done today", self._last())
		self._write("85 sqm all present 7 to 5", self._filled(site_in="07:00", site_out="17:00", tomorrow_plan=None, no_material_used=False))
		self._write("Skip")
		self.assertIn("tomorrow", self._last())
		self._write("skip it")
		self.assertIn("Still missing", self._last())
		self.assertIn("Material used", self._last())

	def test_everything_in_one_format(self):
		self._ask()
		frappe.set_user(self.engineer)
		button = chat.chat_questions(self._talk())[0]
		frappe.set_user("Administrator")
		self.assertEqual(button["text"], "One format")
		for label in ("FIRST WORK", "Quantity and unit: ", "Who was absent: ", "Plan for tomorrow", "Problems and who must act: ", "Inspection or sign-off: "):
			self.assertIn(label, button["fill"])
		self._write("send me the format")  # typed: as a message to copy, without the AI
		self.assertIn("Copy this, fill it in", self._last())
		self.assertIn("SECOND WORK", self._last())
		self._write("Quantity and unit: 85 sqm</p><p>Site time: 7 to 5", self._filled(site_in="07:00", site_out="17:00", tomorrow_plan=None, tomorrow_workers=None, nothing_needed=False))
		self.assertEqual(self.sent[-1]["messages"][-1]["text"], "Quantity and unit: 85 sqm\nSite time: 7 to 5")
		self.assertIn("planned for tomorrow", self._last())  # only what was left blank
		frappe.set_user(self.engineer)
		rest = chat.chat_questions(self._talk())[-1]["fill"]
		frappe.set_user("Administrator")
		self.assertIn("Material needed and date", rest)
		self.assertNotIn("FIRST WORK", rest)
		self._write("Material needed: no", self._filled(site_in="07:00", site_out="17:00", tomorrow_plan=None, tomorrow_workers=None, nothing_needed=False, no_problems=False, material_needed="No"))
		draft = conversation.read_state(self._report()).draft
		self.assertEqual((draft["material_needed"], draft["nothing_needed"], draft["no_problems"]), (None, True, False))
		self.assertNotIn("One format", conversation_buttons(self))

	def test_tomorrow_is_asked_once(self):
		draft = self._until_tomorrow()
		self._write("will see", draft)  # nothing understood
		self.assertNotIn("planned for tomorrow", self._last())
		self.assertIn("Is any material needed", self._last())
		self.assertEqual(conversation.read_state(self._report()).draft["tomorrow_plan"], "will see")

	def test_people_for_tomorrow_are_not_put_on_the_work_of_today(self):
		draft = self._until_tomorrow()
		self._write("block 1 4 ppl", {**draft, "work": [_work(quantity=85, unit="sqm", worker_count=4)]})
		now = conversation.read_state(self._report()).draft
		self.assertEqual((now["work"][0]["worker_count"], now["tomorrow_workers"], now["tomorrow_plan"]), (None, 4, "block 1"))

	def test_figures_of_another_day_are_not_copied(self):
		self._ask()
		self._write("same as yesterday", _draft())
		self.assertIn("I cannot copy the figures of another day", self._last())
		self.assertNotIn("Sorry", self._last())

	def test_no_plan_buttons(self):
		self._until_tomorrow()
		self.assertIn("No plan yet", conversation_buttons(self))
		self._write("No plan yet")
		self.assertIn("Is any material needed", self._last())
		self._write("No material needed, no problem")
		self.assertIn("Tomorrow: No plan yet", self._last())
		self.assertNotIn("People needed tomorrow", self._last())

	def test_a_holiday_tomorrow_is_named_and_offered(self):
		with patch.object(conversation.holidays, "day_off", return_value="New Year"):
			self._until_tomorrow()
			self.assertIn("is a day off (New Year). Will you work?", self._last())
			self.assertIn("Holiday, no work", conversation_buttons(self))
			self._write("Holiday, no work")
			self._write("No material needed, no problem")
			self.assertIn("Tomorrow: Holiday, no work", self._last())

	def test_a_day_without_work_by_buttons(self):
		self._ask()
		self.assertIn("No work today", conversation_buttons(self))
		self._write("No work today")
		self.assertIn("Why was there no work today", self._last())
		self._write("Rain or bad weather")
		self.assertRegex(self._last(), "Did (they|your people) come to the site today")
		self.assertEqual(conversation_buttons(self)[:2], ["Nobody came", "Everyone came"])
		self._write("skip")
		self.assertIn("cannot be sent without this", self._last())
		self._write("Nobody came")
		self.assertIn("planned for tomorrow", self._last())
		self._write("No plan yet")
		self._write("No material needed, no problem")
		for text in ("No work today: Rain or bad weather", "Nobody came to the site"):
			self.assertIn(text, self._last())
		self.assertNotIn("Still missing", self._last())
		self._write("ok")
		report = self._report()
		self.assertEqual((report.status, report.labour_worked, report.subcontractor_workers), ("Submitted", 0, 0))
		self.assertEqual(report.work_done, "No work today: Rain or bad weather")
		self.assertFalse([c.check for c in report.checks if c.needs_answer])
		self.assertIn("No work today: Rain", approvals.approver_message(report, approvals.ATTENDANCE))

	def test_a_holiday_needs_no_material_question(self):
		self._ask()
		self._write("today holiday, nobody came", _draft(no_work_reason="holiday", present_count=0))
		self.assertIn("planned for tomorrow", self._last())
		self._write("No plan yet")
		self.assertIn("Is this correct", self._last())

	def test_what_is_written_after_sending_reaches_the_approver(self):
		self._ask()
		self._write("85 sqm all present 7 to 5, 6 tomorrow", self._filled(site_in="07:00", site_out="17:00", notes="Flood test passed"))
		self.assertIn("Notes: Flood test passed", self._last())
		self._write("ok")
		self.assertIn("Flood test passed", self._report().remarks)
		with patch.object(approvals, "approvers", return_value=["Administrator"]), patch.object(conversation, "_dm") as told:
			self._write("sorry i forgot, also 20 sqm primer in villa 3")  # also while the bot has a question open
		self.assertEqual(told.call_count, 1)
		self.assertIn("20 sqm primer", told.call_args.args[1])
		self.assertIn("I passed your message to", self._last())
		self.assertEqual(self._report().status, "Submitted")

	def test_changing_the_project_in_the_middle(self):
		self._ask()
		self._settled("i want to switch the project", intent="switch")
		self.assertIn("is kept, nothing is sent", self._last())
		self.assertIn("Which project", self._last())
		self.assertIsNone(conversation.current_report(self.engineer))
		with patch.object(chat, "_check_project"):
			self._write(self.idle_project)
		first = conversation.thread_of(self._report().name, self.engineer)
		self.assertIn("Continue in the thread", self._bot_messages(first)[-1].text)
		self.assertIn(self.idle_project, self._last())
		self.assertIn("What work was done today", self._last())
		self.assertEqual(conversation.current_report(self.engineer).project, self.idle_project)

	def test_two_messages_at_the_same_moment(self):
		calls = []

		def write():
			calls.append(1)
			if len(calls) < 3:
				raise frappe.QueryDeadlockError
			return "sent"

		self.assertEqual(conversation.in_own_transaction(write), "sent")
		self.assertEqual(conversation.unit_of("area square meters"), "M2")

	def test_dates_as_people_write_them(self):
		with patch.object(chat, "now_datetime", return_value=frappe.utils.get_datetime("2027-01-02 19:00:00")):  # a Saturday
			for text, day in (
				("fill dpr 28 dec", "2026-12-28"), ("Dec 28th", "2026-12-28"), ("1 january 2027", "2027-01-01"), ("28-12-2026", "2026-12-28"),
				("thursday", "2026-12-31"), ("day before yesterday", "2026-12-31"), ("yesterday", "2027-01-01"),
			):  # fmt: skip
				self.assertEqual(str(chat.read(text).day), day, text)
			for text in ("85 sqm, 4 people", "31 feb", "marble 2 pcs", "2 marble slabs", "5 decks", "may I send 5 photos"):
				self.assertIsNone(chat.read(text).day, text)
		self.assertTrue(chat.read("change the date").another_day)
		self.assertEqual(conversation.for_day("used today? planned for tomorrow", "2020-12-31"), "used on 31 December? planned for 1 January")
		self.assertEqual(conversation.for_day("used today?", today()), "used today?")

	def test_a_greeting_is_not_a_project(self):
		for text in ("hii i want to fill the dpr", "Hello, fill the dpr", "fill the dpr"):
			self.assertEqual((chat.read(text).topic, chat.read(text).left), ("fill", ""))
		self.assertEqual([chat.read(t).topic for t in ("hii", "hello")], ["help", "help"])

	def _tick_list(self, user=None):
		frappe.set_user(user or self.engineer)
		form = chat.chat_form(self._talk())
		frappe.set_user("Administrator")
		return form

	def _send_ticks(self, picks, asking, user=None):
		channel = self._talk()
		frappe.set_user(user or self.engineer)
		frappe.enqueue.reset_mock()
		try:
			chat.send_chat_form(channel, self._report().name, asking, json.dumps(picks))
		finally:
			frappe.set_user("Administrator")
		self.assertEqual(self._run_jobs(), 0)  # what was ticked is not read by the AI

	def test_ticking_and_typing_fill_the_same_report(self):
		self._ask()
		self.assertIsNone(self._tick_list())  # no BOQ items in this project: the work is typed
		self._write("G-75 membrane 85 sqm, 7 to 5", _draft(work=[_work(quantity=85, unit="sqm")], site_in="07:00", site_out="17:00"))
		form = self._tick_list()
		self.assertEqual((form["asking"], [s["key"] for s in form["sections"]][0]), ("people", "absent"))
		self.assertIn(self.worker, [o["value"] for o in form["sections"][0]["options"]])
		self._send_ticks({"absent": {self.worker: [{}]}}, "people")
		state = conversation.read_state(self._report())
		self.assertEqual((state.draft["absent"], state.asking), ([self.worker], "material"))
		self.assertEqual(state.draft["work"][0]["quantity"], 85)
		mine = frappe.get_all("Raven Message", {"channel_id": self._talk(), "owner": self.engineer}, pluck="text", order_by="creation desc")
		self.assertIn("Absent: ", mine[0])  # shown as the engineer's own message
		self.assertEqual(len(self.sent), 1)

	def test_an_old_list_and_other_people_are_refused(self):
		self._ask()
		with self.assertRaisesRegex(frappe.ValidationError, "another question"):
			self._send_ticks({}, "people")
		with self.assertRaises(frappe.PermissionError):
			self._send_ticks({}, "work", user=self.outsider)
		self.assertIsNone(self._tick_list(user=self.outsider))

	def test_the_link_in_the_group_opens_the_own_chat(self):
		self._ask()
		workspace = frappe.db.get_value("Raven Channel", self._report().channel_id, "workspace")
		self.assertEqual(conversation.chat_path(self.engineer), f"/raven/{workspace}/{self._channel()}")
		thread = conversation.thread_of(self._report().name, self.engineer)
		self.assertEqual(conversation.chat_path(self.engineer, self._report().name), f"/raven/{workspace}/{self._channel()}/thread/{thread}")
		self.assertNotIn("thread", conversation.chat_path(self.outsider, self._report().name))
		self.assertEqual(conversation.chat_path("nobody@example.com"), "/raven")

	def test_answers_to_offer(self):
		self._ask()
		frappe.set_user(self.engineer)
		self.assertEqual([b["text"] for b in chat.chat_questions(self._talk())], ["One format", "No work today"])
		frappe.set_user("Administrator")
		self._write("85 sqm 7 to 5, 6 tomorrow", self._filled(site_in="07:00", site_out="17:00"))
		frappe.set_user(self.engineer)
		self.assertEqual([b["text"] for b in chat.chat_questions(self._talk())], ["ok"])

	def test_a_failure_is_told_once_and_read_later(self):
		self._ask()
		self._write("G-75 membrane", openrouter.AIError("OpenRouter 503"))
		self.assertIn("could not read", self._last())
		count = len(self._said())
		self._write("85 sqm", openrouter.AIError("OpenRouter 503"))
		self.assertEqual(len(self._said()), count)
		frappe.enqueue.reset_mock()
		conversation.retry_unread()
		self.assertTrue(any(c.kwargs.get("report") == self._report().name for c in frappe.enqueue.call_args_list))
		self.answers.append({"intent": "report", "draft": _draft(work=[_work(quantity=85)])})
		conversation.read_messages(self._report().name, self.engineer)
		self.assertEqual([m["text"] for m in self.sent[-1]["messages"] if m["new"]], ["G-75 membrane", "85 sqm"])

	def test_reminder_repeats_the_question(self):
		self._ask()
		self._tick("18:35")
		self.assertIn("What work was done today", self._last())
		self.assertIn("/dpr-chat", self._group()[-1])
		self.assertNotIn("site-report", self._last() + self._group()[-1])

	def test_no_money_goes_to_the_ai(self):
		self._ask()
		self._write("hello", _draft(), intent="other")
		self.assertEqual(
			set(self.sent[-1]), {"report_date", "people", "places", "boq", "materials", "draft", "last_question", "open_questions", "messages"}
		)
		self.assertNotRegex(json.dumps(self.sent[-1]).lower(), r"salary|rate_|per_day|valuation")

	def test_absent_and_who_was_not_found(self):
		self._ask()
		draft = self._filled(nobody_absent=False, absent=["E1"], absent_not_in_list=["Emile"], site_in="07:00", site_out="17:00")
		self._write("85 sqm 7 to 5. 6 tomorrow. worker and Emile absent", draft)
		self._write("ok")
		report = self._report()
		self.assertEqual(report.status, "Submitted")
		self.assertEqual([w.status for w in report.workers if w.employee == self.worker], ["Absent"] if self.sent[-1]["people"]["E1"].startswith("DPR Worker") else ["Present"])
		self.assertIn("Emile", report.remarks)


class TestChatMakesDPRs(IntegrationTestCase):
	"""A project with a BOQ item (in Nos), two sites and stock. Nothing is committed."""

	setUp = boq_tests.TestMultipleDPRsPerDay.setUp
	_new = boq_tests.TestMultipleDPRsPerDay._new

	def _send(self, draft):
		report = engine.new_report(self.project, today(), None, None, [])
		lists = conversation._lists(report)
		with patch.object(conversation, "_photo_messages", return_value=[self.photo] if getattr(self, "photo", None) else []):
			text = conversation.summary(report, draft, lists)
			with patch.object(engine, "acknowledge"), patch.object(approvals, "notify"):
				api.send_from_chat(report.name, conversation.form_values(report, draft, lists))
		report.reload()
		return report, text

	def _work_here(self, **values):
		return _work(place="V-56", activity="roof", boq=self.boq_item, site=self.sites[0], unit="nos", **values)

	def test_a_draft_dpr_with_material_and_photo(self):
		file = frappe.get_doc(
			{"doctype": "File", "file_name": "chat-test.txt", "content": frappe.generate_hash(), "is_private": 1}
		).insert(ignore_permissions=True)
		self.photo = file.file_url
		draft = _draft(
			work=[self._work_here(quantity=85), _work(place="G-99", quantity=12)],
			materials=[_material(item=self.item, quantity=9, work_number=1)],
			present_count=8, site_in="07:00", site_out="17:00", tomorrow_plan="G-79", tomorrow_workers=6,
		)  # fmt: skip
		report, text = self._send(draft)
		self.assertIn("V-56 roof: 85", text)
		self.assertIn("G-99 membrane, 12: place, work or unit not matched", text)
		self.assertEqual((report.status, len(report.work_items), report.labour_worked), ("Submitted", 1, 8))
		self.assertIn("G-99", report.remarks)
		self.assertEqual([p.image for p in report.photos], [self.photo])
		dpr = frappe.get_doc(boq_tests.DPR, report.work_items[0].dpr)
		self.assertEqual((dpr.docstatus, dpr.area_covered, dpr.boq_item, dpr.project_sites), (0, 85, self.boq_item, self.sites[0]))
		self.assertEqual([(m.item_code, m.qty) for m in dpr.materials], [(self.item, 9)])

	def test_the_approver_checks_what_the_bot_matched(self):
		draft = _draft(
			work=[_work(place="V-56", activity="primer", site=self.sites[0], quantity=85, unit="nos", boq_options=[self.boq_item])],
			materials=[_material(name="glue", item_options=[self.item], quantity=2, work_number=1)],
			present_count=8, site_in="07:00", site_out="17:00",
		)  # fmt: skip
		report, text = self._send(draft)
		self.assertNotIn("Still missing:</p><ul><li>V-56", text)
		self.assertEqual((report.work_items[0].boq_item, report.work_items[0].suggested), (self.boq_item, 1))
		self.assertEqual((report.work_items[0].said, report.materials[0].said), ("V-56 primer 85 nos", "glue 2"))
		self.assertIn("check 2 match", approvals.approver_message(report, approvals.WORK))
		with self.assertRaisesRegex(frappe.ValidationError, "V-56 primer 85 nos"):
			api.approve_dpr(report.name)
		self.assertEqual(frappe.db.get_value(boq_tests.DPR, report.work_items[0].dpr, "docstatus"), 0)
		out = api.approve_dpr(report.name, matches_checked=1)
		self.assertEqual((out["dpr_status"], out["work_items"][0]["suggested"]), ("Approved", 0))

	def test_people_and_counted_stock_are_for_the_approver(self):
		draft = _draft(
			work=[self._work_here(quantity=85, worker_count=2)],
			materials=[_material(item=self.item, quantity=9, left_on_site=50, work_number=1)],
			present_count=8, site_in="07:00", site_out="17:00",
		)  # fmt: skip
		report, text = self._send(draft)
		self.assertIn("V-56 roof: 85 pieces, 2 people", text)
		self.assertEqual(report.work_items[0].people_said, 2)
		self.assertIn("People on this work: 2", frappe.db.get_value(boq_tests.DPR, report.work_items[0].dpr, "remarks"))
		material = report.materials[0]
		self.assertEqual((material.stock_counted, material.physical_stock), (1, 50))
		self.assertEqual(material.system_stock, 91)  # 100 in the ERP, 9 used today
		self.assertIn("counted 50, ERP 91", approvals.approver_message(report, approvals.WORK))
		self.assertNotIn("91", text)
		with patch.object(api, "sees_stock", return_value=False):
			seen = api._payload(report)
		self.assertIsNone(seen["materials"][0]["system_stock"])
		self.assertEqual({row["available_qty"] for row in seen["warehouse_items"]}, {None})
		self.assertEqual(api._payload(report)["materials"][0]["system_stock"], 91)
		self.assertEqual(conversation._lists(report).left_before[self.item], 100)  # the ERP's stock fills in what is left

	def test_a_new_site_gets_its_dpr(self):
		report = engine.new_report(self.project, today(), None, None, [])
		with patch.object(frappe.db, "commit"):  # nothing of this test stays
			first, again = api.add_site(report.name, "Villa no. 9901"), api.add_site(report.name, "V-9901")
			with self.assertRaisesRegex(frappe.ValidationError, "villa number"):
				api.add_site(report.name, "Villa")
		self.assertEqual((first["created"], again["created"], again["name"]), (True, False, first["name"]))
		self.assertEqual(frappe.db.get_value("Project Sites", first["name"], "project"), self.project)
		self.assertIn(first["name"], [s["name"] for s in conversation._lists(report).sites.values()])

	def test_present_people_are_the_employees_of_the_draft(self):
		names = frappe.get_all("Employee", filters={"status": "Active"}, pluck="name", limit=3)
		worker = lambda e, status="Present", **more: {"employee": e, "employee_name": e, "status": status, "shift": "Day", **more}  # noqa: E731
		report, _text = self._send(_draft(work=[self._work_here(quantity=20)], present_count=2, site_in="07:00", site_out="17:00", nobody_absent=True))
		report.set("workers", [worker(names[0], extra_hours=2), worker(names[1]), worker(names[2], "Absent")])
		approvals.sync_drafts(report)
		dpr = frappe.get_doc("Daily Progress Record", report.work_items[0].dpr)
		self.assertEqual([(e.employee, e.hours) for e in dpr.employees], [(names[0], 10), (names[1], 8)])
		self.assertEqual([e.employee for e in dpr.absent_employees], [names[2]])
		self.assertTrue(all(e.employee_name for e in dpr.employees))

	def test_hours_are_shared_between_the_dprs_of_a_day(self):
		line = lambda workers="", qty=5: frappe._dict(qty=qty, workers=workers)  # noqa: E731
		people = [frappe._dict(employee=e, status="Present", extra_hours=x) for e, x in (("A", 0), ("B", 2))]
		report = frappe._dict(workers=people, work_items=[line(), line("B"), line(qty=0)])
		self.assertEqual(approvals.dpr_employees(report, report.work_items[0]), [{"employee": "A", "hours": 8}, {"employee": "B", "hours": 5}])
		self.assertEqual(approvals.dpr_employees(report, report.work_items[1]), [{"employee": "B", "hours": 5}])
		people[1].status = "Absent"  # corrected by the attendance approver
		self.assertEqual([e["employee"] for e in approvals.dpr_employees(report, line("B\nC"))], ["C"])

	def test_a_day_without_a_quantity_keeps_the_reason(self):
		draft = _draft(work=[self._work_here(no_quantity_reason="rain")], present_count=4, site_in="07:00", site_out="17:00")
		report, _text = self._send(draft)
		self.assertEqual((report.status, report.work_items), ("Submitted", []))
		self.assertIn("rain", report.remarks)

	def test_the_form_still_needs_a_quantity(self):
		report = engine.new_report(self.project, today(), None, None, [])
		with self.assertRaisesRegex(frappe.ValidationError, "quantity"):
			api.submit_site_report(report.name, {"labour_worked": 4, "day_in": "07:00", "day_out": "17:00"})
