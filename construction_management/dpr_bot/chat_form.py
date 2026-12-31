# Copyright (c) 2026, Construction Management
# License: MIT

"""Tick instead of type: the bot's open question as a list with check boxes and number fields, in its chat.

``form`` describes the list, Raven draws it (BotForm.tsx), and ``send`` puts what was ticked in the same draft that
typed messages fill (conversation.py). What was ticked is also posted as a normal message of the engineer. No AI is
used: a tick is exact. In the material list the ERP's stock is shown, to work out what is left. That stays a sum, not a count,
until the engineer writes a figure.
"""

from __future__ import annotations

import json
import re
from html import escape

import frappe
from frappe import _
from frappe.utils import cint, flt, formatdate, getdate

from construction_management.dpr_bot import conversation, form_data

MAX_ROWS = 60  # ticked rows accepted at once
MAX_TEXT = 300
NEW_SITE = "+new"  # the choice below the villas


def _field(key: str, label: str, kind: str = "number", **more) -> dict:
	return {"key": key, "label": label, "type": kind, **more}


def _section(key: str, title: str, options: list[dict], fields=(), ticks: bool = True, **more) -> dict:
	"""``ticks``: choose with check boxes; else every row is shown with its fields."""
	return {"key": key, "title": title, "options": options, "fields": list(fields), "ticks": ticks, **more}


def _choice(value, label) -> dict:
	return {"value": value, "label": label}


def _short(label: str) -> str:
	label = " ".join((label or "").split())
	return label if len(label) <= 60 else label[:57].rstrip() + "…"


# ---------------------------------------------------------------- the list for the open question


def form(user: str) -> dict | None:
	"""The open question of this person's report as a list, or None when there is nothing to choose."""
	now = conversation.current_report(user)
	if not now:
		return None
	report = frappe.get_doc(conversation.REPORT, now.name)
	state = conversation.read_state(report)
	build = FORMS.get(state.asking)
	if not build or not state.html:
		return None
	title, sections = build(state.draft, _lists(report, state))
	sections = [s for s in sections if s["options"]]
	if not sections:
		return None
	return _dated({"report": report.name, "asking": state.asking, "title": title, "sections": sections}, state.day)


def _lists(report, state) -> frappe._dict:
	lists = conversation._lists(report)
	lists.asked = {key for key, _question in state.points or []}
	return lists


def _dated(part, day):
	"""The words of the list for the report's own day."""
	if isinstance(part, dict):
		return {k: conversation.for_day(v, day) if k in ("title", "label", "empty") and v else _dated(v, day) for k, v in part.items()}
	return [_dated(p, day) for p in part] if isinstance(part, list) else part


def _places(lists) -> list[dict]:
	return [_choice(s["name"], s["label"]) for s in lists.sites.values()]


def _site_fields(places: list[dict], name: str | None = None) -> list[dict]:
	"""The villa, or a new one with its name, as in Bulk DPR Entry."""
	return [
		_field("site", _("Villa or area"), "select", options=[_choice(NEW_SITE, _("+ New site")), *places]),
		_field("new_site", _("Name of the new site"), "text", optional=True, when={"key": "site", "value": NEW_SITE}, **({"default": name} if name else {})),
	]


def _work_form(draft, lists) -> tuple:
	works = draft["work"]
	if works:
		several, rows = len(works) > 1, []
		for number, w in enumerate(works, 1):
			fields = []
			if lists.sites and not w["site"]:
				likely = [p for p in _places(lists) if p["value"] in w["site_options"]]
				rest = [p for p in _places(lists) if p not in likely]
				fields += _site_fields(likely + rest, w["place"])
			if not w["no_quantity_reason"] and not (w["quantity"] and w["done_today"]):
				fields.append(_field("quantity", _("Completed today"), unit=_unit_of_work(w, lists)))
			if several and not conversation._people_on(w) and (fields or conversation._rostered(lists)):
				fields.append(_field("people", _("People"), whole=True))
			if fields:
				rows.append({**_choice(str(number), conversation._name(w)), "fields": fields})
		if rows:
			return _("Fill in what is missing"), [_section("missing", "", rows, ticks=False)]
	order = {b: i for i, b in enumerate(lists.done_before.get(None, []))}
	boq = sorted(lists.boq.values(), key=lambda b: order.get(b["boq_item"], len(order)))
	fields = [
		*_site_fields(_places(lists)),
		_field("layer", _("Layer or activity, e.g. primer"), "text", optional=True),
		_field("quantity", _("Completed today")),
		_field("people", _("People"), whole=True),
	]
	options = [{**_choice(b["boq_item"], b["label"]), "unit": conversation._shown(b["unit"])} for b in boq]
	return _("What work was done today?"), [
		_section("work", _("Tick every work of today"), options, fields, repeat=_("Another place or layer"))
	]


def _unit_of_work(w, lists) -> str:
	item = next((b for b in lists.boq.values() if b["boq_item"] == w["boq"]), None)
	return conversation._shown(item["unit"] if item else w["unit"])


def _people_form(draft, lists) -> tuple:
	"""Who was absent, and the site's start and end, already chosen."""
	asked = lists.get("asked") or {"absent"}
	names = _absent_sections(lists) if asked & {"absent", "came"} else []
	if "came" in asked and not names:
		return "", []  # without a roster: the buttons yes and no
	usual = lists.get("usual_time") or [None, None]
	start, end = draft["site_in"] or usual[0], draft["site_out"] or (None if "once:out" in asked else usual[1])
	fields = [_field("start", _("Start"), "time", default=start), _field("end", _("End"), "time", default=end)]
	time = _section("time", "", [_choice("time", _("Site time"))], fields, ticks=False)
	return _("Attendance and time") if names else _("When did work start and finish?"), [*names, time]


def _absent_sections(lists) -> list[dict]:
	labour = [w for w in lists.people.values() if not w["staff_role"]]
	people = [_choice(w["employee"], w["employee_name"]) for w in labour]
	extra = [_choice(w["employee"], w["employee_name"]) for w in labour if w["overtime"]]
	if not people:
		return []
	return [
		_section("absent", _("Who was absent?"), people, empty=_("Nobody absent")),
		_section("overtime", _("Who worked overtime?"), extra, [_field("hours", _("Hours"), max=form_data.MAX_EXTRA_HOURS)], empty=_("No overtime")),
	]  # fmt: skip


def _units(items: list[str]) -> dict:
	"""{item: {unit to count it in: its size in the stock unit}}; a pack such as a roll first, as that is how sites count."""
	found = {}
	for row in frappe.get_all(
		"UOM Conversion Detail", filters={"parenttype": "Item", "parent": ["in", items or [""]]}, fields=["parent", "uom", "conversion_factor"]
	):
		found.setdefault(row.parent, {})[row.uom] = flt(row.conversion_factor) or 1
	return {
		item: {u: units[u] for u in sorted(units, key=lambda u: (conversation.unit_of(u) not in conversation.PACKS, u))}
		for item, units in found.items()
	}


def _item_options(lists, field_key: str, fields, in_stock_first: bool = False) -> list[dict]:
	"""The project's materials, the ones used lately first, each with its own units and what the site has of it."""
	stock = lists.get("left_before") or {}

	def order(item):
		empty = in_stock_first and bool(stock) and flt(stock.get(item["item_code"]), 3) <= 0
		return empty, -cint(lists.used_lately.get(item["item_code"])), item["item_name"]

	rows = sorted(lists["items"].values(), key=order)
	units = _units([i["item_code"] for i in rows])
	out = []
	for item in rows:
		own = units.get(item["item_code"]) or {item["uom"]: 1}
		unit = _field("unit", _("Unit"), "select", options=[_choice(u, u) for u in own], default=next(iter(own)))
		row = {**_choice(item["item_code"], item["item_name"]), "fields": [_field(field_key, *fields[0]), {**unit, "once": True}, *fields[1:]]}
		if item["item_code"] in stock:
			row["stock_unit"], size = next(iter(own.items()))
			row["stock"] = max(flt(stock[item["item_code"]] / size, 3), 0)
		if any(f["key"] == "left" for f in fields[1:]) and item["item_code"] in (lists.left_before or {}):
			row["before"] = {u: flt(lists.left_before[item["item_code"]] / size, 3) for u, size in own.items()}
		out.append(row)
	return out


def _before(m, lists) -> dict:
	"""What was there before today, in the engineer's own unit, to work out what is left."""
	item = next((i for i in lists["items"].values() if i["item_code"] == m["item"]), None)
	if not item or m["left_on_site"] is not None or m["left_unit"] or item["item_code"] not in (lists.left_before or {}):
		return {}
	size = conversation._stock_qty({"quantity": 1, "unit": m["unit"]}, item)
	return {"before": {"": flt(lists.left_before[item["item_code"]] / size, 3)}, "used": m["quantity"]} if size else {}


def _done_works(draft) -> list[dict]:
	return [
		_choice(str(number), conversation._name(w))
		for number, w in enumerate(draft["work"], 1)
		if w["quantity"] and w["done_today"]
	]


def _used_on(draft, lists, works: list[dict], item: str | None) -> list[dict]:
	"""The BOQ service the material was used on: already chosen when it is the only one, or the only one that usually takes it."""
	if not works:
		return []
	usual = (lists.get("form") or {}).get("usual_materials") or {}
	likely = [
		o["value"] for o in works
		if len(works) == 1 or item in [m["item_code"] for m in usual.get(draft["work"][cint(o["value"]) - 1]["boq"]) or []]
	]  # fmt: skip
	return [_field("work", _("Used on (BOQ service)"), "select", options=works, **({"default": likely[0]} if len(likely) == 1 else {}))]


def _material_form(draft, lists) -> tuple:
	works = _done_works(draft)
	if draft["materials"]:
		rows = []
		for number, m in enumerate(draft["materials"], 1):
			fields = [
				*([] if m["quantity"] else [_field("quantity", _("Used today"), unit=m["unit"] or "")]),
				*([] if m["work_number"] or len(works) < 2 else _used_on(draft, lists, works, m["item"])),
				*([] if m["left_on_site"] is not None else [_field("left", _("Left on site now"), unit=m["left_unit"] or m["unit"] or "", zero=True)]),
			]
			if fields:
				rows.append({**_choice(str(number), m["name"]), "fields": fields, **_before(m, lists)})
		return _("Fill in what is missing"), [_section("missing", "", rows, ticks=False)]
	fields = [(_("Used today"),), _field("left", _("Left on site now"), zero=True, once=True)]
	options = _item_options(lists, "quantity", fields, in_stock_first=True)
	for option in options:
		option["fields"] += _used_on(draft, lists, works, option["value"])
	more = {"repeat": _("Also used on another BOQ service")} if len(works) > 1 else {}
	return _("Material"), [
		_section("material", _("Tick every material used today"), options, empty=_("No material used today"), **more)
	]


def _tomorrow_form(draft, lists) -> tuple:
	total = _section("total", "", [_choice("total", _("Tomorrow"))], [_field("people", _("People needed"), whole=True)], ticks=False)
	if draft["tomorrow_plan"]:
		return _("Tomorrow"), [total]
	off = [_("No work"), _("No plan yet")]
	if lists.get("next_day_off"):
		off.insert(0, _("Holiday, no work"))
	none = _section("off", _("Or no work tomorrow"), [_choice(text, text) for text in off])
	works = [_choice(b["boq_item"], b["label"]) for b in lists.boq.values()]
	fields = [_field("work", _("Work"), "select", options=works, optional=True)] if works else []
	return _("Tomorrow"), [_section("places", _("Where will you work tomorrow?"), _places(lists), fields), total, none]


def _needs_form(draft, lists) -> tuple:
	sections = []
	if not draft["material_needed"] and not draft["nothing_needed"]:
		options = _item_options(lists, "quantity", [(_("Quantity"),), _field("date", _("Needed by"), "date", optional=True)])
		sections.append(_section("needed", _("Tick the material you need"), options, empty=_("No material needed")))
	if not draft["problems"] and not draft["no_problems"]:
		problem = [_field("text", _("What stops the work, and who must act? Empty when nothing."), "text", optional=True)]
		sections.append(_section("problem", "", [_choice("problem", _("Problem"))], problem, ticks=False))
	return _("Needs and problems"), sections


FORMS = {
	"work": _work_form, "people": _people_form, "material": _material_form, "tomorrow": _tomorrow_form, "needs": _needs_form,
}  # fmt: skip


# ---------------------------------------------------------------- what was ticked


def send(user: str, report: str, asking: str, picks: dict) -> None:
	"""Put the ticks in the draft, show them as the engineer's message, and ask the next question."""
	with conversation._locked(report) as doc:
		now = conversation.current_report(user)
		state = conversation.read_state(doc)
		if doc.status == "Submitted" or not now or now.name != doc.name or state.asking != asking or asking not in FORMS:
			frappe.throw(_("The bot has moved on to another question. Please open the list again."))
		lists = _lists(doc, state)
		_title, sections = FORMS[asking](state.draft, lists)
		rows = _rows(sections, picks)
		if _add_sites(doc, state, rows):
			lists = _lists(doc, state)
		lines = APPLY[asking](state.draft, rows, lists)
		if not lines:
			frappe.throw(_("Please tick or fill in something first."))
		message = _post_as_engineer(conversation.thread_for(doc.name, user), lines)
		state.messages.append(message)
		state.read.append(message)
		html = conversation._ask_next(doc, state, lists)
		conversation._keep(doc, state)
		conversation._tell(user, html, doc.name)


def _add_sites(report, state, rows: dict) -> bool:
	"""Makes the new sites that were written, and puts them in the rows."""
	added = False
	for _option, v in [row for part in rows.values() for row in part]:
		name = v.pop("new_site", None)
		if v.get("site") == NEW_SITE:
			v.update({"site": conversation.new_site(report, state, name), "is_new": True})
			added = True
	return added


def _rows(sections: list[dict], picks: dict) -> dict:
	"""{section: [(option, {field: value})]} with only the options and fields of the list, and checked values."""
	found = {}
	for section in sections:
		given = (picks or {}).get(section["key"]) or {}
		rows = found[section["key"]] = []
		for option in section["options"]:
			entries = given.get(option["value"])
			if entries is None:
				continue
			for entry in (entries if section.get("repeat") else entries[:1]):
				fields = option.get("fields") or section["fields"]
				values = {f["key"]: _value(f, (entry or {}).get(f["key"]), option["label"]) for f in fields}
				if values.get("left") is not None and option.get("before") and (entry or {}).get("left_auto"):
					values["left_calculated"] = True
				rows.append((option, values))
	if sum(map(len, found.values())) > MAX_ROWS:
		frappe.throw(_("That is too much at once. Send at most {0} lines.").format(MAX_ROWS))
	return found


def _value(field: dict, value, name: str):
	if value in (None, ""):
		return None
	if field["type"] == "select":
		return value if value in [o["value"] for o in field["options"]] else None
	if field["type"] == "text":
		return " ".join(str(value).split())[:MAX_TEXT] or None
	if field["type"] == "date":
		return str(getdate(value))
	if field["type"] == "time":
		if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(value)[:5]):
			frappe.throw(_("{0}: “{1}” is not a time.").format(name, value))
		return str(value)[:5]
	number = flt(value)
	if number < 0 or (number == 0 and not field.get("zero")) or (field.get("whole") and number != cint(number)):
		frappe.throw(_("{0}: {1} is not a possible number for “{2}”.").format(name, value, field["label"]))
	if field.get("max") and number > field["max"]:
		frappe.throw(_("{0}: at most {1} for “{2}”.").format(name, field["max"], field["label"]))
	return cint(number) if field.get("whole") else number


def _post_as_engineer(channel: str, lines: list[str]) -> str:
	text = "".join(f"<p>{escape(line)}</p>" for line in lines)
	doc = frappe.get_doc({"doctype": "Raven Message", "channel_id": channel, "text": text, "message_type": "Text"})
	doc.flags.already_read = True  # chat.on_raven_message: nothing to read, it is in the draft
	doc.insert(ignore_permissions=True)
	return doc.name


def _joined(*parts) -> str:
	return ", ".join(str(p) for p in parts if p)


def _people_text(count) -> str:
	return "" if not count else _("1 person") if count == 1 else _("{0} people").format(count)


def _apply_work(draft, rows, lists) -> list[str]:
	lines = []
	sites = {s["name"]: s["label"] for s in lists.sites.values()}
	for option, v in rows.get("missing", []):
		w = draft["work"][cint(option["value"]) - 1]
		if v.get("site"):
			w.update({"site": v["site"], "site_options": [], "place": sites[v["site"]] if v.get("is_new") else w["place"] or sites[v["site"]]})
		if v.get("quantity"):
			w.update({"quantity": v["quantity"], "done_today": True})
			w["unit"] = w["unit"] or _unit_of_work(w, lists) or None
		if v.get("people"):
			w["worker_count"] = v["people"]
		said = _joined(sites.get(v.get("site")), v.get("quantity") and conversation._amount(v["quantity"], _unit_of_work(w, lists)), _people_text(v.get("people")))
		if said:
			lines.append(f"{option['label']}: {said}")
	for option, v in rows.get("work", []):
		boq = next(b for b in lists.boq.values() if b["boq_item"] == option["value"])
		w = {
			"place": sites.get(v.get("site")), "site": v.get("site"), "site_options": [], "activity": v["layer"] or _short(option["label"]),
			"boq": boq["boq_item"], "boq_options": [], "done_today": True, "quantity": v["quantity"], "unit": boq["unit"],
			"no_quantity_reason": None, "finished": None, "workers": [], "worker_count": v["people"],
		}  # fmt: skip
		draft["work"].append(w)
		said = _joined(sites.get(v.get("site")), v["layer"], v["quantity"] and conversation._amount(v["quantity"], option["unit"]), _people_text(v["people"]))
		lines.append(f"{option['label']}: {said}" if said else option["label"])
	return lines


def _apply_people(draft, rows, _lists) -> list[str]:
	lines = _apply_absent(draft, rows) if "absent" in rows else []
	time = next((v for _o, v in rows["time"]), {})
	start, end = time.get("start") or draft["site_in"], time.get("end") or draft["site_out"]
	if start and start == end:
		frappe.throw(_("Start and end of the site time are the same."))
	if time.get("start") or time.get("end"):
		draft.update({"site_in": start, "site_out": end})
		lines.append(_("Site time: {0} to {1}").format(start or "?", end or "?"))
	return lines


def _apply_absent(draft, rows) -> list[str]:
	absent, overtime = rows["absent"], [(o, v) for o, v in rows.get("overtime", []) if v["hours"]]
	draft.update(
		{
			"absent": [o["value"] for o, _v in absent], "nobody_absent": not absent, "present_count": None,
			"overtime": [{"person": o["value"], "hours": v["hours"]} for o, v in overtime],
		}
	)  # fmt: skip
	return [
		_("Absent: {0}").format(", ".join(o["label"] for o, _v in absent)) if absent else _("Nobody absent"),
		_("Overtime: {0}").format(", ".join(f"{o['label']} {v['hours']:g} h" for o, v in overtime)) if overtime else _("No overtime"),
	]


def _apply_material(draft, rows, lists) -> list[str]:
	names = {str(number): conversation._name(w) for number, w in enumerate(draft["work"], 1)}

	def said(v, unit):
		return _joined(
			v.get("quantity") and _("{0} used").format(conversation._amount(v["quantity"], unit)),
			(_("{0} left on site (calculated)") if v.get("left_calculated") else _("{0} left on site")).format(conversation._amount(v["left"], unit))
			if v.get("left") is not None
			else "",
			v.get("work") and _("on {0}").format(names[v["work"]]),
		)

	lines = []
	for option, v in rows.get("missing", []):
		m = draft["materials"][cint(option["value"]) - 1]
		m["quantity"] = v.get("quantity") or m["quantity"]
		m["work_number"] = cint(v.get("work")) or m["work_number"]
		if v.get("left") is not None:
			m.update({"left_on_site": v["left"], "left_calculated": bool(v.get("left_calculated"))})
		text = said(v, m["left_unit"] or m["unit"])
		if text:
			lines.append(f"{option['label']}: {text}")
	if "material" not in rows:
		return lines
	only, units = _done_works(draft), {}
	for option, v in rows["material"]:
		# The unit and what is left are asked once for a material, also when it went into several works
		if option["value"] in units:
			v.update({"unit": units[option["value"]], "left": None, "left_calculated": False})
			if not v["quantity"]:
				continue
		units.setdefault(option["value"], v["unit"])
		draft["materials"].append(
			{
				"name": option["label"], "item": option["value"], "item_options": [], "quantity": v["quantity"], "unit": v["unit"],
				"left_on_site": v["left"], "left_unit": None, "left_calculated": bool(v.get("left_calculated")),
				"work_number": cint(v.get("work")) or (cint(only[0]["value"]) if len(only) == 1 else None),
			}
		)  # fmt: skip
		text = said(v, v["unit"])
		lines.append(f"{option['label']}: {text}" if text else option["label"])
	if not lines:
		draft["no_material_used"] = True
		return [_("No material used today")]
	return lines


def _apply_tomorrow(draft, rows, lists) -> list[str]:
	works = {b["boq_item"]: b["label"] for b in lists.boq.values()}
	plan = [" ".join(filter(None, [o["label"], _short(works.get(v.get("work"), ""))])) for o, v in rows.get("places", [])]
	people = next((v["people"] for _o, v in rows["total"]), None)
	off = next((o["value"] for o, _v in rows.get("off", [])), None)
	if off and not plan and not people:
		draft["tomorrow_plan"] = off
		return [_("Tomorrow: {0}").format(off)]
	if plan:
		draft["tomorrow_plan"] = ", ".join(plan)
	if people:
		draft["tomorrow_workers"] = people
	return [_("Tomorrow: {0}").format(_joined(*plan, _people_text(people)))] if plan or people else []


def _apply_needs(draft, rows, _lists) -> list[str]:
	lines = []
	if "needed" in rows:
		needed = [
			_joined(
				f"{o['label']} {conversation._amount(v['quantity'], v['unit']) if v['quantity'] else ''}".strip(),
				v["date"] and _("by {0}").format(formatdate(v["date"])),
			)
			for o, v in rows["needed"]
		]
		draft.update({"material_needed": "; ".join(needed) or None, "nothing_needed": not needed})
		lines.append(_("Material needed: {0}").format("; ".join(needed)) if needed else _("No material needed"))
	if "problem" in rows:
		problem = next((v["text"] for _o, v in rows["problem"]), None)
		draft.update({"problems": problem, "no_problems": not problem})
		lines.append(_("Problem: {0}").format(problem) if problem else _("No problem"))
	return lines


APPLY = {
	"work": _apply_work, "people": _apply_people, "material": _apply_material, "tomorrow": _apply_tomorrow, "needs": _apply_needs,
}  # fmt: skip


def read_picks(picks) -> dict:
	picks = json.loads(picks or "{}") if isinstance(picks, str) else picks
	return picks if isinstance(picks, dict) else {}
