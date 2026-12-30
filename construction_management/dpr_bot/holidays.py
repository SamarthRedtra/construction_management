# Copyright (c) 2026, Construction Management
# License: MIT

"""Is the day a holiday for this project? Only to ask properly: sites also work on Sundays, so the engineer decides."""

from __future__ import annotations

from collections import Counter

import frappe
from frappe import _
from frappe.utils import formatdate, getdate, strip_html

# The holiday lists of the UAE have Arabic names
ARABIC = (
	("رأس السنة الهجرية", "Islamic New Year"), ("رأس السنة", "New Year"), ("الفطر", "Eid al-Fitr"), ("الأضحى", "Eid al-Adha"),
	("عرفة", "Arafat Day"), ("المولد", "Prophet's Birthday"), ("الوطني", "National Day"), ("الاتحاد", "National Day"),
)  # fmt: skip
EXPECTED = ("المقدرة", "المتوقع")  # Eid follows the moon: the date in the list is an estimate


def _lists(project: str, employees: list) -> list[str]:
	"""The project's own list first, then the one of its people, of the company, and of most employees."""
	about = frappe.db.get_value("Project", project, ["holiday_list", "company"], as_dict=True) or frappe._dict()

	def of_most(filters):
		rows = frappe.get_all("Employee", filters={**filters, "holiday_list": ["is", "set"]}, pluck="holiday_list")
		return Counter(rows).most_common(1)[0][0] if rows else None

	names = [
		about.holiday_list,
		of_most({"name": ["in", employees]}) if employees else None,
		about.company and frappe.get_cached_value("Company", about.company, "default_holiday_list"),
		of_most({"status": "Active"}),
	]
	return [n for n in dict.fromkeys(names) if n]


def day_off(project: str, day, employees: list | None = None) -> str | None:
	"""What the holiday is called, or None on a working day."""
	day = getdate(day)
	for name in _lists(project, employees or []):
		dates = frappe.db.get_value("Holiday List", name, ["from_date", "to_date"])
		if not dates or not getdate(dates[0]) <= day <= getdate(dates[1]):
			continue  # last year's list says nothing about this day
		row = frappe.db.get_value("Holiday", {"parent": name, "holiday_date": day}, ["description", "weekly_off"], as_dict=True)
		return _label(row) if row else None
	return None


def _label(row) -> str:
	if row.weekly_off:
		return _("weekly off")
	text = " ".join(strip_html(row.description or "").split())
	name = next((english for arabic, english in ARABIC if arabic in text), None)
	if not name:
		name = text if any(c.isascii() and c.isalpha() for c in text) else _("public holiday")
	return f"{name}, {_('date to be confirmed')}" if any(word in text for word in EXPECTED) else name


def in_words(day) -> str:
	return formatdate(day, "EEEE d MMMM")
