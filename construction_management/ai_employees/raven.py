"""Raven helpers shared by all AI employees."""

from __future__ import annotations

from contextlib import contextmanager
from html import escape
from urllib.parse import quote

import frappe
from frappe.utils import get_url


def raven_ready() -> bool:
	return "raven" in frappe.get_installed_apps() and bool(frappe.db.exists("DocType", "Raven Bot"))


@contextmanager
def as_bot_runner():
	"""Bot actions (channel membership, DM channels, messages) run as Administrator,
	whoever triggered them (scheduler, Desk, a Raven reply or Claude)."""
	user = frappe.session.user
	if user == "Administrator":
		yield
		return
	# set_user() also replaces the session id and data: put the person's own back, or a web request that
	# posts as the bot (sending a site report) logs them out
	session, form_dict = frappe.local.session, frappe.local.form_dict
	sid, data = session.sid, session.data
	frappe.set_user("Administrator")
	try:
		yield
	finally:
		frappe.set_user(user)
		session.sid, session.data = sid, data
		frappe.local.form_dict = form_dict


def get_bot(name: str):
	return frappe.get_doc("Raven Bot", name)


def full_name(user: str | None) -> str:
	if not user:
		return ""
	return (
		frappe.db.get_value("Raven User", user, "full_name")
		or frappe.db.get_value("User", user, "full_name")
		or user
	)


def mention(user: str) -> str:
	name = escape(full_name(user))
	return (
		f'<span data-type="userMention" class="mention" data-id="{escape(user)}" '
		f'data-label="{name}">@{name}</span>'
	)


def mentions(users) -> str:
	return " ".join(mention(u) for u in users if u)


def ensure_member(channel_id: str, user: str) -> None:
	if not frappe.db.exists("Raven Channel Member", {"channel_id": channel_id, "user_id": user}):
		frappe.get_doc(
			{"doctype": "Raven Channel Member", "channel_id": channel_id, "user_id": user}
		).insert(ignore_permissions=True)


def post(bot, channel_id: str, html: str, reply_to: str | None = None) -> str:
	"""Bot message in a channel, as a reply to ``reply_to`` when that message is still there."""
	is_reply = bool(reply_to and frappe.db.exists("Raven Message", {"name": reply_to, "channel_id": channel_id}))
	doc = frappe.get_doc(
		{
			"doctype": "Raven Message",
			"channel_id": channel_id,
			"text": html,
			"message_type": "Text",
			"is_bot_message": 1,
			"bot": bot.raven_user,
			"is_reply": 1 if is_reply else 0,
			"linked_message": reply_to if is_reply else None,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def dm(bot, user: str, html: str) -> str:
	"""Direct message from the bot to a person (their personal chat with the bot)."""
	channel_id = bot.create_direct_message_channel(user)
	return post(bot, channel_id, html)


def message_url(message_id: str | None) -> str | None:
	"""Link that opens a Raven message in its channel (or thread)."""
	if not message_id:
		return None
	channel = frappe.db.get_value("Raven Message", message_id, "channel_id")
	if not channel:
		return None
	values = frappe.db.get_value("Raven Channel", channel, ["workspace", "is_thread"], as_dict=True) or {}
	base = get_url().rstrip("/") + "/raven"
	workspace = values.get("workspace")
	if not workspace and values.get("is_thread"):
		parent_channel = frappe.db.get_value("Raven Message", channel, "channel_id")
		workspace = frappe.db.get_value("Raven Channel", parent_channel, "workspace") if parent_channel else None
	if not workspace:
		return base
	base = f"{base}/{quote(workspace, safe='')}"
	if values.get("is_thread"):
		return f"{base}/threads/{quote(channel, safe='')}?message_id={quote(message_id)}"
	return f"{base}/{quote(channel, safe='')}?message_id={quote(message_id)}"


def link(url: str | None, label: str) -> str:
	return f'<a href="{escape(url)}">{escape(label)}</a>' if url else escape(label)
