from urllib.parse import quote

import frappe
from frappe import _
from frappe.sessions import get_csrf_token

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		path = frappe.local.request.path if getattr(frappe.local, "request", None) else "/site-report"
		frappe.local.flags.redirect_location = f"/login?redirect-to={quote(path)}"
		raise frappe.Redirect

	name = frappe.form_dict.get("name")
	if name:
		from construction_management.dpr_bot.api import _get

		_get(name)  # 404 / permission error before the page renders

	from construction_management.dpr_bot import approvals

	context.no_cache = 1
	context.title = _("Site Daily Report")
	context.boot = {
		"csrf_token": frappe.session.data.get("csrf_token") or get_csrf_token(),
		"report": name or "",
		"user": frappe.session.user,
		"approves_attendance": approvals.can_approve(approvals.ATTENDANCE),
	}
	return context
