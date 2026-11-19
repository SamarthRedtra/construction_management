# Copyright (c) 2024, Construction Management
# License: MIT

"""BOQ service credit / negative qty on Sales Invoice."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import flt, cint

from construction_management.api.boq_invoice import SO_DEDUCTION_ITEM_CODES

BOQ_QTY_SIGN_EXEMPT_ITEM_CODES = frozenset(
	{"RETENTION-DEDUCTION", "ADVANCE-DEDUCTION", *SO_DEDUCTION_ITEM_CODES}
)


def allow_negative_boq_invoice_qty(company: str) -> bool:
	if not company or not frappe.db.exists("BOQ Settings", company):
		return False
	return bool(
		cint(frappe.db.get_value("BOQ Settings", company, "allow_negative_boq_invoice_qty"))
	)


def invoice_linked_to_pc_or_pi(doc) -> bool:
	return bool(doc.get("custom_payment_certificate") or doc.get("custom_proforma_invoice"))


def _is_non_stock_item(item_code: str | None) -> bool:
	if not item_code:
		return False
	return not cint(frappe.db.get_value("Item", item_code, "is_stock_item"))


def row_is_boq_credit_line(doc, row) -> bool:
	return bool(row.get("boq_item")) and flt(row.qty) < 0


def exempt_from_si_qty_sign_check(doc, row) -> bool:
	item_code = getattr(row, "item_code", None)
	if not item_code:
		return False
	if item_code in BOQ_QTY_SIGN_EXEMPT_ITEM_CODES:
		return True
	variance_item = frappe.get_cached_value("BOQ Settings", doc.company, "varience_item")
	if variance_item and item_code == variance_item:
		return True
	if row_allows_non_return_negative_qty(doc, row):
		return True
	return False


def row_allows_non_return_negative_qty(doc, row) -> bool:
	if doc.get("is_return") or not row.get("boq_item") or flt(row.qty) >= 0:
		return False
	if invoice_linked_to_pc_or_pi(doc):
		return False
	if cint(doc.get("update_stock")):
		return False
	if not _is_non_stock_item(row.item_code):
		return False
	return allow_negative_boq_invoice_qty(doc.company)


def validate_negative_boq_qty(doc) -> None:
	from construction_management.api.boq_ledger import get_to_date_qty

	if doc.doctype != "Sales Invoice":
		return

	for row in doc.get("items") or []:
		if not row.get("boq_item") or flt(row.qty) >= 0:
			continue

		if row.item_code in BOQ_QTY_SIGN_EXEMPT_ITEM_CODES:
			continue

		if invoice_linked_to_pc_or_pi(doc):
			frappe.throw(
				_("Row {0}: Negative BOQ qty is not allowed on invoices linked to a Payment Certificate or Proforma.").format(
					row.idx
				),
				title=_("BOQ Credit Not Allowed"),
			)

		if not doc.get("is_return") and not row_allows_non_return_negative_qty(doc, row):
			frappe.throw(
				_(
					"Row {0}: Negative BOQ service qty requires Is Return or Allow Negative BOQ Invoice Qty in BOQ Settings."
				).format(row.idx),
				title=_("BOQ Credit Not Allowed"),
			)

		if not _is_non_stock_item(row.item_code):
			frappe.throw(
				_("Row {0}: Negative BOQ qty is only supported for non-stock service items.").format(row.idx),
				title=_("BOQ Credit Not Allowed"),
			)

		credit_qty = abs(flt(row.qty))
		billed_qty = flt(get_to_date_qty(row.boq_item))
		if credit_qty > billed_qty + 1e-6:
			frappe.throw(
				_(
					"Row {0}: Credit qty {1} exceeds billed BOQ qty {2} for {3}."
				).format(row.idx, credit_qty, billed_qty, row.boq_item),
				title=_("BOQ Credit Exceeds Billed"),
			)

	validate_combined_so_boq_credit(doc)


def validate_combined_so_boq_credit(doc) -> None:
	"""When combined SO billing is used, cap credit qty by qty already billed on so_detail."""
	if not (doc.get("custom_source_sales_orders") or "").strip():
		return

	from construction_management.api.boq_invoice import get_billed_qty_on_so_detail

	exclude_parent = doc.name if doc.get("name") and not doc.get("__islocal") else None

	for row in doc.get("items") or []:
		if not row.get("boq_item") or flt(row.qty) >= 0 or not row.get("so_detail"):
			continue
		if row.item_code in BOQ_QTY_SIGN_EXEMPT_ITEM_CODES:
			continue

		credit_qty = abs(flt(row.qty))
		billed_on_so = get_billed_qty_on_so_detail(
			row.so_detail, exclude_parent=exclude_parent
		)
		if credit_qty > billed_on_so + 1e-6:
			frappe.throw(
				_(
					"Row {0}: Credit qty {1} exceeds qty already billed on Sales Order line ({2})."
				).format(row.idx, credit_qty, billed_on_so),
				title=_("BOQ Credit Exceeds Billed"),
			)


def ledger_source_for_boq_invoice_row(invoice, item) -> str:
	if invoice.get("is_return") or flt(item.qty) < 0:
		return "Reversal"
	return "Invoice"