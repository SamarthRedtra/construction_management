from urllib.parse import quote

import frappe
from frappe import _
from frappe.sessions import get_csrf_token

no_cache = 1


def get_context(context):
	if frappe.session.user == "Guest":
		request = getattr(frappe.local, "request", None)
		path = request.full_path.rstrip("?") if request else "/site-attendance"
		frappe.local.flags.redirect_location = f"/login?redirect-to={quote(path)}"
		raise frappe.Redirect

	from construction_management.dpr_bot.api import _only_attendance_approvers

	_only_attendance_approvers()
	context.no_cache = 1
	context.title = _("Site attendance")
	context.boot = {"csrf_token": frappe.session.data.get("csrf_token") or get_csrf_token()}
	return context
