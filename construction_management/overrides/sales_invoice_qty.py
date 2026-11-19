# Copyright (c) 2024, Construction Management
# License: MIT

"""Sales Invoice qty validation with BOQ credit exceptions."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt

from frappe.utils import get_link_to_form

from construction_management.api.boq_invoice_credit import exempt_from_si_qty_sign_check


def validate_sales_invoice_qty(doc) -> None:
	"""StatusUpdater.validate_qty with BOQ credit / deduction sign exceptions."""
	selling_doctypes = ("Sales Order", "Sales Invoice", "Delivery Note")
	buying_doctypes = ("Purchase Order", "Purchase Invoice", "Purchase Receipt")

	for args in doc.status_updater:
		if "target_ref_field" not in args or args.get("validate_qty") is False:
			continue

		doc.item_allowance = {}
		doc.global_qty_allowance = None
		doc.global_amount_allowance = None

		items_to_validate = []
		selling_negative_rate_allowed = frappe.get_single_value(
			"Selling Settings", "allow_negative_rates_for_items"
		)
		buying_negative_rate_allowed = frappe.get_single_value(
			"Buying Settings", "allow_negative_rates_for_items"
		)

		for d in doc.get_all_children():
			if d.doctype != "Sales Invoice Item":
				continue
			skip_sign = exempt_from_si_qty_sign_check(doc, d)
			if not skip_sign:
				if hasattr(d, "qty") and flt(d.qty) < 0 and not doc.get("is_return"):
					frappe.throw(_("For an item {0}, quantity must be positive number").format(d.item_code))

				if hasattr(d, "qty") and flt(d.qty) > 0 and doc.get("is_return"):
					frappe.throw(_("For an item {0}, quantity must be negative number").format(d.item_code))

			if (not selling_negative_rate_allowed and doc.doctype in selling_doctypes) or (
				not buying_negative_rate_allowed and doc.doctype in buying_doctypes
			):
				if hasattr(d, "item_code") and hasattr(d, "rate") and flt(d.rate) < 0:
					frappe.throw(
						_(
							"For item {0}, rate must be a positive number. To Allow negative rates, enable {1} in {2}"
						).format(
							frappe.bold(d.item_code),
							frappe.bold(_("`Allow Negative rates for Items`")),
							get_link_to_form(
								"Selling Settings"
								if doc.doctype in selling_doctypes
								else "Buying Settings"
							),
						),
					)

			if d.doctype == args["source_dt"] and d.get(args["join_field"]):
				items_to_validate.append(
					frappe._dict(
						{
							"name": d.get(args["join_field"]),
							"production_plan_sub_assembly_item": d.get(
								"production_plan_sub_assembly_item"
							),
							"idx": d.idx,
							"child_doc": d,
						}
					)
				)

		if items_to_validate:
			pp_sub_assembly_items = [
				item.production_plan_sub_assembly_item
				for item in items_to_validate
				if item.production_plan_sub_assembly_item
			]

			pp_subcontract_items = []
			if pp_sub_assembly_items:
				pp_subcontract_items = frappe.db.get_all(
					"Production Plan Sub Assembly Item",
					filters={
						"name": ("in", pp_sub_assembly_items),
						"type_of_manufacturing": "Subcontract",
					},
					pluck="name",
				)

			regular_items = []
			pp_items = []

			for item in items_to_validate:
				if item.production_plan_sub_assembly_item in pp_subcontract_items:
					pp_items.append(item.name)
				else:
					regular_items.append(item.name)

			item_details = []

			if regular_items:
				item_details.extend(doc.fetch_items_with_pending_qty(args, "item_code", regular_items))

			if pp_items and args.get("target_dt") in ["Production Plan Sub Assembly Item"]:
				item_details.extend(doc.fetch_items_with_pending_qty(args, "production_item", pp_items))

			item_lookup = {item.name: item for item in item_details}

			for child_item in items_to_validate:
				item = item_lookup.get(child_item.name)

				if item:
					item["idx"] = child_item.idx
					item["target_ref_field"] = args["target_ref_field"].replace("_", " ")

					if args.get("no_allowance"):
						item["reduce_by"] = item[args["target_field"]] - item[args["target_ref_field"]]
						if item["reduce_by"] > 0.01:
							doc.limits_crossed_error(args, item, "qty")

					elif item[args["target_ref_field"]]:
						doc.check_overflow_with_allowance(item, args)