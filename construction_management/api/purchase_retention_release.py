# Copyright (c) 2026, Construction Management
# License: MIT

"""Release subcontractor retention held against a Purchase Order."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt

RETENTION_RELEASE_ITEM = "RETENTION-RELEASE"
TAX_MASTER = "Purchase Taxes and Charges Template"


def available_retention(opening, deducted, released) -> float:
	"""Held retention still eligible for release, excluding VAT."""
	return flt(flt(opening) + flt(deducted) - flt(released), 2)


@frappe.whitelist()
def get_retention_release_balance(purchase_order: str, exclude_invoice: str | None = None) -> dict:
	"""Opening retention plus invoiced deductions, minus submitted releases."""
	if not purchase_order or not frappe.db.exists("Purchase Order", purchase_order):
		return {"opening": 0, "deducted": 0, "released": 0, "available": 0}

	opening = flt(frappe.db.get_value("Purchase Order", purchase_order, "custom_opening_retention"))
	deducted = _deducted_retention(purchase_order)
	released = _released_retention(purchase_order, exclude_invoice)
	return {
		"opening": flt(opening, 2),
		"deducted": flt(deducted, 2),
		"released": flt(released, 2),
		"available": available_retention(opening, deducted, released),
	}


@frappe.whitelist()
def make_retention_release_invoice(purchase_order: str, amount: float) -> str:
	"""Create a draft Purchase Invoice that releases retention on a submitted subcontract order."""
	po = _subcontract_order(purchase_order)
	release_amount = flt(amount, 2)
	balance = get_retention_release_balance(po.name)
	_validate_release_amount(release_amount, balance["available"])

	retention_account = _retention_account(po.company)
	template = _purchase_tax_template(po)
	_ensure_retention_release_item()

	pi = frappe.new_doc("Purchase Invoice")
	pi.supplier = po.supplier
	pi.company = po.company
	pi.project = po.project
	pi.currency = po.currency
	pi.conversion_rate = po.conversion_rate
	pi.buying_price_list = po.buying_price_list
	pi.price_list_currency = po.price_list_currency
	pi.plc_conversion_rate = po.plc_conversion_rate
	pi.cost_center = po.cost_center
	pi.custom_is_retention_release = 1
	pi.custom_is_advance = 0
	pi.update_billed_amount_in_purchase_order = 0
	pi.custom_suppliersubcontractor = po.get("custom_suppliersubcontractor") or ""
	if po.get("bill_no"):
		pi.bill_no = po.bill_no
	if po.get("boq_item"):
		pi.boq_item = po.boq_item

	cost_center = po.cost_center or frappe.db.get_value("Company", po.company, "cost_center")
	item_row = {
		"item_code": RETENTION_RELEASE_ITEM,
		"item_name": "Retention Release",
		"qty": 1,
		"rate": release_amount,
		"amount": release_amount,
		"uom": "Nos",
		"stock_uom": "Nos",
		"conversion_factor": 1.0,
		"description": _("Release of retention held on {0}").format(po.name),
		"expense_account": retention_account,
		"cost_center": cost_center,
		"project": po.project,
		"purchase_order": po.name,
	}
	if frappe.get_meta("Purchase Invoice Item").has_field("site"):
		item_row["site"] = "Transit"
	pi.append("items", item_row)
	_apply_purchase_taxes(pi, template)
	pi.flags.ignore_permissions = True
	pi.set_missing_values()
	pi.save()
	return pi.name


def prepare_retention_release_invoice(doc) -> None:
	"""Keep a release invoice on the retention account and inside the held balance."""
	if cint(doc.get("custom_is_advance")):
		frappe.throw(_("An advance invoice cannot also release retention."))

	rows = [row for row in (doc.get("items") or []) if row.item_code == RETENTION_RELEASE_ITEM]
	if len(doc.get("items") or []) != 1 or len(rows) != 1:
		frappe.throw(_("A retention release invoice can only contain the retention release line."))

	row = rows[0]
	purchase_order = row.get("purchase_order")
	if not purchase_order:
		frappe.throw(_("Link the retention release line to the subcontractor Purchase Order."))

	_subcontract_order(purchase_order)
	row.expense_account = _retention_account(doc.company)
	if frappe.get_meta(row.doctype).has_field("custom_liability_account"):
		row.custom_liability_account = None

	release_amount = flt(row.amount, 2) or flt(flt(row.rate) * (flt(row.qty) or 1), 2)
	balance = get_retention_release_balance(purchase_order, exclude_invoice=doc.get("name"))
	_validate_release_amount(release_amount, balance["available"])


def _subcontract_order(purchase_order: str):
	if not purchase_order or not frappe.db.exists("Purchase Order", purchase_order):
		frappe.throw(_("Purchase Order is required"))
	po = frappe.get_doc("Purchase Order", purchase_order)
	if po.docstatus != 1:
		frappe.throw(_("Purchase Order {0} must be submitted").format(po.name))
	if po.get("custom_suppliersubcontractor") != "Subcontractor":
		frappe.throw(_("Retention release is only for subcontractor Purchase Orders."))
	return po


def _validate_release_amount(amount: float, available: float) -> None:
	if flt(amount, 2) <= 0:
		frappe.throw(_("Enter a retention amount to release."))
	if flt(amount, 2) > flt(available, 2):
		frappe.throw(
			_("Release amount ({0}) exceeds retention still held ({1}).").format(
				flt(amount, 2), flt(available, 2)
			)
		)


def _retention_account(company: str) -> str:
	account = frappe.db.get_value("BOQ Settings", company, "purchase_retention_account")
	if not account:
		frappe.throw(_("Set Purchase Retention Account in BOQ Settings for {0}.").format(company))
	return account


def _purchase_tax_template(po) -> str:
	template = po.get("taxes_and_charges")
	if template and frappe.db.get_value(TAX_MASTER, template, "company") == po.company:
		return template
	template = frappe.db.get_value(
		TAX_MASTER,
		{"company": po.company, "is_default": 1, "disabled": 0},
		"name",
	)
	if not template:
		frappe.throw(
			_("Set a Purchase Taxes and Charges Template on {0} so the release can post VAT.").format(
				po.name
			)
		)
	return template


def _apply_purchase_taxes(pi, template: str) -> None:
	from construction_management.api.controlled_procurement import _apply_taxes

	_apply_taxes(pi, template)


def _ensure_retention_release_item() -> str:
	if not frappe.db.exists("Item", RETENTION_RELEASE_ITEM):
		item = frappe.new_doc("Item")
		item.item_code = RETENTION_RELEASE_ITEM
		item.item_name = "Retention Release"
		item.item_group = "Services"
		item.stock_uom = "Nos"
		item.is_stock_item = 0
		item.is_purchase_item = 1
		item.is_sales_item = 0
		item.description = "Release of retention held on a subcontractor purchase order"
		item.insert(ignore_permissions=True)
	else:
		is_purchase_item = frappe.db.get_value("Item", RETENTION_RELEASE_ITEM, "is_purchase_item")
		if not is_purchase_item:
			frappe.db.set_value("Item", RETENTION_RELEASE_ITEM, "is_purchase_item", 1)
	return RETENTION_RELEASE_ITEM


def _deducted_retention(purchase_order: str) -> float:
	"""Retention deducted on submitted purchase invoices linked to this order."""
	return abs(
		flt(
			frappe.db.sql(
				"""
				SELECT COALESCE(SUM(pii.amount), 0)
				FROM `tabPurchase Invoice Item` pii
				INNER JOIN `tabPurchase Invoice` pi ON pi.name = pii.parent
				WHERE pii.item_code = 'RETENTION-DEDUCTION'
					AND pi.docstatus = 1
					AND pi.name IN (
						SELECT DISTINCT parent
						FROM `tabPurchase Invoice Item`
						WHERE purchase_order = %s
					)
				""",
				purchase_order,
			)[0][0]
		)
	)


def _released_retention(purchase_order: str, exclude_invoice: str | None) -> float:
	"""Net (ex VAT) already released on submitted release invoices for this order."""
	return flt(
		frappe.db.sql(
			"""
			SELECT COALESCE(SUM(pi.net_total), 0)
			FROM `tabPurchase Invoice` pi
			WHERE pi.docstatus = 1
				AND IFNULL(pi.custom_is_retention_release, 0) = 1
				AND pi.name != %s
				AND pi.name IN (
					SELECT DISTINCT parent
					FROM `tabPurchase Invoice Item`
					WHERE purchase_order = %s
				)
			""",
			(exclude_invoice or "", purchase_order),
		)[0][0]
	)
