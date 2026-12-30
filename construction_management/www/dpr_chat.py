"""/dpr-chat: opens the personal chat with the DPR Assistant of whoever clicks the link in a project group.

With ``?report=`` it opens that person's own thread about the report, when there is one.
"""

from urllib.parse import quote

import frappe

no_cache = 1


def get_context(context):
	from construction_management.dpr_bot import conversation

	report = str(frappe.form_dict.get("report") or "")
	if frappe.session.user == "Guest":
		here = f"/dpr-chat?report={quote(report, safe='')}" if report else "/dpr-chat"
		target = f"/login?redirect-to={quote(here, safe='')}"
	else:
		target = conversation.chat_path(frappe.session.user, report or None)
	frappe.local.flags.redirect_location = target
	raise frappe.Redirect
