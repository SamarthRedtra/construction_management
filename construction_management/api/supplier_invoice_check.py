# Copyright (c) 2026, Construction Management
# License: MIT
"""Warn when a supplier's invoice number is already on another Purchase Invoice.

The number is in ``custom_supplier_invoice_no``. ERPNext's own setting ("Check Supplier Invoice Number
Uniqueness") must stay off: it checks ``bill_no``, which is the BOQ Bill link in this system.

It is a warning, not a block: one supplier invoice is sometimes booked as two purchase invoices.
"""

import re

import frappe
from frappe import _
from frappe.utils import flt, getdate

FIELD = "custom_supplier_invoice_no"
# Not real invoice numbers: they repeat every day, so only the same date and amount is suspicious.
PLACEHOLDER = re.compile(r"voucher|online|proforma|cash|nil|na|none")


def normalize(number) -> str:
	"""'INV-001', 'inv 001' and 'INV/001' are the same number."""
	return re.sub(r"[\W_]+", "", str(number or "").lower())


def is_placeholder(key: str) -> bool:
	return "voucher" in key or bool(PLACEHOLDER.fullmatch(key))


def find_duplicates(supplier, number, name=None, grand_total=None, posting_date=None) -> list[dict]:
	"""Draft and submitted invoices of this supplier with the same number, in any company, newest first."""
	key = normalize(number)
	if not supplier or not key:
		return []
	rows = frappe.get_all(
		"Purchase Invoice",
		filters={
			"supplier": supplier,
			"docstatus": ["<", 2],
			"is_return": 0,
			FIELD: ["is", "set"],
			"name": ["!=", name or ""],
		},
		fields=["name", "company", "posting_date", "grand_total", "currency", "status", "docstatus", FIELD],
		order_by="posting_date desc, creation desc",
	)
	rows = [row for row in rows if normalize(row[FIELD]) == key]
	if is_placeholder(key):
		if not flt(grand_total) or not posting_date:
			return []
		rows = [
			row
			for row in rows
			if abs(flt(row.grand_total) - flt(grand_total)) < 0.01 and getdate(row.posting_date) == getdate(posting_date)
		]
	for row in rows:
		row.supplier_invoice_no = row.pop(FIELD)
		row.same_amount = bool(flt(grand_total)) and abs(flt(row.grand_total) - flt(grand_total)) < 0.01
	return rows


@frappe.whitelist(methods=["GET"])
def get_duplicates(
	supplier: str | None = None,
	number: str | None = None,
	name: str | None = None,
	grand_total: float | str | None = None,
	posting_date: str | None = None,
) -> list[dict]:
	if not frappe.has_permission("Purchase Invoice", "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	rows = find_duplicates(supplier, number, name, grand_total, posting_date)[:10]
	for row in rows:
		# The warning must still show, but not the details of an invoice this user cannot open.
		if not frappe.has_permission("Purchase Invoice", "read", doc=row.name):
			row.update({"grand_total": None, "same_amount": False, "restricted": True})
	return rows
