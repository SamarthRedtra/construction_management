# Copyright (c) 2026, Construction Management
# License: MIT

"""Collection Manager data — unified PI → PC → TI → payment rows (shared with Project SOA backend)."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, add_months, cint, flt, getdate, today

COLLECTION_ROW_KEYS = (
	"sr_no",
	"invoice_no",
	"client_name",
	"pm_engg",
	"workdone",
	"pi_amount",
	"pi_date",
	"pc_date",
	"pc_amt",
	"ti_date",
	"ti_amt",
	"due_date",
	"payment_mode",
	"payment_date",
	"cheque_no",
	"remarks",
)


def get_collection_portfolio(company: str, filters: dict | None = None) -> list[dict]:
	"""Summary row per active project in a company."""
	if not company:
		frappe.throw(_("Company is required"))

	filters = filters or {}
	conditions = ["p.company = %(company)s", "IFNULL(p.status, '') != 'Completed'"]
	values = {"company": company}

	if filters.get("customer"):
		conditions.append("p.customer = %(customer)s")
		values["customer"] = filters["customer"]

	projects = frappe.db.sql(
		f"""
		SELECT p.name, p.project_name, p.customer, p.custom_project_engineer
		FROM `tabProject` p
		WHERE {" AND ".join(conditions)}
		ORDER BY p.project_name ASC, p.name ASC
		""",
		values,
		as_dict=True,
	)
	if not projects:
		return []

	customer_map = _customer_name_map([p.customer for p in projects if p.customer])
	engineer_map = _employee_name_map([p.custom_project_engineer for p in projects if p.custom_project_engineer])

	portfolio = []
	for project in projects:
		detail = get_collection_project_rows(project.name, include_follow_ups=False)
		summary = detail.get("summary") or {}
		portfolio.append({
			"project": project.name,
			"project_name": project.project_name or project.name,
			"client_name": customer_map.get(project.customer) or project.customer or "",
			"pm_engg": engineer_map.get(project.custom_project_engineer) or "",
			"pi_count": summary.get("pi_count", 0),
			"pi_total": flt(summary.get("pi_raised")),
			"pc_count": summary.get("pc_count", 0),
			"pc_certified": flt(summary.get("pc_certified")),
			"ti_billed": flt(summary.get("ti_billed")),
			"collected": flt(summary.get("collected")),
			"pending": flt(summary.get("pending")),
			"overdue_count": summary.get("overdue_count", 0),
			"overdue_amount": flt(summary.get("overdue_amount")),
			"last_follow_up_status": summary.get("last_follow_up_status") or "",
		})

	return portfolio


def get_collection_invoice_portfolio(company: str, filters: dict | None = None) -> list[dict]:
	"""Return one collection row per submitted Sales Order/proforma."""
	if not company:
		frappe.throw(_("Company is required"))
	from construction_management.api.collection_register import build_collection_register

	return build_collection_register(company, filters or {})


def _collection_filter_date(row: dict):
	"""Use the Sales Order/proforma date before the later Tax Invoice date."""
	return row.get("pi_date") or row.get("ti_date")


def _date_matches_filters(document_date, filters: dict) -> bool:
	if filters.get("from_date") and (
		not document_date or getdate(document_date) < getdate(filters["from_date"])
	):
		return False
	if filters.get("to_date") and (
		not document_date or getdate(document_date) > getdate(filters["to_date"])
	):
		return False
	return True


def _consolidate_project_collection_rows(
	rows: list[dict], filters: dict, allocations: dict | None = None
) -> list[dict]:
	"""Keep proforma SO rows and merge linked Tax Invoices into them (Register).

	Hiding converted proformas belongs only in Expected Payments.
	"""
	proforma_rows = {
		row.get("reference_name"): row
		for row in rows
		if row.get("reference_doctype") == "Sales Order"
	}
	tax_invoice_rows = [
		row for row in rows if row.get("reference_doctype") == "Sales Invoice"
	]
	if allocations is None:
		allocations = _get_invoice_sales_order_allocations(
			[row.get("reference_name") for row in tax_invoice_rows]
		)

	for row in proforma_rows.values():
		_prepare_proforma_collection_row(row)

	unlinked_rows = []
	for invoice_row in tax_invoice_rows:
		linked_to_visible_proforma = False
		for sales_order, allocation in allocations.get(invoice_row.get("reference_name"), {}).items():
			proforma_row = proforma_rows.get(sales_order)
			if not proforma_row:
				continue
			_merge_tax_invoice_into_proforma(proforma_row, invoice_row, allocation)
			linked_to_visible_proforma = True

		if not allocations.get(invoice_row.get("reference_name")) and _date_matches_filters(
			invoice_row.get("ti_date"), filters
		):
			unlinked_rows.append(_as_unlinked_tax_invoice_row(invoice_row))
		elif not linked_to_visible_proforma:
			# Linked to an SO outside the selected period: belongs to that Proforma month.
			continue

	for row in proforma_rows.values():
		_set_conversion_status(row)
	return [*proforma_rows.values(), *unlinked_rows]


def _prepare_proforma_collection_row(row: dict) -> None:
	row["row_group"] = "proforma"
	row["tax_invoice_no"] = ""
	row["tax_invoices"] = []
	row["conversion_status"] = "Not Converted"
	row["invoiced_net_amount"] = 0.0
	row["proforma_net_amount"] = flt(row.get("proforma_net_amount") or row.get("pi_amount"))
	row["ti_amt"] = 0.0
	row["ti_date"] = None


def _merge_tax_invoice_into_proforma(
	proforma_row: dict, invoice_row: dict, allocation: dict
) -> None:
	invoice_name = invoice_row.get("reference_name")
	allocated_amount = flt(allocation.get("allocated_grand_total"))
	proforma_row["tax_invoices"].append(
		{
			"name": invoice_name,
			"posting_date": invoice_row.get("ti_date"),
			"allocated_amount": allocated_amount,
		}
	)
	proforma_row["tax_invoice_no"] = ", ".join(
		invoice["name"] for invoice in proforma_row["tax_invoices"]
	)
	proforma_row["ti_amt"] = flt(proforma_row.get("ti_amt")) + allocated_amount
	proforma_row["invoiced_net_amount"] = flt(proforma_row.get("invoiced_net_amount")) + flt(
		allocation.get("linked_net_amount")
	)
	proforma_row["ti_date"] = _latest_date(
		proforma_row.get("ti_date"), invoice_row.get("ti_date")
	)
	if not proforma_row.get("collection_due_date"):
		proforma_row["due_date"] = _latest_date(
			proforma_row.get("due_date"), invoice_row.get("due_date")
		)

	_merge_payment_display(proforma_row, invoice_row)
	_copy_invoice_pc_fallback(proforma_row, invoice_row)
	proforma_row["is_advance"] = cint(proforma_row.get("is_advance")) or cint(
		invoice_row.get("is_advance")
	)
	proforma_row["is_retention_release"] = cint(proforma_row.get("is_retention_release")) or cint(
		invoice_row.get("is_retention_release")
	)


def _merge_payment_display(proforma_row: dict, invoice_row: dict) -> None:
	proforma_row["payment_date"] = _latest_date(
		proforma_row.get("payment_date"), invoice_row.get("payment_date")
	)
	for fieldname in ("payment_mode", "cheque_no"):
		values = []
		for value in (proforma_row.get(fieldname), invoice_row.get(fieldname)):
			for part in str(value or "").split(","):
				part = part.strip()
				if part and part not in values:
					values.append(part)
		proforma_row[fieldname] = ", ".join(values)


def _copy_invoice_pc_fallback(proforma_row: dict, invoice_row: dict) -> None:
	for fieldname in (
		"payment_certificate",
		"pc_date",
		"pc_amt",
		"pc_attachment",
		"follow_up_name",
		"follow_up_status",
		"follow_up_attachment",
	):
		if not proforma_row.get(fieldname) and invoice_row.get(fieldname):
			proforma_row[fieldname] = invoice_row[fieldname]
	if not proforma_row.get("remarks") and invoice_row.get("remarks"):
		proforma_row["remarks"] = invoice_row["remarks"]


def _latest_date(first, second):
	if not first:
		return second
	if not second:
		return first
	return max(getdate(first), getdate(second))


def _set_conversion_status(row: dict) -> None:
	if not row.get("tax_invoices"):
		row["conversion_status"] = "Not Converted"
		return

	proforma_net = flt(row.get("proforma_net_amount"))
	invoiced_net = flt(row.get("invoiced_net_amount"))
	tolerance = max(0.01, abs(proforma_net) * 0.00001)
	row["conversion_status"] = "Converted"
	if proforma_net and invoiced_net + tolerance < proforma_net:
		row["conversion_status"] = "Partially Converted"


def _as_unlinked_tax_invoice_row(row: dict) -> dict:
	row = dict(row)
	row["row_group"] = "unlinked_tax_invoice"
	row["conversion_status"] = "No Proforma Link"
	row["tax_invoice_no"] = row.get("reference_name") or row.get("invoice_no")
	row["tax_invoices"] = [
		{
			"name": row["tax_invoice_no"],
			"posting_date": row.get("ti_date"),
			"allocated_amount": flt(row.get("ti_amt")),
		}
	]
	row["document_type"] = "Unlinked Tax Invoice"
	return row


def _get_invoice_sales_order_allocations(
	invoice_names: list[str],
) -> dict[str, dict[str, dict]]:
	invoice_names = list({name for name in invoice_names if name})
	if not invoice_names:
		return {}

	has_source_orders = _has_source_sales_orders_column()
	invoice_fields = ["name", "grand_total", "net_total", "custom_sales_order"]
	if has_source_orders:
		invoice_fields.append("custom_source_sales_orders")
	invoices = {
		row.name: row
		for row in frappe.get_all(
			"Sales Invoice",
			filters={"name": ("in", invoice_names), "docstatus": 1},
			fields=invoice_fields,
		)
	}
	weights: dict[str, dict[str, float]] = {}
	for item in frappe.get_all(
		"Sales Invoice Item",
		filters={
			"parent": ("in", invoice_names),
			"docstatus": 1,
			"sales_order": ("is", "set"),
		},
		fields=["parent", "sales_order", "net_amount"],
	):
		invoice_weights = weights.setdefault(item.parent, {})
		invoice_weights[item.sales_order] = flt(invoice_weights.get(item.sales_order)) + flt(
			item.net_amount
		)

	source_orders = {
		name: _parse_source_sales_orders(invoice.get("custom_source_sales_orders"))
		for name, invoice in invoices.items()
	}
	source_order_totals = _sales_order_net_totals(
		{order for orders in source_orders.values() for order in orders}
	)

	result = {}
	for invoice_name, invoice in invoices.items():
		listed_sources = source_orders[invoice_name]
		# Single-SO TI: put the full grand_total on custom_sales_order even if stray
		# item.sales_order links point at other orders (not a formal combined TI).
		if not listed_sources and invoice.custom_sales_order:
			invoice_weights = {
				invoice.custom_sales_order: flt(invoice.net_total) or flt(invoice.grand_total)
			}
		else:
			invoice_weights = {
				sales_order: amount
				for sales_order, amount in weights.get(invoice_name, {}).items()
				if amount > 0
			}
			# A combined invoice edited after creation can lose item links to some source orders.
			if any(order not in invoice_weights for order in listed_sources):
				invoice_weights = {
					order: source_order_totals[order]
					for order in listed_sources
					if source_order_totals.get(order, 0) > 0
				} or invoice_weights
			if not invoice_weights and invoice.custom_sales_order:
				invoice_weights[invoice.custom_sales_order] = flt(invoice.net_total) or flt(
					invoice.grand_total
				)
		if not invoice_weights:
			continue

		# Credit notes carry negative totals: weight by magnitude so the full (negative)
		# grand_total still lands on the linked Sales Order. Zero-weight orders get no
		# allocation and are skipped instead of raising KeyError.
		allocated_totals = _allocate_invoice_total(
			flt(invoice.grand_total),
			{order: abs(flt(weight)) for order, weight in invoice_weights.items()},
		)
		if not allocated_totals:
			continue
		result[invoice_name] = {
			sales_order: {
				"linked_net_amount": invoice_weights[sales_order],
				"allocated_grand_total": allocated_total,
			}
			for sales_order, allocated_total in allocated_totals.items()
		}
	return result


def _has_source_sales_orders_column() -> bool:
	return frappe.db.has_column("Sales Invoice", "custom_source_sales_orders")


def _parse_source_sales_orders(value: str | None) -> list[str]:
	return [name.strip() for name in (value or "").split(",") if name.strip()]


def _sales_order_net_totals(order_names: set[str]) -> dict[str, float]:
	if not order_names:
		return {}
	return {
		row.name: flt(row.net_total)
		for row in frappe.get_all(
			"Sales Order",
			filters={"name": ("in", list(order_names)), "docstatus": 1},
			fields=["name", "net_total"],
			limit_page_length=0,
		)
	}


def _allocate_invoice_total(
	grand_total: float, weights: dict[str, float]
) -> dict[str, float]:
	positive_weights = {
		key: flt(value) for key, value in weights.items() if flt(value) > 0
	}
	weight_total = sum(positive_weights.values())
	if not weight_total:
		return {}

	allocations = {}
	allocated = 0.0
	items = list(positive_weights.items())
	for index, (key, weight) in enumerate(items):
		if index == len(items) - 1:
			amount = flt(grand_total) - allocated
		else:
			amount = flt(flt(grand_total) * weight / weight_total, 3)
			allocated += amount
		allocations[key] = flt(amount, 3)
	return allocations


def _get_unlinked_tax_invoices_without_project(company: str, filters: dict) -> list[dict]:
	conditions = [
		"si.company = %(company)s",
		"si.docstatus = 1",
		"IFNULL(si.custom_is_proforma, 0) = 0",
		"IFNULL(si.project, '') = ''",
		"IFNULL(si.custom_sales_order, '') = ''",
		"""NOT EXISTS (
			SELECT 1 FROM `tabSales Invoice Item` sii
			WHERE sii.parent = si.name AND IFNULL(sii.sales_order, '') != ''
		)""",
	]
	values = {"company": company}
	if filters.get("customer"):
		conditions.append("si.customer = %(customer)s")
		values["customer"] = filters["customer"]
	if filters.get("from_date"):
		conditions.append("si.posting_date >= %(from_date)s")
		values["from_date"] = filters["from_date"]
	if filters.get("to_date"):
		conditions.append("si.posting_date <= %(to_date)s")
		values["to_date"] = filters["to_date"]
	advance_field = ", IFNULL(si.custom_is_advanced, 0) AS is_advance" if frappe.db.has_column("Sales Invoice", "custom_is_advanced") else ", 0 AS is_advance"

	invoices = frappe.db.sql(
		f"""
		SELECT si.name, si.customer, COALESCE(c.customer_name, si.customer) AS client_name,
			si.posting_date, si.grand_total, si.due_date, si.remarks{advance_field}
		FROM `tabSales Invoice` si
		LEFT JOIN `tabCustomer` c ON c.name = si.customer
		WHERE {' AND '.join(conditions)}
		ORDER BY si.posting_date DESC, si.name DESC
		""",
		values,
		as_dict=True,
	)
	payments = _payment_aggregate("Sales Invoice", [invoice.name for invoice in invoices])
	cheques = _batch_pdc_map([invoice.name for invoice in invoices])
	rows = []
	for invoice in invoices:
		payment = payments.get(("Sales Invoice", invoice.name)) or {}
		row = _shape_collection_row(
			project="",
			reference_doctype="Sales Invoice",
			reference_name=invoice.name,
			invoice_no=invoice.name,
			stage="Tax Invoice",
			client_name=invoice.client_name or "",
			pm_engg="",
			workdone="",
			ti_date=invoice.posting_date,
			ti_amt=flt(invoice.grand_total),
			due_date=invoice.due_date,
			payment_mode=payment.get("mode_of_payment") or "",
			payment_date=payment.get("payment_date"),
			cheque_no=payment.get("reference_no") or "",
			remarks=invoice.remarks or "",
		)
		row["is_advance"] = cint(invoice.is_advance)
		rows.append(_as_unlinked_tax_invoice_row(row))
	_apply_batch_pdc_overlay(rows, cheques)
	_apply_overdue_rules(rows)
	return rows


def get_collection_expected_payments(company: str, filters: dict | None = None) -> dict:
	"""Return a rolling three-month forecast of tax invoices and unbilled orders.

	Each invoice lands in the month it is actually expected to be paid: its post-dated
	cheque date, else its SOA follow-up collection due date, else the project's overdue
	terms, else the invoice due date. Anything expected before the first month rolls into it.
	"""
	if not company:
		frappe.throw(_("Company is required"))
	filters = filters or {}
	anchor = getdate(today()).replace(day=1)
	months = [getdate(add_months(anchor, offset)).replace(day=1) for offset in range(3)]
	end_date = getdate(add_days(getdate(add_months(months[-1], 1)).replace(day=1), -1))
	conditions = [
		"si.company = %(company)s",
		"si.docstatus = 1",
		"si.outstanding_amount > 0",
	]
	if frappe.db.has_column("Sales Invoice", "custom_is_proforma"):
		conditions.append("IFNULL(si.custom_is_proforma, 0) = 0")
	values = {"company": company}
	if filters.get("customer"):
		conditions.append("si.customer = %(customer)s")
		values["customer"] = filters["customer"]
	basis_field = (
		"p.custom_collection_overdue_basis"
		if frappe.db.has_column("Project", "custom_collection_overdue_basis")
		else "'Tax Invoice'"
	)
	days_field = (
		"p.custom_collection_overdue_days"
		if frappe.db.has_column("Project", "custom_collection_overdue_days")
		else "0"
	)
	entries = frappe.db.sql(
		f"""
		SELECT si.customer, COALESCE(c.customer_name, si.customer) AS customer_name,
			si.name AS invoice, si.project, COALESCE(p.project_name, si.project) AS project_name,
			si.due_date, si.posting_date, si.outstanding_amount,
			{basis_field} AS overdue_basis, {days_field} AS overdue_days
		FROM `tabSales Invoice` si
		LEFT JOIN `tabCustomer` c ON c.name = si.customer
		LEFT JOIN `tabProject` p ON p.name = si.project
		WHERE {' AND '.join(conditions)}
		""",
		values,
		as_dict=True,
	)
	lookups = _expected_payment_lookups([entry.invoice for entry in entries], company)
	by_customer = {}
	for entry in entries:
		# Active PDC already secures collection; keep it out of the pending forecast.
		if lookups["cheque_dates"].get(entry.invoice):
			continue
		expected_date, basis = _expected_payment_date(entry, lookups)
		_add_expected_payment(by_customer, entry, anchor, end_date, expected_date, {
			"doctype": "Sales Invoice",
			"invoice": entry.invoice,
			"customer": entry.customer,
			"sales_orders": [
				{"name": name, "project": (lookups.get("sales_order_projects") or {}).get(name) or ""}
				for name in lookups["invoice_sales_orders"].get(entry.invoice, [])
			],
			"due_date": entry.due_date,
			"basis": basis,
			"outstanding_amount": flt(entry.outstanding_amount),
		})
	for order in _expected_proforma_entries(company, filters.get("customer")):
		expected_date, basis = _expected_proforma_date(order)
		_add_expected_payment(by_customer, order, anchor, end_date, expected_date, {
			"doctype": "Sales Order",
			"invoice": order.name,
			"customer": order.customer,
			"sales_orders": [],
			"due_date": None,
			"basis": basis,
			"outstanding_amount": order.unbilled_amount,
		})
	rows = sorted(by_customer.values(), key=lambda row: row["customer_name"] or row["customer"])
	return {"months": [{"key": month.isoformat(), "label": month.strftime("%b %Y")} for month in months], "rows": rows}


def _add_expected_payment(by_customer, entry, anchor, end_date, expected_date, detail):
	if not expected_date or expected_date > end_date or flt(detail["outstanding_amount"]) <= 0:
		return
	customer_name = (entry.customer_name or entry.customer or "").strip()
	row = by_customer.setdefault(customer_name.casefold(), {
		"customer": entry.customer, "customer_name": customer_name,
		"customer_ids": [], "amounts": {}, "details": {},
	})
	if entry.customer not in row["customer_ids"]:
		row["customer_ids"].append(entry.customer)
	expected_month = expected_date.replace(day=1)
	month_key = max(expected_month, anchor).isoformat()
	row["amounts"][month_key] = flt(row["amounts"].get(month_key)) + flt(detail["outstanding_amount"])
	row["details"].setdefault(month_key, []).append({
		**detail, "project": entry.project or "",
		"project_name": entry.project_name or entry.project or "",
		"expected_date": expected_date, "carried_forward": expected_month < anchor,
	})


def _expected_proforma_entries(company: str, customer: str | None) -> list:
	filters = {"company": company, "docstatus": 1}
	if customer:
		filters["customer"] = customer
	orders = frappe.get_all("Sales Order", filters=filters,
		fields=["name", "customer", "project", "transaction_date", "grand_total", "advance_paid", "status"],
		limit_page_length=0)
	orders = [order for order in orders if order.status not in {"Closed", "Cancelled"}]
	if not orders:
		return []
	names = [order.name for order in orders]
	linked_invoices = _linked_invoice_names_for_orders(company, names)
	allocations = _get_invoice_sales_order_allocations(linked_invoices)
	# Any linked tax invoice (even partial) removes the proforma from Expected Payments.
	orders_with_ti = {
		order_name
		for invoice_allocations in allocations.values()
		for order_name in invoice_allocations
	}
	project_names = list({order.project for order in orders if order.project})
	project_fields = ["name", "project_name"]
	if frappe.db.has_column("Project", "custom_collection_overdue_days"):
		project_fields.append("custom_collection_overdue_days")
	projects = {row.name: row for row in frappe.get_all("Project",
		filters={"name": ["in", project_names], "company": company},
		fields=project_fields, limit_page_length=0)} if project_names else {}
	customer_names = _customer_name_map([order.customer for order in orders])
	follow_ups = _expected_order_follow_ups(names)
	result = []
	for order in orders:
		if order.name in orders_with_ti:
			continue
		# ERPNext's advance_paid is the balance still attached to this order, after invoice allocations.
		remaining = max(0, flt(order.grand_total) - flt(order.advance_paid))
		if not remaining:
			continue
		project = projects.get(order.project)
		order.customer_name = customer_names.get(order.customer) or order.customer
		order.project_name = project.project_name if project else (order.project or "")
		order.overdue_days = cint(project.get("custom_collection_overdue_days")) if project else 0
		order.follow_up_date = follow_ups.get(order.name)
		order.unbilled_amount = remaining
		result.append(order)
	return result


def _linked_invoice_names_for_orders(company: str, order_names: list[str]) -> list[str]:
	item_links = frappe.get_all("Sales Invoice Item",
		filters={"sales_order": ["in", order_names], "docstatus": 1}, fields=["parent"], limit_page_length=0)
	header_links = frappe.get_all("Sales Invoice",
		filters={"company": company, "docstatus": 1, "custom_sales_order": ["in", order_names]},
		fields=["name"], limit_page_length=0)
	invoice_names = {row.parent for row in item_links} | {row.name for row in header_links}
	if _has_source_sales_orders_column():
		wanted = set(order_names)
		invoice_names |= {
			row.name
			for row in frappe.get_all("Sales Invoice",
				filters={"company": company, "docstatus": 1, "custom_source_sales_orders": ["is", "set"]},
				fields=["name", "custom_source_sales_orders"], limit_page_length=0)
			if wanted.intersection(_parse_source_sales_orders(row.custom_source_sales_orders))
		}
	if not invoice_names:
		return []
	invoice_filters = {"name": ["in", list(invoice_names)], "company": company, "docstatus": 1}
	fields = ["name"]
	if frappe.db.has_column("Sales Invoice", "custom_is_proforma"):
		fields.append("custom_is_proforma")
	return [row.name for row in frappe.get_all("Sales Invoice", filters=invoice_filters,
		fields=fields, limit_page_length=0) if not cint(row.get("custom_is_proforma"))]


def _expected_order_follow_ups(order_names: list[str]) -> dict[str, str]:
	if not frappe.db.table_exists("Project SOA Follow Up"):
		return {}
	latest = {}
	for row in frappe.get_all("Project SOA Follow Up",
		filters={"reference_doctype": "Sales Order", "reference_name": ["in", order_names],
			"collection_due_date": ["is", "set"]},
		fields=["reference_name", "collection_due_date"], order_by="creation asc", limit_page_length=0):
		latest[row.reference_name] = row.collection_due_date
	return latest


def _expected_proforma_date(order):
	if order.follow_up_date:
		return getdate(order.follow_up_date), _("Follow-up")
	if order.transaction_date and order.overdue_days > 0:
		return getdate(add_days(getdate(order.transaction_date), order.overdue_days)), _("Project terms")
	return (getdate(order.transaction_date), _("Sales Order date")) if order.transaction_date else (None, "")


def _expected_payment_date(entry, lookups: dict):
	"""Pick the date an invoice is expected to be paid, and say which rule gave it."""
	invoice = entry.invoice
	if lookups["cheque_dates"].get(invoice):
		return getdate(lookups["cheque_dates"][invoice]), _("Cheque")

	date_links = lookups.get("forecast_sales_orders", lookups["invoice_sales_orders"])
	sales_orders = date_links.get(invoice) or []
	follow_up = lookups["follow_up_dates"].get(invoice) or next(
		(lookups["follow_up_dates"][so] for so in sales_orders if lookups["follow_up_dates"].get(so)), None
	)
	if follow_up:
		return getdate(follow_up), _("Follow-up")

	days = cint(entry.get("overdue_days"))
	if days > 0:
		if entry.get("overdue_basis") == "Proforma Invoice":
			base_date = next(
				(lookups["sales_order_dates"][so] for so in sales_orders if lookups["sales_order_dates"].get(so)), None
			)
		else:
			base_date = entry.get("due_date") or entry.get("posting_date")
		if base_date:
			return getdate(add_days(getdate(base_date), days)), _("Project terms")

	base_date = entry.get("due_date") or entry.get("posting_date")
	return (getdate(base_date), _("Invoice due date")) if base_date else (None, "")


def _expected_payment_lookups(invoice_names: list[str], company: str | None = None) -> dict:
	"""Batch-load cheque dates, follow-up dates and Sales Order links for the invoices."""
	lookups = {"cheque_dates": {}, "follow_up_dates": {}, "invoice_sales_orders": {}, "forecast_sales_orders": {},
		"sales_order_dates": {}, "sales_order_projects": {}}
	if not invoice_names:
		return lookups

	lookups["invoice_sales_orders"] = _invoice_sales_order_links(invoice_names)
	lookups["forecast_sales_orders"] = {
		invoice: list(orders) for invoice, orders in _get_invoice_sales_order_allocations(invoice_names).items()
	}
	sales_orders = sorted({so for orders in lookups["invoice_sales_orders"].values() for so in orders})
	if sales_orders:
		order_filters = {"name": ("in", sales_orders)}
		if company:
			order_filters["company"] = company
		for order in frappe.get_all("Sales Order", filters=order_filters, fields=["name", "transaction_date", "project"]):
			lookups["sales_order_dates"][order.name] = order.transaction_date
			lookups["sales_order_projects"][order.name] = order.project
		lookups["invoice_sales_orders"] = {
			invoice: [name for name in names if name in lookups["sales_order_dates"]]
			for invoice, names in lookups["invoice_sales_orders"].items()
		}
		lookups["forecast_sales_orders"] = {
			invoice: [name for name in names if name in lookups["sales_order_dates"]]
			for invoice, names in lookups["forecast_sales_orders"].items()
		}
		sales_orders = sorted(lookups["sales_order_dates"])

	if frappe.db.table_exists("Project SOA Follow Up"):
		# the latest follow-up that set a collection due date wins
		for follow_up in frappe.get_all(
			"Project SOA Follow Up",
			filters={"reference_name": ("in", [*invoice_names, *sales_orders]), "collection_due_date": ("is", "set")},
			fields=["reference_name", "collection_due_date"],
			order_by="creation asc",
		):
			lookups["follow_up_dates"][follow_up.reference_name] = follow_up.collection_due_date

	for invoice, cheque in _batch_pdc_map(invoice_names).items():
		if cheque.get("reference_date"):
			lookups["cheque_dates"][invoice] = cheque["reference_date"]
	return lookups


def _invoice_sales_order_links(invoice_names: list[str]) -> dict[str, list[str]]:
	"""Read every explicit invoice header and item link, including zero-value items."""
	links: dict[str, list[str]] = {name: [] for name in invoice_names}
	for row in frappe.get_all("Sales Invoice", filters={"name": ("in", invoice_names), "docstatus": 1},
		fields=["name", "custom_sales_order"], limit_page_length=0):
		if row.custom_sales_order:
			links[row.name].append(row.custom_sales_order)
	for row in frappe.get_all("Sales Invoice Item", filters={"parent": ("in", invoice_names),
			"docstatus": 1, "sales_order": ("is", "set")},
		fields=["parent", "sales_order"], order_by="parent, idx", limit_page_length=0):
		if row.sales_order and row.sales_order not in links[row.parent]:
			links[row.parent].append(row.sales_order)
	return links


def _batch_pdc_map(invoice_names: list[str]) -> dict[str, dict]:
	"""Match the newest active cheque per invoice with one company-scoped lookup."""
	if not invoice_names or not frappe.db.table_exists("Post Dated Cheques"):
		return {}
	rows = frappe.db.sql(
		"""SELECT ref.reference_name, pdc.reference_date, pdc.reference_no
		FROM `tabPDC Invoice Reference` ref
		JOIN `tabPost Dated Cheques` pdc ON pdc.name = ref.parent
		WHERE ref.reference_doctype = 'Sales Invoice'
		AND ref.reference_name IN %(invoice_names)s
		AND ref.parenttype = 'Post Dated Cheques'
		AND ref.parentfield = 'invoice_references'
		AND pdc.docstatus = 1 AND IFNULL(pdc.status, '') != 'Cancelled'
		ORDER BY ref.reference_name, pdc.reference_date DESC, pdc.name DESC""",
		{"invoice_names": tuple(invoice_names)}, as_dict=True,
	)
	return {row.reference_name: row for row in reversed(rows)}


def get_collection_project_rows(project: str, include_follow_ups: bool = True) -> dict:
	"""Full collection detail for one project."""
	if not project:
		frappe.throw(_("Project is required"))

	fields = ["name", "project_name", "customer", "company", "custom_project_engineer"]
	if frappe.db.has_column("Project", "custom_collection_overdue_basis"):
		fields.append("custom_collection_overdue_basis")
	if frappe.db.has_column("Project", "custom_collection_overdue_days"):
		fields.append("custom_collection_overdue_days")

	project_doc = frappe.db.get_value(
		"Project",
		project,
		fields,
		as_dict=True,
	)
	if not project_doc:
		frappe.throw(_("Project {0} not found").format(project))

	client_name = ""
	if project_doc.customer:
		client_name = frappe.db.get_value("Customer", project_doc.customer, "customer_name") or project_doc.customer

	pm_engg = ""
	if project_doc.custom_project_engineer:
		pm_engg = frappe.db.get_value("Employee", project_doc.custom_project_engineer, "employee_name") or project_doc.custom_project_engineer

	workdone = project_doc.project_name or project.name
	overdue_settings = {
		"basis": project_doc.get("custom_collection_overdue_basis") or "Tax Invoice",
		"days": cint(project_doc.get("custom_collection_overdue_days")),
	}
	raw_rows = _build_collection_cycles(project, client_name, pm_engg, workdone)
	follow_ups = []
	if include_follow_ups:
		from construction_management.construction_management.page.project_soa.project_soa import (
			get_project_soa_follow_ups,
		)

		follow_ups = get_project_soa_follow_ups(project)

	_apply_follow_up_overlay(raw_rows, follow_ups)
	from construction_management.api.collection_pc_override import merge_collection_pc_overlays

	merge_collection_pc_overlays(raw_rows, follow_ups)
	_apply_pdc_overlay(raw_rows)
	_apply_overdue_rules(raw_rows, overdue_settings)

	for idx, row in enumerate(raw_rows, start=1):
		row["sr_no"] = idx

	summary = _build_collection_summary(project, raw_rows, follow_ups)

	return {
		"project": {
			"name": project,
			"project_name": project_doc.project_name or project,
			"client_name": client_name,
			"pm_engg": pm_engg,
			"company": project_doc.company,
		},
		"summary": summary,
		"rows": raw_rows,
		"follow_ups": follow_ups,
	}


def _build_collection_cycles(project: str, client_name: str, pm_engg: str, workdone: str) -> list[dict]:
	rows: list[dict] = []

	has_proforma_flag = frappe.db.has_column("Sales Invoice", "custom_is_proforma")
	has_pf_link = frappe.db.has_column("Sales Invoice", "custom_proforma_invoice")
	has_so_link = frappe.db.has_column("Sales Invoice", "custom_sales_order")
	has_pc_link = frappe.db.has_column("Sales Invoice", "custom_payment_certificate")
	has_advance_flag = frappe.db.has_column("Sales Invoice", "custom_is_advanced")

	proforma_sql = "AND IFNULL(si.custom_is_proforma, 0) = 0" if has_proforma_flag else ""
	extra_fields = ""
	if has_pf_link:
		extra_fields += ", IFNULL(si.custom_proforma_invoice, '') AS custom_proforma_invoice"
	else:
		extra_fields += ", '' AS custom_proforma_invoice"
	if has_so_link:
		extra_fields += ", IFNULL(si.custom_sales_order, '') AS custom_sales_order"
	else:
		extra_fields += ", '' AS custom_sales_order"
	if has_pc_link:
		extra_fields += ", IFNULL(si.custom_payment_certificate, '') AS custom_payment_certificate"
	else:
		extra_fields += ", '' AS custom_payment_certificate"
	if has_advance_flag:
		extra_fields += ", IFNULL(si.custom_is_advanced, 0) AS custom_is_advanced"
	else:
		extra_fields += ", 0 AS custom_is_advanced"

	si_list = frappe.db.sql(
		f"""
		SELECT
			si.name,
			si.posting_date AS ti_date,
			si.grand_total AS ti_amt,
			si.due_date,
			si.remarks
			{extra_fields}
		FROM `tabSales Invoice` si
		WHERE si.docstatus = 1
		  AND si.project = %(project)s
		  {proforma_sql}
		ORDER BY si.posting_date ASC, si.name ASC
		""",
		{"project": project},
		as_dict=True,
	)

	standard_so_by_invoice = _get_standard_sales_order_links([row.name for row in si_list])
	proforma_names = {r.custom_proforma_invoice for r in si_list if r.custom_proforma_invoice}
	so_names = {r.custom_sales_order for r in si_list if r.custom_sales_order}
	so_names.update(standard_so_by_invoice.values())
	pc_names = {r.custom_payment_certificate for r in si_list if r.custom_payment_certificate}

	pfi_map = {}
	if proforma_names:
		for d in frappe.get_all(
			"Sales Invoice",
			filters={"name": ("in", list(proforma_names))},
			fields=["name", "posting_date", "grand_total"],
		):
			pfi_map[d.name] = d
		for d in frappe.get_all(
			"Proforma Invoice",
			filters={"name": ("in", list(proforma_names))},
			fields=["name", "posting_date", "amount"],
		):
			pfi_map.setdefault(
				d.name,
				frappe._dict({"posting_date": d.posting_date, "grand_total": d.amount, "amount": d.amount}),
			)

	so_map = {}
	if so_names:
		for d in frappe.get_all(
			"Sales Order",
			filters={"name": ("in", list(so_names))},
			fields=["name", "transaction_date", "grand_total"],
		):
			so_map[d.name] = d

	pc_map = {}
	if pc_names:
		pc_fields = ["name", "posting_date", "accepted_amount", "grand_total", "proforma_amount", "remarks"]
		if frappe.db.has_column("Payment Certificate", "custom_certificate_date"):
			pc_fields.append("custom_certificate_date")
		for d in frappe.get_all(
			"Payment Certificate",
			filters={"name": ("in", list(pc_names))},
			fields=pc_fields,
		):
			pc_map[d.name] = d

	pay_map = _payment_aggregate("Sales Invoice", [r.name for r in si_list])

	for si in si_list:
		pi_amount = None
		pi_date = None
		sales_order = si.custom_sales_order or standard_so_by_invoice.get(si.name)
		if si.custom_proforma_invoice and si.custom_proforma_invoice in pfi_map:
			pf = pfi_map[si.custom_proforma_invoice]
			pi_amount = flt(pf.grand_total or pf.get("amount"))
			pi_date = pf.posting_date
		elif sales_order and sales_order in so_map:
			so = so_map[sales_order]
			pi_amount = flt(so.grand_total)
			pi_date = so.transaction_date

		pc_date = None
		pc_amt = None
		pc_remarks = ""
		if si.custom_payment_certificate and si.custom_payment_certificate in pc_map:
			pc = pc_map[si.custom_payment_certificate]
			pc_date = _pc_display_date(pc)
			pc_amt = flt(pc.accepted_amount) or flt(pc.grand_total) or flt(pc.proforma_amount)
			pc_remarks = pc.remarks or ""

		pay = pay_map.get(("Sales Invoice", si.name)) or {}
		collection_row = _shape_collection_row(
			project=project,
			reference_doctype="Sales Invoice",
			reference_name=si.name,
			invoice_no=si.name,
			stage="Tax Invoice",
			client_name=client_name,
			pm_engg=pm_engg,
			workdone=workdone,
			pi_amount=pi_amount,
			pi_date=pi_date,
			pc_date=pc_date,
			pc_amt=pc_amt,
			ti_date=si.ti_date,
			ti_amt=flt(si.ti_amt),
			due_date=si.due_date,
			payment_mode=pay.get("mode_of_payment") or "",
			payment_date=pay.get("payment_date"),
			cheque_no=pay.get("reference_no") or "",
			remarks=" · ".join(filter(None, [si.remarks, pc_remarks])),
			payment_certificate=si.custom_payment_certificate or "",
		)
		collection_row["is_advance"] = cint(si.custom_is_advanced)
		rows.append(collection_row)

	for pi in frappe.db.get_all(
		"Proforma Invoice",
		filters={"project": project, "docstatus": 1, "status": ["!=", "Converted"]},
		fields=["name", "posting_date", "amount", "remarks"],
		order_by="posting_date asc, name asc",
	):
		rows.append(_shape_collection_row(
			project=project,
			reference_doctype="Proforma Invoice",
			reference_name=pi.name,
			invoice_no=pi.name,
			stage="Proforma Invoice",
			client_name=client_name,
			pm_engg=pm_engg,
			workdone=workdone,
			pi_amount=flt(pi.amount),
			pi_date=pi.posting_date,
			remarks=pi.remarks or "",
		))

	pcs_without_si = frappe.db.sql(
		f"""
		SELECT name, posting_date, sales_order, grand_total, proforma_amount, accepted_amount, remarks
			{', custom_certificate_date' if frappe.db.has_column('Payment Certificate', 'custom_certificate_date') else ", NULL AS custom_certificate_date"}
		FROM `tabPayment Certificate`
		WHERE project = %s
		  AND docstatus IN (0, 1)
		  AND type = 'Sales'
		  AND (tax_invoice IS NULL OR tax_invoice = '')
		ORDER BY posting_date ASC, name ASC
		""",
		project,
		as_dict=True,
	)
	pc_so_names = {pc.sales_order for pc in pcs_without_si if pc.sales_order}

	for pc in pcs_without_si:
		pi_amount = None
		pi_date = None
		if pc.sales_order and pc.sales_order in so_map:
			so = so_map[pc.sales_order]
			pi_amount = flt(so.grand_total)
			pi_date = so.transaction_date
		elif pc.sales_order:
			so_row = frappe.db.get_value(
				"Sales Order", pc.sales_order, ["transaction_date", "grand_total"], as_dict=True
			)
			if so_row:
				pi_amount = flt(so_row.grand_total)
				pi_date = so_row.transaction_date

		pc_amt = flt(pc.accepted_amount) or flt(pc.grand_total) or flt(pc.proforma_amount)
		rows.append(_shape_collection_row(
			project=project,
			reference_doctype="Payment Certificate",
			reference_name=pc.name,
			invoice_no=pc.name,
			stage="Payment Certificate",
			client_name=client_name,
			pm_engg=pm_engg,
			workdone=workdone,
			pi_amount=pi_amount,
			pi_date=pi_date,
			pc_date=_pc_display_date(pc),
			pc_amt=pc_amt,
			remarks=pc.remarks or "",
			payment_certificate=pc.name,
		))

	so_remarks_field = ", remarks" if frappe.db.has_column("Sales Order", "remarks") else ", '' AS remarks"
	for so in frappe.db.sql(
		f"""
		SELECT name, transaction_date, net_total, grand_total{so_remarks_field}
		FROM `tabSales Order`
		WHERE project = %s AND docstatus = 1
		ORDER BY transaction_date ASC, name ASC
		""",
		project,
		as_dict=True,
	):
		if so.name in pc_so_names:
			continue
		if _sales_order_has_tax_invoice(so.name, project):
			continue
		if _sales_order_has_open_pc(so.name, project):
			continue

		rows.append(_shape_collection_row(
			project=project,
			reference_doctype="Sales Order",
			reference_name=so.name,
			invoice_no=so.name,
			stage="Sales Order (Proforma)",
			client_name=client_name,
			pm_engg=pm_engg,
			workdone=workdone,
			pi_amount=flt(so.grand_total),
			pi_date=so.transaction_date,
			remarks=so.remarks or "",
		))
		rows[-1]["proforma_net_amount"] = flt(so.net_total)

	rows.sort(key=lambda r: (
		getdate(r.get("pi_date") or r.get("pc_date") or r.get("ti_date") or "1900-01-01"),
		r.get("invoice_no") or "",
	))
	return rows


def _get_standard_sales_order_links(invoice_names: list[str]) -> dict[str, str]:
	if not invoice_names:
		return {}

	links = {}
	for row in frappe.get_all(
		"Sales Invoice Item",
		filters={
			"parent": ["in", invoice_names],
			"docstatus": 1,
			"sales_order": ["is", "set"],
		},
		fields=["parent", "sales_order"],
		order_by="parent, idx",
	):
		links.setdefault(row.parent, row.sales_order)
	return links


def _shape_collection_row(
	project: str,
	reference_doctype: str,
	reference_name: str,
	invoice_no: str,
	stage: str,
	client_name: str,
	pm_engg: str,
	workdone: str,
	pi_amount=None,
	pi_date=None,
	pc_date=None,
	pc_amt=None,
	ti_date=None,
	ti_amt=None,
	due_date=None,
	payment_mode: str = "",
	payment_date=None,
	cheque_no: str = "",
	remarks: str = "",
	payment_certificate: str = "",
) -> dict:
	return {
		"project": project,
		"reference_doctype": reference_doctype,
		"reference_name": reference_name,
		"payment_certificate": payment_certificate,
		"stage": stage,
		"invoice_no": invoice_no,
		"client_name": client_name,
		"pm_engg": pm_engg,
		"workdone": workdone,
		"pi_amount": pi_amount,
		"pi_date": pi_date,
		"pc_date": pc_date,
		"pc_amt": pc_amt,
		"ti_date": ti_date,
		"ti_amt": ti_amt,
		"due_date": due_date,
		"payment_mode": payment_mode,
		"payment_date": payment_date,
		"cheque_no": cheque_no,
		"remarks": remarks,
		"follow_up_status": "",
		"follow_up_attachment": "",
		"is_overdue": False,
		"overdue_date": None,
		"days_overdue": 0,
	}


def _pc_display_date(pc) -> str | None:
	if not pc:
		return None
	return pc.get("custom_certificate_date") or pc.get("posting_date")


def _apply_overdue_rules(rows: list[dict], overdue_settings: dict | None = None) -> None:
	"""Apply Project overdue basis/days, else legacy Tax Invoice due_date."""
	overdue_settings = overdue_settings or {}
	basis = overdue_settings.get("basis") or "Tax Invoice"
	days = cint(overdue_settings.get("days"))

	for row in rows:
		payment_date = row.get("payment_date")
		unpaid_amt = flt(row.get("ti_amt") or row.get("pc_amt") or row.get("pi_amount"))
		if payment_date or unpaid_amt <= 0:
			row["is_overdue"] = False
			row["overdue_date"] = row.get("due_date")
			row["days_overdue"] = 0
			continue

		if days > 0:
			if basis == "Proforma Invoice":
				base_date = row.get("pi_date")
			else:
				base_date = row.get("due_date") or row.get("ti_date")

			if not base_date:
				row["is_overdue"] = False
				row["overdue_date"] = None
				row["days_overdue"] = 0
				continue

			overdue_date = add_days(getdate(base_date), days)
			row["overdue_date"] = overdue_date
			if not row.get("due_date"):
				row["due_date"] = overdue_date
			is_overdue = getdate(today()) > getdate(overdue_date)
			row["is_overdue"] = is_overdue
			row["days_overdue"] = (getdate(today()) - getdate(overdue_date)).days if is_overdue else 0
			continue

		# Legacy: Tax Invoice due_date only
		row["overdue_date"] = row.get("due_date")
		row["is_overdue"] = _is_overdue(row.get("due_date"), row.get("ti_amt"), payment_date)
		if row["is_overdue"] and row.get("due_date"):
			row["days_overdue"] = (getdate(today()) - getdate(row["due_date"])).days
		else:
			row["days_overdue"] = 0


def _build_collection_summary(project: str, rows: list[dict], follow_ups: list[dict]) -> dict:
	pi_count = sum(1 for r in rows if flt(r.get("pi_amount")))
	pi_raised = sum(flt(r.get("pi_amount")) for r in rows if flt(r.get("pi_amount")))
	pc_count = sum(1 for r in rows if flt(r.get("pc_amt")))
	pc_certified = sum(flt(r.get("pc_amt")) for r in rows if flt(r.get("pc_amt")))
	ti_billed = sum(flt(r.get("ti_amt")) for r in rows if flt(r.get("ti_amt")))

	kpi = {}
	try:
		from construction_management.api.boq_tree import get_boq_kpi

		kpi = get_boq_kpi(project) or {}
	except Exception:
		pass

	collected = flt(kpi.get("invoice_collected")) or sum(
		flt(r.get("ti_amt")) for r in rows if r.get("payment_date")
	)
	pending = flt(kpi.get("pending")) or max(0, ti_billed - collected)
	overdue_count = sum(1 for r in rows if r.get("is_overdue"))
	overdue_amount = sum(
		flt(r.get("ti_amt") or r.get("pc_amt") or r.get("pi_amount"))
		for r in rows
		if r.get("is_overdue")
	)

	last_follow_up_status = ""
	if follow_ups:
		last_follow_up_status = follow_ups[0].get("status") or ""

	return {
		"pi_count": pi_count,
		"pi_raised": pi_raised,
		"pc_count": pc_count,
		"pc_certified": pc_certified,
		"ti_billed": ti_billed,
		"collected": collected,
		"pending": pending,
		"overdue_count": overdue_count,
		"overdue_amount": overdue_amount,
		"last_follow_up_status": last_follow_up_status,
	}


def _apply_follow_up_overlay(rows: list[dict], follow_ups: list[dict]) -> None:
	latest: dict[tuple[str, str], dict] = {}
	collection_due_dates: dict[tuple[str, str], object] = {}
	for fu in follow_ups:
		key = (fu.get("reference_doctype"), fu.get("reference_name"))
		if key not in latest:
			latest[key] = fu
		if key not in collection_due_dates and fu.get("collection_due_date"):
			collection_due_dates[key] = fu.get("collection_due_date")

	for row in rows:
		key = (row.get("reference_doctype"), row.get("reference_name"))
		fu = latest.get(key)
		if not fu:
			continue
		# Expose the source record so Collection Manager can link users directly to
		# the follow-up where PC details and attachments were saved.
		row["follow_up_name"] = fu.get("name") or ""
		row["follow_up_status"] = fu.get("status") or ""
		row["follow_up_attachment"] = fu.get("attachment") or ""
		if fu.get("remarks"):
			base = row.get("remarks") or ""
			row["remarks"] = f"{base} · {fu.remarks}" if base else fu.remarks
		# Follow-up date/amount for Collection PC are applied in merge_collection_pc_overlays.
		if fu.get("follow_up_date") and (fu.get("status") or "") not in (
			"Collection PC",
			"PC Date",
			"PC Amount",
		):
			if not row.get("pc_date") and fu.get("payment_certificate"):
				row["pc_date"] = fu.follow_up_date
		if fu.get("payment_certificate") and not row.get("payment_certificate"):
			row["payment_certificate"] = fu.payment_certificate
		if collection_due_dates.get(key):
			row["collection_due_date"] = collection_due_dates[key]
			row["due_date"] = collection_due_dates[key]


def _apply_pdc_overlay(rows: list[dict]) -> None:
	try:
		from redtra_customisation.redtra_customisation.doctype.post_dated_cheques.post_dated_cheques import (
			get_invoice_pdc_connections,
		)
	except ImportError:
		return

	for row in rows:
		if row.get("reference_doctype") != "Sales Invoice" or row.get("payment_date"):
			continue
		pdcs = get_invoice_pdc_connections("Sales Invoice", row["reference_name"]) or []
		if not pdcs:
			continue
		pdc = pdcs[0]
		row["payment_mode"] = row.get("payment_mode") or _("Cheque")
		row["payment_date"] = row.get("payment_date") or pdc.get("reference_date")
		row["cheque_no"] = row.get("cheque_no") or pdc.get("reference_no") or ""


def _apply_batch_pdc_overlay(rows: list[dict], cheques: dict[str, dict]) -> None:
	for row in rows:
		if row.get("reference_doctype") != "Sales Invoice" or row.get("payment_date"):
			continue
		cheque = cheques.get(row.get("reference_name"))
		if not cheque:
			continue
		row["payment_mode"] = row.get("payment_mode") or _("Cheque")
		row["payment_date"] = cheque.get("reference_date")
		row["cheque_no"] = row.get("cheque_no") or cheque.get("reference_no") or ""


def _payment_aggregate(reference_doctype: str, docnames: list[str]) -> dict:
	if not docnames:
		return {}

	placeholders = ", ".join(["%s"] * len(docnames))
	rows = frappe.db.sql(
		f"""
		SELECT
			per.reference_name,
			per.allocated_amount,
			pe.posting_date,
			pe.mode_of_payment,
			IFNULL(pe.reference_no, '') AS reference_no
		FROM `tabPayment Entry Reference` per
		INNER JOIN `tabPayment Entry` pe ON pe.name = per.parent
		WHERE pe.docstatus = 1
		  AND per.reference_doctype = %s
		  AND per.reference_name IN ({placeholders})
		ORDER BY per.reference_name, pe.posting_date ASC, pe.name ASC
		""",
		tuple([reference_doctype] + docnames),
		as_dict=True,
	)

	by_inv: dict[str, dict] = {}
	for row in rows:
		rn = row.reference_name
		if rn not in by_inv:
			by_inv[rn] = {"paid": 0.0, "last": None, "mode": "", "refs": []}
		by_inv[rn]["paid"] += flt(row.allocated_amount)
		by_inv[rn]["last"] = row.posting_date
		by_inv[rn]["mode"] = row.mode_of_payment or by_inv[rn]["mode"]
		ref = (row.reference_no or "").strip()
		if ref:
			by_inv[rn]["refs"].append(ref)

	result = {}
	for rn, agg in by_inv.items():
		if agg["paid"] <= 0:
			continue
		seen = set()
		uniq = []
		for ref in agg["refs"]:
			if ref not in seen:
				seen.add(ref)
				uniq.append(ref)
		result[(reference_doctype, rn)] = {
			"payment_date": agg["last"],
			"mode_of_payment": agg["mode"],
			"reference_no": ", ".join(uniq),
		}
	return result


def _sales_order_has_tax_invoice(so_name: str, project: str) -> bool:
	return bool(
		frappe.db.sql(
			"""
			SELECT 1
			FROM `tabSales Invoice` si
			WHERE si.docstatus = 1
			  AND si.project = %s
			  AND (
				si.custom_sales_order = %s
				OR EXISTS (
					SELECT 1 FROM `tabSales Invoice Item` sii
					WHERE sii.parent = si.name AND sii.sales_order = %s
				)
			  )
			LIMIT 1
			""",
			(project, so_name, so_name),
		)
	)


def _sales_order_has_open_pc(so_name: str, project: str) -> bool:
	return bool(
		frappe.db.sql(
			"""
			SELECT 1
			FROM `tabPayment Certificate` pc
			WHERE pc.project = %s
			  AND pc.docstatus IN (0, 1)
			  AND pc.type = 'Sales'
			  AND pc.sales_order = %s
			  AND (pc.tax_invoice IS NULL OR pc.tax_invoice = '')
			LIMIT 1
			""",
			(project, so_name),
		)
	)


def _is_overdue(due_date, ti_amt, payment_date) -> bool:
	if not due_date or not flt(ti_amt) or payment_date:
		return False
	return getdate(due_date) < getdate(today())


def _customer_name_map(customer_ids: list[str]) -> dict[str, str]:
	if not customer_ids:
		return {}
	return {
		row.name: row.customer_name
		for row in frappe.get_all(
			"Customer",
			filters={"name": ("in", list(set(customer_ids)))},
			fields=["name", "customer_name"],
		)
	}


def _employee_name_map(employee_ids: list[str]) -> dict[str, str]:
	if not employee_ids:
		return {}
	return {
		row.name: row.employee_name
		for row in frappe.get_all(
			"Employee",
			filters={"name": ("in", list(set(employee_ids)))},
			fields=["name", "employee_name"],
		)
	}
