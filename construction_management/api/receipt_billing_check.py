# Copyright (c) 2026, Construction Management
# License: MIT
"""Stop a Purchase Invoice that bills more than the quantity of its Purchase Receipt (GRN).

ERPNext's own over-billing check does not stop it here: the allowance, the role and "Bill for Rejected
Quantity" in the settings let everything pass, and the first two are shared with sales invoices.

Only quantities are compared (invoice and receipt rows always have the same UOM). Part invoices are fine,
and a debit note gives its quantity back. Nobody can skip the check: if the supplier delivered more,
the receipt has to be corrected first.
"""

import frappe
from frappe import _
from frappe.utils import cint, escape_html, flt

TOLERANCE = 0.001


def find_over_billed(rows, name=None, lock=False) -> list[frappe._dict]:
	"""Receipt lines that these invoice rows (pr_detail, qty) would bill above the received quantity."""
	current = {}
	for row in rows or []:
		if row.get("pr_detail"):
			current[row.get("pr_detail")] = current.get(row.get("pr_detail"), 0) + flt(row.get("qty"))
	if not current:
		return []
	keys = {"rows": tuple(current), "name": name or ""}
	# Two people submitting at the same moment: the second one waits here and then sees the first invoice
	receipt_lines = frappe.db.sql(
		f"""select name, parent as receipt, item_code, qty, uom from `tabPurchase Receipt Item`
		where name in %(rows)s order by parent, idx {"for update" if lock else ""}""",
		keys,
		as_dict=True,
	)
	billed = {}
	for row in frappe.db.sql(
		f"""select item.pr_detail, item.parent as invoice, item.qty, invoice.is_return
		from `tabPurchase Invoice Item` item
		join `tabPurchase Invoice` invoice on invoice.name = item.parent
		where item.pr_detail in %(rows)s and invoice.docstatus = 1 and invoice.name != %(name)s
		order by invoice.posting_date, invoice.name {"lock in share mode" if lock else ""}""",
		keys,
		as_dict=True,
	):
		billed.setdefault(row.pr_detail, []).append(row)

	over = []
	for line in receipt_lines:
		before = billed.get(line.name, [])
		line.billed = sum(flt(row.qty) for row in before)
		line.current = current[line.name]
		line.invoices = list(dict.fromkeys(row.invoice for row in before if not row.is_return))
		if line.current > 0 and line.billed + line.current > flt(line.qty) + TOLERANCE:
			over.append(line)
	return over


def message(over) -> str:
	lines = []
	for line in over:
		text = _("GRN {0}, {1}: received {2} {3}, already invoiced {4}, this invoice {5}.").format(
			f"<b>{escape_html(line.receipt)}</b>",
			escape_html(line.item_code),
			f"{flt(line.qty, 3):g}",
			escape_html(line.uom or ""),
			f"{flt(line.billed, 3):g}",
			f"{flt(line.current, 3):g}",
		)
		if line.invoices:
			links = ", ".join(frappe.utils.get_link_to_form("Purchase Invoice", name) for name in line.invoices)
			text += " " + _("Invoiced in {0}.").format(links)
		lines.append(f"<li>{text}</li>")
	return (
		f"<p>{_('This invoice cannot be submitted. It bills more than the quantity received:')}</p>"
		f"<ul>{''.join(lines)}</ul>"
	)


def before_submit(doc, method=None) -> None:
	"""Purchase Invoice: new, amended and old draft invoices alike."""
	if cint(doc.is_return):
		return
	over = find_over_billed(doc.get("items"), doc.name, lock=True)
	if over:
		frappe.throw(message(over), title=_("GRN already invoiced"))


@frappe.whitelist(methods=["POST"])
def check(items: str | list, name: str | None = None) -> str | None:
	"""For the form: the reason why the invoice cannot be submitted, before it asks anything else."""
	if not frappe.has_permission("Purchase Invoice", "read"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	over = find_over_billed(frappe.parse_json(items), name)
	return message(over) if over else None
