"""One timeline of what every AI employee did."""

from __future__ import annotations

import frappe

DOCTYPE = "AI Employee Activity"


def log(
	employee: str,
	action: str,
	detail: str = "",
	project: str | None = None,
	reference: tuple[str, str] | None = None,
	user: str | None = None,
	raven_message: str | None = None,
) -> None:
	"""Record an action. Never breaks the caller."""
	if not frappe.db.exists("DocType", DOCTYPE):
		return
	try:
		frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"employee": employee,
				"action": action,
				"detail": (detail or "")[:1000],
				"project": project,
				"reference_doctype": reference[0] if reference else None,
				"reference_name": reference[1] if reference else None,
				"user": user if user and frappe.db.exists("User", user) else None,
				"raven_message": raven_message,
			}
		).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title=f"AI employee activity log failed ({employee}: {action})")
