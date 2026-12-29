"""Run the asset item correction over the API, for System Managers without server access.

1. /api/method/construction_management.api.asset_correction.check   shows the list, saves nothing
2. POST /api/method/construction_management.api.asset_correction.apply   with the check_id from step 1
"""

import frappe

from construction_management.scripts import correct_asset_stock_flags as correction


@frappe.whitelist(methods=["GET", "POST"])
def check():
	frappe.only_for("System Manager")
	return _response(correction.execute())


@frappe.whitelist(methods=["POST"])
def apply(check_id: str):
	"""Applies only the list that was checked: refused when the data has changed since."""
	frappe.only_for("System Manager")
	if not (check_id or "").strip():
		frappe.throw("Run the check first and send its check_id.")
	return _response(correction.execute(apply=True, check_id=check_id.strip()))


def _response(outcome):
	return {
		"message": outcome["message"],
		"applied": outcome["applied"],
		"can_apply": outcome["can_apply"],
		"check_id": outcome["check_id"],
		"totals_unchanged": outcome["before"] == outcome["after"],
		"items": [
			{
				"item": r["item"],
				"result": r["result"],
				"in_stock": r["qty"],
				"open_lpos": r["open_orders"],
				"unbilled_receipts": r["unbilled"],
				"drafts": r["drafts"],
				"old_values": r["old_values"],
			}
			for r in outcome["rows"]
		],
	}
