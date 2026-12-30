# Copyright (c) 2026, Construction Management
# License: MIT

"""Keep the bot's old chat messages true.

A message such as "Open and approve" or "Fill the DPR" is written once, but the report behind it moves on.
When a site report is sent, approved, un-approved or deleted, every bot message that links to it is rewritten
to say so. The text is updated in place: nobody is notified or mentioned again, and open chats change live.
"""

from __future__ import annotations

import re
from html import escape

import frappe
from bs4 import BeautifulSoup
from frappe import _
from frappe.utils import formatdate, now

from construction_management.dpr_bot import approvals, chat, conversation, engine

REPORT = engine.REPORT
MESSAGE = "Raven Message"
LINK = re.compile(r"/site-report/([^/?#\"]+)$")


def on_report_change(report) -> None:
	"""Site Daily Report on_change (save and db_set)."""
	if report.status == "Submitted":
		_enqueue(report)


def on_report_deleted(report) -> None:
	_enqueue(report)


def close_threads(report) -> None:
	"""Before a report is deleted: its threads stay to read, but belong to no report any more."""
	for thread in frappe.get_all("Raven Channel", {"is_thread": 1, "linked_doctype": REPORT, "linked_document": report.name}, pluck="name"):
		frappe.db.set_value("Raven Channel", thread, {"linked_doctype": None, "linked_document": None}, update_modified=False)
		frappe.clear_document_cache("Raven Channel", thread)
		message = frappe.db.get_value(MESSAGE, thread, ["name", "channel_id"], as_dict=True)
		if message:
			title = f"<strong>{escape(engine._project_label(report.project))}</strong>, {formatdate(report.report_date)}"
			_store(message, f"<p>{title}</p><p>{_('(report deleted)')}</p>", live=True)


def _enqueue(report) -> None:
	if engine.ready():
		frappe.enqueue(
			"construction_management.dpr_bot.chat_status.refresh_job",
			queue="short",
			enqueue_after_commit=True,
			report=report.name,
			since=str(report.creation),
		)


def refresh_job(report: str, since=None) -> None:
	"""Two changes close together update the same messages: the one that comes second starts again."""
	for attempt in range(3):
		try:
			refresh(report, since)
			frappe.db.commit()
			return
		except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
			frappe.db.rollback()
			if attempt == 2:
				raise


def refresh(report: str | None = None, since=None, live: bool = True) -> int:
	"""Rewrite the bot messages about one report (or about every report). Returns how many changed."""
	filters = [["is_bot_message", "=", 1], ["text", "like", f'%/site-report/{report}"%' if report else "%/site-report/%"]]
	if since:
		filters.append(["creation", ">=", since])
	reports, changed = {}, _refresh_cards(report, live)
	for message in frappe.get_all(MESSAGE, filters=filters, fields=["name", "channel_id", "text"]):
		try:
			text = render(message.text, message.channel_id, reports, only=report)
		except Exception:
			frappe.log_error(title=f"DPR Assistant: could not update chat message {message.name}")
			continue
		if text and text != message.text:
			_store(message, text, live)
			changed += 1
	return changed


def _refresh_cards(report: str | None, live: bool) -> int:
	"""The message in the main chat that carries a report's thread."""
	filters = {"is_thread": 1, "linked_doctype": REPORT, "linked_document": report or ["is", "set"]}
	changed = 0
	for thread in frappe.get_all("Raven Channel", filters=filters, fields=["name", "linked_document"]):
		message = frappe.db.get_value(MESSAGE, thread.name, ["name", "channel_id", "text"], as_dict=True)
		if not message:
			continue
		text = conversation.card(frappe.get_doc(REPORT, thread.linked_document))
		if text != message.text:
			_store(message, text, live)
			changed += 1
	return changed


def _store(message, text: str, live: bool) -> None:
	soup = BeautifulSoup(text, "html.parser")
	links = [a["href"] for a in soup.find_all("a") if a.get("href")]
	values = {"text": text, "content": soup.get_text(" ", strip=True), "links": f"|{'|'.join(links)}|" if links else None}
	# Not doc.save(): that marks the message as edited and tells everybody mentioned in it again
	frappe.db.set_value(MESSAGE, message.name, values, update_modified=False)
	if live:
		frappe.publish_realtime(
			"message_edited",
			{
				"channel_id": message.channel_id,
				"message_id": message.name,
				# Raven redraws a message only when "modified" is new
				"message_details": {"text": values["text"], "content": values["content"], "modified": now()},
			},
			doctype="Raven Channel",
			docname=message.channel_id,
			after_commit=True,
		)


# ---------------------------------------------------------------- rewriting one message


def render(html: str, channel_id: str, reports: dict | None = None, only: str | None = None) -> str:
	"""The message with every report in it as it stands now."""
	reports = {} if reports is None else reports
	soup = BeautifulSoup(html, "html.parser")
	in_table = False
	for link in soup.find_all("a"):
		found = LINK.search(link.get("href") or "")
		if not found or link.decomposed or (only and found.group(1) != only):
			continue
		name = found.group(1)
		if name not in reports:
			reports[name] = frappe.get_doc(REPORT, name) if frappe.db.exists(REPORT, name) else None
		report = reports[name]
		if not report:
			link.replace_with(_("(report deleted)"))
		elif report.status != "Submitted":
			continue
		elif link.find_parent("tr"):
			in_table = _table_row(link.find_parent("tr"), report, channel_id) or in_table
		else:
			part = _approver_part(soup)
			if part:
				return approvals.approver_message(report, part)
			_sent(link, report)
	if in_table:
		_waiting_title(soup)
	return str(soup)


def _approver_part(soup) -> str | None:
	"""Which approval a personal "... to approve" message is about, also after it was rewritten."""
	first = soup.find("p")
	text = first.get_text().replace("✅", "").strip() if first else ""
	for part in approvals.STATUS:
		if any(text.startswith(start) for start in approvals.message_starts(part)):
			return part
	return None


def _sent(link, report) -> None:
	""" "Not sent yet ... Fill the DPR", the evening question and its reminders: who sent it, and the approvals."""
	last = link.find_parent("p")
	if not last:
		return
	label = link.get_text()
	if label in (_("Open today's site report"), _("Fill the site report")):
		first = last
	else:
		starts = (_("No site report is sent yet"), _("The DPR is started but not sent"), _("The DPR is already sent"))
		first = next(
			(p for p in last.find_previous_siblings("p") if p.get_text().lstrip("📝✅ ").startswith(starts)), None
		)
		if not first:
			return
	for tag in list(first.next_siblings) if first is not last else []:
		tag.extract()
		if tag is last:
			break
	first.replace_with(BeautifulSoup(chat.already_sent(report), "html.parser"))


def _table_row(row, report, channel_id: str) -> bool:
	"""A row of "My DPR status" or "What waits for my approval". True for the second."""
	table, cells = row.find_parent("table"), row.find_all("td")
	titles = [th.get_text() for th in table.find_all("th")]
	if len(cells) < 3 or len(titles) < 3:
		return False
	if titles[2] == _("Status"):
		cells[2].string = chat.status_words(report)
	elif titles[2] == _("To approve"):
		users = _people(channel_id)
		waiting = [
			part
			for part, field in approvals.STATUS.items()
			if report.get(field) == approvals.WAITING and any(approvals.can_approve(part, u) for u in users)
		]
		cells[2].string = ", ".join(chat.part_names()[p] for p in waiting) or f"{_('approved')} ✅"
		return True
	return False


def _people(channel_id: str) -> set:
	channel = chat.dm_of(channel_id)
	users = chat._chat_users(channel) if channel else set()
	return {u for u in users if u and frappe.db.exists("User", u)}


def _waiting_title(soup) -> None:
	title, table = soup.find("strong"), soup.find("table")
	if not title or table.find_next_sibling("p"):  # a longer list was cut, so the rows are not the full count
		return
	rows = [tr.find_all("td") for tr in table.find_all("tr")]
	left = sum(1 for cells in rows if cells and "✅" not in cells[2].get_text())
	title.string = chat.waiting_title(left) if left else f"✅ {_('Nothing waits for your approval.')}"
