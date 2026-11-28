# Copyright (c) 2024, Construction Management
# License: MIT

import frappe
import erpnext
from frappe import _
from frappe.utils import cint, flt, today
from erpnext.accounts.doctype.account.account import get_account_currency
from erpnext.accounts.doctype.sales_invoice.sales_invoice import SalesInvoice
from erpnext.controllers.stock_controller import StockController
from construction_management.overrides.unearned_revenue import (
	find_journal_entry_by_so,
	get_remaining_so_unbilled_balance,
	SO_UNEARNED_EXCLUDED_ITEM_CODES,
)
from construction_management.overrides.invoice_outstanding import (
	update_primary_account_outstanding,
)


def _consolidate_income_gl_by_boq_item(gl_map, income_accounts, unbilled_revenue_account):
	"""Merge Sales (income) GLE rows that share the same boq_item into one net credit/debit row.

	Keeps voucher totals balanced while replacing many offsetting Sales lines (revenue + retention/advance + gross-up)
	with a single net line per BOQ item (e.g. three amounts instead of nine).
	"""
	if not gl_map:
		return gl_map

	others = []
	keyed = {}
	for e in gl_map:
		acc = e.get("account")
		boq = e.get("boq_item")
		if (
			acc not in income_accounts
			or not boq
			or (unbilled_revenue_account and acc == unbilled_revenue_account)
		):
			others.append(e)
			continue
		key = (acc, e.get("project"), e.get("cost_center"), boq)
		keyed.setdefault(key, []).append(e)

	result = list(others)
	for _key, rows in keyed.items():
		if len(rows) == 1:
			result.extend(rows)
			continue

		tc = sum(flt(r.get("credit")) for r in rows)
		td = sum(flt(r.get("debit")) for r in rows)
		tci = sum(flt(r.get("credit_in_account_currency")) for r in rows)
		tdi = sum(flt(r.get("debit_in_account_currency")) for r in rows)
		tct = sum(flt(r.get("credit_in_transaction_currency")) for r in rows)
		tdt = sum(flt(r.get("debit_in_transaction_currency")) for r in rows)
		tcr = sum(flt(r.get("credit_in_reporting_currency")) for r in rows)
		tdr = sum(flt(r.get("debit_in_reporting_currency")) for r in rows)

		net = flt(tc - td, 2)
		net_ac = flt(tci - tdi, 2)
		net_tr = flt(tct - tdt, 2)
		net_rep = flt(tcr - tdr, 2)
		if not net and not net_ac:
			continue

		tmpl = frappe._dict(dict(rows[0]))
		for fld in (
			"debit",
			"credit",
			"debit_in_account_currency",
			"credit_in_account_currency",
			"debit_in_transaction_currency",
			"credit_in_transaction_currency",
			"debit_in_reporting_currency",
			"credit_in_reporting_currency",
		):
			tmpl[fld] = 0
		tmpl["voucher_detail_no"] = None

		if net >= 0:
			tmpl["credit"] = net
			tmpl["credit_in_account_currency"] = net_ac
			tmpl["credit_in_transaction_currency"] = net_tr
			if tmpl.get("credit_in_reporting_currency") is not None or net_rep:
				tmpl["credit_in_reporting_currency"] = net_rep
		else:
			tmpl["debit"] = -net
			tmpl["debit_in_account_currency"] = -net_ac if net_ac else -net
			tmpl["debit_in_transaction_currency"] = -net_tr
			if tmpl.get("debit_in_reporting_currency") is not None or net_rep:
				tmpl["debit_in_reporting_currency"] = -net_rep

		result.append(tmpl)

	return _normalize_signed_gl_amounts(result)


def _first_item_cost_center(si):
	for item in si.get("items") or []:
		if item.get("cost_center"):
			return item.cost_center
	return None


def _flush_leftover_so_unbilled(
	si,
	new_entries,
	so_reversal_budget,
	income_accounts,
	unbilled_revenue_acc,
	add_party_if_needed,
	sales_debit_offset=0,
):
	"""Debit Sales for SO unbilled that exceeds invoice work (after discount).

	`sales_debit_offset` is retention/advance already debited with no Sales credit
	to gross up (a full additional discount zeroes every net amount). Unbilled is
	still credited for the full leftover; Sales is debited only for the plug.
	"""
	income_account = next(
		(
			item.income_account
			for item in si.get("items", [])
			if item.income_account and item.item_code not in SO_UNEARNED_EXCLUDED_ITEM_CODES
		),
		next(iter(income_accounts), None),
	)
	if not income_account or not unbilled_revenue_acc:
		return

	template = next(
		(entry for entry in new_entries if entry.get("account") == unbilled_revenue_acc),
		next((entry for entry in new_entries if entry.get("account") in income_accounts), None),
	)
	cost_center = (
		(template or {}).get("cost_center") or si.cost_center or _first_item_cost_center(si)
	)
	project = (template or {}).get("project") or si.project
	boq_item = (template or {}).get("boq_item")
	rate = si.get("conversion_rate") or 1
	offset_left = flt(sales_debit_offset, 2)

	for so_name, leftover in list(so_reversal_budget.items()):
		amount = flt(leftover, 2)
		if amount <= 0:
			continue

		offset = min(offset_left, amount)
		offset_left = flt(offset_left - offset, 2)
		sales_debit = flt(amount - offset, 2)

		if sales_debit > 0:
			sales_entry = si.get_gl_dict(
				{
					"account": income_account,
					"against": si.customer,
					"debit": sales_debit,
					"project": project,
					"cost_center": cost_center,
					"boq_item": boq_item,
					"remarks": f"Decrease vs SO unbilled for {si.name}",
				}
			)
			sales_entry.update(
				{
					"transaction_currency": si.currency,
					"transaction_exchange_rate": rate,
					"debit_in_transaction_currency": sales_debit,
				}
			)
			new_entries.append(sales_entry)

		unearned_entry = si.get_gl_dict(
			add_party_if_needed(
				{
					"account": unbilled_revenue_acc,
					"credit": amount,
					"project": project,
					"boq_item": boq_item,
					"cost_center": cost_center,
					"against": si.customer,
					"remarks": f"Unearned revenue reversal for {si.name}",
				},
				unbilled_revenue_acc,
			)
		)
		unearned_entry.update(
			{
				"transaction_currency": si.currency,
				"transaction_exchange_rate": rate,
				"credit_in_transaction_currency": amount,
			}
		)

		new_entries.append(unearned_entry)
		so_reversal_budget[so_name] = 0


def _gl_map_debit_credit_diff(gl_map, precision=2):
	debit = sum(flt(e.get("debit")) for e in gl_map)
	credit = sum(flt(e.get("credit")) for e in gl_map)
	return flt(debit - credit, precision)


_DEDUCTION_ITEM_CODES = ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION")


def _normalize_signed_gl_amounts(gl_map):
	"""Flip negative credit/debit into the opposite side so consolidate never leaves credit=-x."""
	for entry in gl_map or []:
		credit = flt(entry.get("credit"))
		debit = flt(entry.get("debit"))
		if credit < 0:
			entry["debit"] = flt(debit - credit, 2)
			entry["credit"] = 0.0
			for debit_f, credit_f in (
				("debit_in_account_currency", "credit_in_account_currency"),
				("debit_in_transaction_currency", "credit_in_transaction_currency"),
				("debit_in_reporting_currency", "credit_in_reporting_currency"),
			):
				if credit_f in entry and entry.get(credit_f) is not None:
					c = flt(entry.get(credit_f))
					if c < 0:
						entry[debit_f] = flt(flt(entry.get(debit_f)) - c, 2)
						entry[credit_f] = 0.0
		if debit < 0:
			entry["credit"] = flt(credit - debit, 2)
			entry["debit"] = 0.0
			for debit_f, credit_f in (
				("debit_in_account_currency", "credit_in_account_currency"),
				("debit_in_transaction_currency", "credit_in_transaction_currency"),
				("debit_in_reporting_currency", "credit_in_reporting_currency"),
			):
				if debit_f in entry and entry.get(debit_f) is not None:
					d = flt(entry.get(debit_f))
					if d < 0:
						entry[credit_f] = flt(flt(entry.get(credit_f)) - d, 2)
						entry[debit_f] = 0.0
	return gl_map


class RetentionAfterDiscountTaxesAndTotals:
	"""calculate_taxes_and_totals subclass: full header discount on work lines only."""

	def __init__(self, doc):
		from erpnext.controllers.taxes_and_totals import calculate_taxes_and_totals

		class _Impl(calculate_taxes_and_totals):
			def apply_discount_amount(self):
				if not cint(self.doc.get("custom_retention_after_discount")) or not flt(
					self.doc.discount_amount
				):
					return super().apply_discount_amount()
				return self._apply_full_discount_on_work_only()

			def _apply_full_discount_on_work_only(self):
				"""Subtract full discount_amount from work nets (exclude retention/advance)."""
				self.doc.base_discount_amount = flt(
					self.doc.discount_amount * self.doc.conversion_rate,
					self.doc.precision("base_discount_amount"),
				)
				discount = flt(self.doc.discount_amount)
				if discount <= 0:
					return

				variance_item = None
				if self.doc.company and frappe.db.exists("BOQ Settings", self.doc.company):
					variance_item = frappe.get_cached_value(
						"BOQ Settings", self.doc.company, "varience_item"
					)

				work_items = []
				for item in self._items:
					code = item.item_code
					if code in _DEDUCTION_ITEM_CODES or (variance_item and code == variance_item):
						item.distributed_discount_amount = 0
						continue
					if flt(item.net_amount) <= 0:
						item.distributed_discount_amount = 0
						continue
					work_items.append(item)

				total_work = sum(flt(item.net_amount) for item in work_items)
				if total_work <= 0:
					return

				discount = min(discount, total_work)
				allocated = 0.0
				# Apply as Net Total so the second _calculate rebuilds tax from reduced nets.
				original_apply_on = self.doc.apply_discount_on
				self.doc.apply_discount_on = "Net Total"
				try:
					for idx, item in enumerate(work_items):
						if idx == len(work_items) - 1:
							distributed = flt(
								discount - allocated,
								item.precision("distributed_discount_amount"),
							)
						else:
							distributed = flt(
								discount * flt(item.net_amount) / total_work,
								item.precision("distributed_discount_amount"),
							)
							allocated += distributed
						item.distributed_discount_amount = max(0.0, distributed)
						item.net_amount = flt(
							item.net_amount - item.distributed_discount_amount,
							item.precision("net_amount"),
						)
						item.net_rate = (
							flt(item.net_amount / item.qty, item.precision("net_rate"))
							if item.qty
							else 0
						)
						self._set_in_company_currency(item, ["net_rate", "net_amount"])

					self.discount_amount_applied = True
					self._calculate()
				finally:
					self.doc.apply_discount_on = original_apply_on

		_Impl(doc)


class SalesInvoiceOverride(SalesInvoice):
	def autoname(self):
		from construction_management.project_document_naming import assign_project_document_name

		assign_project_document_name(self)

	def calculate_taxes_and_totals(self):
		if cint(self.get("custom_retention_after_discount")) and flt(self.discount_amount):
			RetentionAfterDiscountTaxesAndTotals(self)
			self.calculate_commission()
			self.calculate_contribution()
			return
		super().calculate_taxes_and_totals()

	def calculate_commission(self):
		"""Keep commission on invoice Total (base_total), not Net Total after retention/advance.

		ERPNext sums item.base_net_amount (grant_commission). BOQ invoices with retention
		then store a reduced eligible amount; Project Commission reads Sales Team incentives
		from that wrong base. Redtra's calculator uses base_total — call it here so every
		taxes_and_totals path (including apply_automatic_deductions) stays consistent.
		"""
		if cint(self.docstatus) == 1:
			# Preserve submitted values (manual edits / paid-invoice defer writes).
			return
		try:
			from redtra_customisation.redtra_customisation.custom.sales_invoice import (
				calculate_commission as redtra_calculate_commission,
			)
		except ImportError:
			return super().calculate_commission()

		redtra_calculate_commission(self)

	def is_negative_grand_total_allowed(self) -> bool:
		if self.get("is_return"):
			return True
		if self.doctype != "Sales Invoice":
			return super().is_negative_grand_total_allowed()
		from construction_management.api.boq_invoice_credit import (
			allow_negative_boq_invoice_qty,
			row_is_boq_credit_line,
		)

		if allow_negative_boq_invoice_qty(self.company) and any(
			row_is_boq_credit_line(self, row) for row in self.get("items") or []
		):
			return True
		return super().is_negative_grand_total_allowed()

	def _should_apply_boq_deductions_on_validate(self) -> bool:
		return bool(
			self.project
			and not self.custom_is_advanced
			and not self.get("custom_is_advance_release")
			and (self.is_bill_invoice() or self.has_additional_service_deduction_items())
			and self.docstatus == 0
			and not self.flags.get("ignore_deduction_recalc")
		)

	def validate(self):
		from construction_management.api.boq_invoice import (
			apply_boq_service_rates,
			sync_combined_source_sales_orders_from_items,
			validate_combined_source_sales_orders,
		)

		if self.get("custom_is_advance_release"):
			from construction_management.api.advance_release import validate_advance_release

			validate_advance_release(self)
		# Must run before ERPNext validate_with_previous_doc compares UOM to Sales Order Item.
		if self.docstatus == 0:
			link_deduction_rows(self.items)
		self._normalize_deduction_uoms()
		# Before ERPNext fills missing rates from Item Price.
		apply_boq_service_rates(self)
		if self._should_apply_boq_deductions_on_validate():
			# Retention/advance must follow signed BOQ amounts before ERPNext checks grand_total >= 0.
			self.apply_automatic_deductions()
			self.calculate_taxes_and_totals()
		super().validate()
		# After pricing rules so a shared Item Price cannot stick.
		apply_boq_service_rates(self)
		self.calculate_taxes_and_totals()
		sync_combined_source_sales_orders_from_items(self)
		validate_combined_source_sales_orders(self)
		from construction_management.api.boq_invoice_credit import validate_negative_boq_qty

		validate_negative_boq_qty(self)
		if self.get("custom_is_advance_release"):
			self.allocate_advances_automatically = 0
			self.set("taxes", [])
			self.taxes_and_charges = None
			self.calculate_taxes_and_totals()
		if self._should_apply_boq_deductions_on_validate():
			self.apply_automatic_deductions()
			self.calculate_taxes_and_totals()

	def validate_qty(self):
		if self.doctype == "Sales Invoice":
			from construction_management.overrides.sales_invoice_qty import (
				validate_sales_invoice_qty,
			)

			return validate_sales_invoice_qty(self)
		return super().validate_qty()

	def make_item_gl_entries(self, gl_entries):
		"""Mirror ERPNext income posting but set voucher_detail_no so merged GL stays one row per item row.

		Retention/advance lines must still post to the income account (negative amounts book as debits). Skipping
		them breaks double entry: get_gl_entries gross-up adds credit to Sales without the matching deduction debits.
		"""
		enable_discount_accounting = cint(
			frappe.get_single_value("Selling Settings", "enable_discount_accounting")
		)

		for item in self.get("items"):
			if (
				flt(item.base_net_amount, item.precision("base_net_amount"))
				or item.is_fixed_asset
				or enable_discount_accounting
			):
				if self.is_internal_transfer():
					continue

				if item.is_fixed_asset and item.asset:
					self.get_gl_entries_for_fixed_asset(item, gl_entries)
				else:
					income_account = (
						item.income_account
						if (not item.enable_deferred_revenue or self.is_return)
						else item.deferred_revenue_account
					)

					amount, base_amount = self.get_amount_and_base_amount(item, enable_discount_accounting)

					account_currency = get_account_currency(income_account)
					gl_entries.append(
						self.get_gl_dict(
							{
								"account": income_account,
								"against": self.customer,
								"credit": flt(base_amount, item.precision("base_net_amount")),
								"credit_in_account_currency": (
									flt(base_amount, item.precision("base_net_amount"))
									if account_currency == self.company_currency
									else flt(amount, item.precision("net_amount"))
								),
								"credit_in_transaction_currency": flt(amount, item.precision("net_amount")),
								"cost_center": item.cost_center,
								"project": item.project or self.project,
								"voucher_detail_no": item.name,
							},
							account_currency,
							item=item,
						)
					)

		if cint(self.update_stock) and erpnext.is_perpetual_inventory_enabled(self.company):
			gl_entries += StockController.get_gl_entries(self, None)

	def is_bill_invoice(self):
		is_bill_invoice = False
		for item in self.items:
			if item.get("boq_item"):
				is_bill_invoice = True
				break
		return is_bill_invoice

	def has_additional_service_deduction_items(self):
		return any(
			cint(item.get("custom_include_in_deductions"))
			and item.item_code not in ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION")
			for item in self.get("items")
		)

	def get_item_tax_amount(self, item):
		"""Extract tax amount for a specific item from item_wise_tax_details child table"""
		if not self.get("item_wise_tax_details"):
			# Fallback to sum of taxes if child table is empty (though it should be populated on submit)
			return 0
		
		total_tax = 0
		for detail in self.item_wise_tax_details:
			if detail.item_row == item.name:
				total_tax += flt(detail.amount)
		
		return total_tax

	def get_effective_tax_rate(self):
		"""Extract effective tax rate from taxes table"""
		if not self.get("taxes"):
			return 0
		
		total_tax_rate = 0
		for tax_row in self.taxes:
			if tax_row.rate:
				total_tax_rate += flt(tax_row.rate)
		
		return total_tax_rate / 100  # Convert percentage to decimal


	def before_insert(self):
		"""Auto-set BOQ dimensions on Sales Invoice Items"""
		for item in self.items:
			if item.get("boq_item"):
				# Fetch BOQ Item details
				boq_item = frappe.get_doc("BOQ Item", item.boq_item)
				
				# Set dimensions
				item.bill_no = boq_item.parent_bill
				
				# Ensure boq_item is set (it should already be)
				if not item.boq_item:
					item.boq_item = boq_item.name

	def on_submit(self):
		from construction_management.api.boq_invoice import validate_combined_source_sales_orders

		validate_combined_source_sales_orders(self)
		super().on_submit()
		"""Create ledger entries for BOQ items on invoice submit"""
		
		# 1. First Pass: Identify variance item code and total gross BOQ amount
		variance_item_code = None
		if frappe.db.exists("BOQ Settings", self.company):
			variance_item_code = frappe.db.get_value("BOQ Settings", self.company, "varience_item")
			
		# Buckets for allocation
		boq_items = [] # List of base BOQ item rows
		global_deductions = {
			"retention": 0,
			"advance": 0,
			"variance": 0
		}
		item_specific_deductions = {} # {boq_item_id: {"retention": 0, "advance": 0, "variance": 0}}
		
		total_boq_amount = 0.0

		for item in self.items:
			# These rows reduce an extra service only. They must not be allocated back
			# across unrelated BOQ rows in the progress ledger.
			if cint(item.get("custom_service_deduction")):
				continue
			is_retention = item.item_code == "RETENTION-DEDUCTION"
			is_advance = item.item_code == "ADVANCE-DEDUCTION"
			is_variance = variance_item_code and item.item_code == variance_item_code
			
			if not (is_retention or is_advance or is_variance) and item.get("boq_item"):
				boq_items.append(item)
				total_boq_amount += flt(item.amount)
			elif (is_retention or is_advance or is_variance):
				target_boq_item = item.get("boq_item")
				val = flt(item.amount) # Deductions are usually negative in rate/amount
				
				if target_boq_item:
					if target_boq_item not in item_specific_deductions:
						item_specific_deductions[target_boq_item] = {"retention": 0, "advance": 0, "variance": 0}
					
					if is_retention: item_specific_deductions[target_boq_item]["retention"] += val
					if is_advance: item_specific_deductions[target_boq_item]["advance"] += val
					if is_variance: item_specific_deductions[target_boq_item]["variance"] += val
				else:
					if is_retention: global_deductions["retention"] += val
					if is_advance: global_deductions["advance"] += val
					if is_variance: global_deductions["variance"] += val

		# 2. Second Pass: Create ledger entries with combined deductions
		tax_rate = self.get_effective_tax_rate()
		discount_amount = flt(getattr(self, "discount_amount", 0))
		discount_share = 0
		if discount_amount > 0 and boq_items:
			discount_share = discount_amount / len(boq_items)

		for item in boq_items:
			boq_id = item.boq_item
			gross_amount = flt(item.amount)
			
			# Specific deductions
			spec = item_specific_deductions.get(boq_id, {"retention": 0, "advance": 0, "variance": 0})
			
			# Pro-rated global deductions (signed amounts for credits)
			allocated = {"retention": 0, "advance": 0, "variance": 0}
			if abs(total_boq_amount) > 0:
				share = gross_amount / total_boq_amount
				allocated["retention"] = global_deductions["retention"] * share
				allocated["advance"] = global_deductions["advance"] * share
				allocated["variance"] = global_deductions["variance"] * share
			
			# Total deductions for this item
			item_retention = spec["retention"] + allocated["retention"]
			item_advance = spec["advance"] + allocated["advance"]
			item_variance = spec["variance"] + allocated["variance"]
			
			# Calculate base amount (after deductions)
			# Note: Retention, Advance, and Variance are captured as negative values from line items.
			base_amount = gross_amount + item_retention + item_advance + item_variance
			
			# Apply additional discount evenly across BOQ items (signed)
			if self.apply_discount_on == "Net Total" and discount_share > 0:
				base_amount = base_amount - discount_share

			# Get tax rate and calculate tax on the adjusted base amount
			item_tax = base_amount * tax_rate
			
			# Final BOQ Value = Base Amount + Tax (calculated on adjusted amount)
			net_amount = base_amount + item_tax

			if self.apply_discount_on == "Grand Total" and discount_share > 0:
				net_amount = net_amount - discount_share
			
			create_boq_ledger_entry(
				self, 
				item, 
				net_amount=net_amount,
				retention=abs(item_retention), # Storing as positive deduction values
				advance=abs(item_advance),
				variance=abs(item_variance)
			)
			update_boq_item_after_invoice(boq_id)
		
		# Update project completion percentage
		if self.project:
			from construction_management.api.project_completion import update_project_completion
			try:
				update_project_completion(self.project)
			except Exception as e:
				frappe.log_error(f"Error updating project completion: {str(e)}")

		# Fix outstanding_amount field:
		# Custom GL entries create multiple Payment Ledger Entries (Net + Retention).
		# Only the main debit_to account represents the amount due on this invoice.
		update_primary_account_outstanding(self.doctype, self.name)

	def on_cancel(self):
		super().on_cancel()
		"""Create reversing ledger entries on invoice cancel and cancel linked PC"""
		for item in self.items:
			if item.get("boq_item"):
				create_boq_reversal_entry(self, item)
				update_boq_item_after_invoice(item.boq_item)
		
		# Cancel linked Payment Certificate if not already being cancelled from there
		if self.custom_payment_certificate and not self.flags.ignore_payment_certificate_cancel:
			pc_doc = frappe.get_doc("Payment Certificate", self.custom_payment_certificate)
			if pc_doc.docstatus == 1:
				pc_doc.flags.ignore_sales_invoice_cancel = True
				pc_doc.cancel()
				frappe.msgprint(_("Linked Payment Certificate {0} cancelled").format(self.custom_payment_certificate))

		# Update project completion percentage
		if self.project:
			from construction_management.api.project_completion import update_project_completion
			try:
				update_project_completion(self.project)
			except Exception as e:
				frappe.log_error(f"Error updating project completion: {str(e)}")

	def on_update(self):
		"""Handle status changes on update"""
		if self.get("custom_is_advanced") and self.docstatus == 1:
			sync_boq_advance_payments_from_invoice(self)

	def _is_multi_source_combined(self) -> bool:
		return bool(self.get("custom_source_sales_orders") and "," in self.custom_source_sales_orders)

	def _deduction_amount_key(self, item) -> str | tuple:
		if self._is_multi_source_combined() and item.get("boq_item") and item.get("sales_order"):
			return (item.boq_item, item.sales_order)
		return item.boq_item

	def _deduction_row_key(self, row) -> str | tuple:
		if self._is_multi_source_combined() and row.get("boq_item") and row.get("sales_order"):
			return (row.boq_item, row.sales_order)
		return row.get("boq_item")

	def _boq_credit_work_keys(self) -> set:
		from construction_management.api.boq_invoice_credit import row_is_boq_credit_line

		keys = set()
		for item in self.items:
			if item.item_code in _DEDUCTION_ITEM_CODES:
				continue
			if not item.get("boq_item"):
				continue
			if row_is_boq_credit_line(self, item):
				keys.add(self._deduction_amount_key(item))
		return keys

	def apply_automatic_deductions(self):
		"""Automatically apply/recalculate retention and advance deductions if enabled"""
		if not self.project:
			return
			
		# Skip if deductions are already handled (e.g. from Payment Certificate)
		if self.get("custom_payment_certificate") or self.get("custom_proforma_invoice"):
			return

		from construction_management.api.boq_invoice import (
			allocate_capped_amounts,
			allocate_discount_by_share,
			allocate_retention_after_discount,
			doc_skips_advance_deduction,
			doc_skips_retention_deduction,
			get_deduction_details,
			get_retention_discount_amount,
			get_source_advance_deduction_ratios,
			get_or_create_retention_item,
			get_or_create_advance_item,
			strip_advance_deduction_rows,
			strip_retention_deduction_rows,
		)

		skip_advance = doc_skips_advance_deduction(self)
		if skip_advance:
			strip_advance_deduction_rows(self)

		skip_retention = doc_skips_retention_deduction(self)
		if skip_retention:
			strip_retention_deduction_rows(self)

		after_discount = cint(self.get("custom_retention_after_discount"))
		advance_after_discount = cint(self.get("custom_advance_after_discount"))
		# Raw header discount (gross/net work − discount_amount × retention/advance %).
		discount_amount = get_retention_discount_amount(self)
		details = get_deduction_details(
			self.project,
			self.items,
			invoice_name=self.name,
			after_discount=after_discount,
			advance_after_discount=advance_after_discount,
			discount_amount=discount_amount,
		)

		if not details.get("enable_progressive_boq"):
			return

		retention_pct = 0 if skip_retention else flt(details.get("retention_percentage"))
		advance_pct = 0 if skip_advance else flt(details.get("advance_percentage"))
		skip_advance_set = set(details.get("skip_advance_boq_items") or [])
		available_advance = 0 if skip_advance else flt(details.get("available_advance"))
		variance_item_code = frappe.get_cached_value("BOQ Settings", self.company, "varience_item")
		source_advance_ratios = get_source_advance_deduction_ratios(
			self.items, variance_item_code
		)

		# Check if per-item deductions exist (pattern: each BOQ item has paired deduction rows)
		has_per_item_deductions = False
		deduction_boq_items = set()
		for item in self.items:
			if item.item_code in ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION") and item.get("boq_item"):
				has_per_item_deductions = True
				deduction_boq_items.add(item.boq_item)

		if has_per_item_deductions:
			if skip_advance or skip_advance_set or skip_retention:
				self.set(
					"items",
					[
						item
						for item in self.items
						if not (
							(
								item.item_code == "ADVANCE-DEDUCTION"
								and (
									skip_advance
									or item.get("boq_item") in skip_advance_set
								)
							)
							or (skip_retention and item.item_code == "RETENTION-DEDUCTION")
						)
					],
				)

			# Per-item deduction mode: recalculate each deduction row based on its parent BOQ item
			boq_amounts = {}
			for item in self.items:
				if item.get("boq_item") and item.item_code not in ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION"):
					boq_amounts[self._deduction_amount_key(item)] = flt(item.amount)

			credit_keys = self._boq_credit_work_keys()

			retention_by_boq = (
				allocate_retention_after_discount(boq_amounts, retention_pct, discount_amount)
				if after_discount and retention_pct > 0
				else {
					key: flt(flt(amt) * retention_pct / 100, 2)
					for key, amt in boq_amounts.items()
				}
				if retention_pct > 0
				else {key: 0.0 for key in boq_amounts}
			)

			def _boq_from_amount_key(key):
				return key[0] if isinstance(key, tuple) else key

			advance_eligible_amounts = {
				key: amt
				for key, amt in boq_amounts.items()
				if _boq_from_amount_key(key) not in skip_advance_set
				and key not in credit_keys
			}
			advance_by_boq = (
				allocate_retention_after_discount(
					advance_eligible_amounts, advance_pct, discount_amount
				)
				if advance_after_discount and advance_pct > 0
				else {
					key: flt(flt(amt) * advance_pct / 100, 2)
					for key, amt in advance_eligible_amounts.items()
				}
				if advance_pct > 0
				else {key: 0.0 for key in advance_eligible_amounts}
			)

			self._reassign_duplicate_boq_deductions(boq_amounts)

			for item in self.items:
				if not item.get("boq_item"):
					continue
				amount_key = self._deduction_amount_key(item) if item.item_code not in (
					"RETENTION-DEDUCTION",
					"ADVANCE-DEDUCTION",
				) else self._deduction_row_key(item)
				parent_amount = boq_amounts.get(amount_key, 0)
				if item.item_code in ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION"):
					work_key = self._deduction_row_key(item)
					parent_amount = boq_amounts.get(work_key, 0)

				if item.item_code == "RETENTION-DEDUCTION" and retention_pct > 0:
					new_retention = flt(retention_by_boq.get(self._deduction_row_key(item)))
					item.rate = -new_retention
					item.amount = -new_retention
					item.qty = 1
					item.description = f"Retention deduction ({retention_pct}%)"

				elif item.item_code == "ADVANCE-DEDUCTION":
					if self._deduction_row_key(item) in credit_keys:
						continue
					if item.boq_item in skip_advance_set:
						continue
					source_ratio = source_advance_ratios.get(
						(item.get("sales_order"), item.get("boq_item"))
					)
					if source_ratio is None and advance_pct <= 0:
						continue
					if source_ratio is not None:
						new_advance = flt(parent_amount * source_ratio, 2)
					elif advance_after_discount:
						new_advance = flt(advance_by_boq.get(self._deduction_row_key(item)))
					else:
						new_advance = flt(parent_amount * advance_pct / 100, 2)
					item.rate = -new_advance
					item.amount = -new_advance
					item.qty = 1
					item.description = (
						"Advance deduction (Sales Order allocation)"
						if source_ratio is not None
						else f"Advance deduction ({advance_pct}%)"
					)

			# A BOQ service can be added directly to a draft invoice. Create its paired
			# deduction rows when the invoice already uses the per-BOQ deduction layout.
			for amount_key, parent_amount in boq_amounts.items():
				parent = next(
					(
						item
						for item in self.items
						if self._deduction_amount_key(item) == amount_key
						and item.item_code not in ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION")
					),
					None,
				)
				if not parent:
					continue
				deduction_key = self._deduction_row_key(parent)
				boq_item = parent.boq_item
				if retention_pct > 0 and not any(
					item.item_code == "RETENTION-DEDUCTION"
					and self._deduction_row_key(item) == deduction_key
					for item in self.items
				):
					self._append_boq_deduction_row(
						"RETENTION-DEDUCTION",
						flt(retention_by_boq.get(deduction_key)),
						f"Retention deduction ({retention_pct}%)",
						parent,
					)

				if (
					advance_pct > 0
					and amount_key not in credit_keys
					and boq_item not in skip_advance_set
					and not any(
						item.item_code == "ADVANCE-DEDUCTION"
						and self._deduction_row_key(item) == deduction_key
						for item in self.items
					)
				):
					self._append_boq_deduction_row(
						"ADVANCE-DEDUCTION",
						flt(
							advance_by_boq.get(deduction_key)
							if advance_after_discount
							else parent_amount * advance_pct / 100,
							2,
						),
						f"Advance deduction ({advance_pct}%)",
						parent,
					)

			if credit_keys:
				self.set(
					"items",
					[
						item
						for item in self.items
						if not (
							item.item_code == "ADVANCE-DEDUCTION"
							and not cint(item.get("custom_service_deduction"))
							and self._deduction_row_key(item) in credit_keys
						)
					],
				)

			# Cap per-BOQ advance rows to the project advance pool (same as Sales Order).
			advance_rows = [
				item
				for item in self.items
				if item.item_code == "ADVANCE-DEDUCTION"
				and item.get("boq_item")
				and not cint(item.get("custom_service_deduction"))
			]
			desired = [abs(flt(row.amount)) for row in advance_rows]
			allocated = allocate_capped_amounts(desired, available_advance)
			for row, amount in zip(advance_rows, allocated, strict=True):
				row.qty = 1
				row.rate = -amount
				row.amount = -amount

			self._apply_additional_service_deductions(
				details, retention_pct, skip_advance=skip_advance, skip_retention=skip_retention
			)
		else:
			# Global deduction mode (single row for whole invoice)
			default_income_account = frappe.db.get_value("Company", self.company, "default_income_account")
			default_cost_center = self.cost_center or frappe.db.get_value("Company", self.company, "cost_center")
			
			retention_item = "RETENTION-DEDUCTION"
			if not skip_retention and details.get("suggested_retention") > 0:
				get_or_create_retention_item()
				found = False
				for item in self.items:
					if item.item_code == retention_item:
						item.rate = -flt(details["suggested_retention"])
						item.amount = -flt(details["suggested_retention"])
						item.qty = 1
						item.description = f"Retention deduction ({retention_pct}%)"
						item.project = self.project
						found = True
						break
				if not found:
					self.append("items", {
						"item_code": retention_item,
						"qty": 1,
						"rate": -flt(details["suggested_retention"]),
						"amount": -flt(details["suggested_retention"]),
						"description": f"Retention deduction ({retention_pct}%)",
						"project": self.project,
						"income_account": default_income_account,
						"cost_center": default_cost_center,
						"uom": "Nos",
						"conversion_factor": 1.0,
						"item_name": "Retention Deduction"
					})
			else:
				self.set("items", [item for item in self.items if item.item_code != retention_item])

			advance_item = "ADVANCE-DEDUCTION"
			if not skip_advance and details.get("suggested_advance") > 0:
				get_or_create_advance_item()
				found = False
				for item in self.items:
					if item.item_code == advance_item:
						item.rate = -flt(details["suggested_advance"])
						item.amount = -flt(details["suggested_advance"])
						item.qty = 1
						item.description = "Deduction from advance payment"
						item.project = self.project
						found = True
						break
				if not found:
					self.append("items", {
						"item_code": advance_item,
						"qty": 1,
						"rate": -flt(details["suggested_advance"]),
						"amount": -flt(details["suggested_advance"]),
						"description": "Deduction from advance payment",
						"project": self.project,
						"income_account": default_income_account,
						"cost_center": default_cost_center,
						"uom": "Nos",
						"conversion_factor": 1.0,
						"item_name": "Advance Deduction"
					})
			else:
				self.set("items", [item for item in self.items if item.item_code != advance_item])

			# Global deductions already include all invoice rows. Remove service-only rows left
			# by a prior BOQ invoice layout so they are never counted twice.
			self._remove_additional_service_deduction_rows()

		link_deduction_rows(self.items)
		self._normalize_deduction_uoms()

		# Recalculate totals to handle the updated items
		self.run_method("calculate_taxes_and_totals")

	def _remove_additional_service_deduction_rows(self):
		self.set(
			"items",
			[
				item
				for item in self.items
				if not cint(item.get("custom_service_deduction"))
			],
		)

	def _reassign_duplicate_boq_deductions(self, boq_amounts: dict) -> None:
		"""Move extra deduction rows onto BOQ items that are missing a pair."""
		parent_keys = set(boq_amounts)
		for item_code in ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION"):
			claimed = set()
			extras = []
			for row in self.items:
				if row.item_code != item_code or cint(row.get("custom_service_deduction")):
					continue
				row_key = self._deduction_row_key(row)
				if row_key in parent_keys and row_key not in claimed:
					claimed.add(row_key)
				else:
					extras.append(row)
			missing = [key for key in parent_keys if key not in claimed]
			for row, key in zip(extras, missing, strict=False):
				if isinstance(key, tuple):
					row.boq_item, row.sales_order = key[0], key[1]
				else:
					row.boq_item = key

	def _normalize_deduction_uoms(self) -> None:
		"""Fill conversion_factor; keep SO UOM when mapped (ERPNext compares uom on so_detail)."""
		so_uoms = {}
		so_details = [item.so_detail for item in self.items if item.get("so_detail")]
		if so_details:
			for row in frappe.get_all(
				"Sales Order Item",
				filters={"name": ["in", so_details]},
				fields=["name", "uom"],
			):
				so_uoms[row.name] = row.uom

		for item in self.items:
			if item.item_code not in ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION"):
				continue
			if item.get("so_detail") and so_uoms.get(item.so_detail):
				item.uom = so_uoms[item.so_detail]
			else:
				item.uom = item.uom or "Nos"
			item.stock_uom = item.stock_uom or "Nos"
			item.conversion_factor = flt(item.conversion_factor) or 1.0
			item.qty = flt(item.qty) or 1.0
			item.stock_qty = item.qty * item.conversion_factor

	def _append_boq_deduction_row(self, item_code, amount, description, parent):
		amount = flt(amount)
		if abs(amount) < 1e-9:
			return
		# New rows (no so_detail) use Nos. Mapped SO rows keep SO UOM via _normalize_deduction_uoms.
		self.append(
			"items",
			{
				"item_code": item_code,
				"item_name": "Retention Deduction" if item_code == "RETENTION-DEDUCTION" else "Advance Deduction",
				"description": description,
				"qty": 1,
				"stock_qty": 1,
				"rate": -amount,
				"amount": -amount,
				"uom": "Nos",
				"stock_uom": "Nos",
				"conversion_factor": 1.0,
				"project": parent.project or self.project,
				"boq_item": parent.boq_item,
				"bill_no": parent.bill_no,
				"income_account": parent.income_account,
				"cost_center": parent.cost_center or self.cost_center,
			},
		)

	def _apply_additional_service_deductions(
		self, details, retention_pct, skip_advance=False, skip_retention=False
	):
		"""Add deduction rows for non-BOQ service additions without changing BOQ ledger rows."""
		from construction_management.api.boq_invoice import (
			allocate_discount_by_share,
			get_retention_discount_amount,
		)

		service_total = sum(
			flt(item.amount)
			for item in self.items
			if cint(item.get("custom_include_in_deductions"))
			and not item.get("boq_item")
			and not cint(item.get("custom_service_deduction"))
			and item.item_code not in ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION")
		)
		service_total = max(0.0, service_total)
		advance_service_base = service_total
		header_discount = get_retention_discount_amount(self)
		work_amounts = None
		if service_total > 0 and (
			cint(self.get("custom_retention_after_discount"))
			or cint(self.get("custom_advance_after_discount"))
		):
			work_amounts = {"__services__": service_total}
			for item in self.items:
				if (
					item.get("boq_item")
					and item.item_code not in ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION")
					and not cint(item.get("custom_service_deduction"))
				):
					key = item.boq_item
					work_amounts[key] = flt(work_amounts.get(key)) + flt(item.amount)
			shares = allocate_discount_by_share(work_amounts, header_discount)
			service_share = flt(shares.get("__services__"))
			# Retention is per additional-service value. When after-discount is on, reduce
			# the service base by its share of document additional discount vs all work lines.
			if cint(self.get("custom_retention_after_discount")):
				service_total = max(0.0, service_total - service_share)
			if cint(self.get("custom_advance_after_discount")):
				advance_service_base = max(0.0, advance_service_base - service_share)

		# Advance is capped by the remaining project advance pool after BOQ-specific
		# advance rows are recalculated.
		retention_amount = (
			0.0
			if skip_retention
			else flt(service_total * retention_pct / 100, 2)
		)
		boq_advance_amount = sum(
			abs(flt(item.amount))
			for item in self.items
			if item.item_code == "ADVANCE-DEDUCTION"
			and item.get("boq_item")
			and not cint(item.get("custom_service_deduction"))
		)
		advance_amount = 0.0
		if not skip_advance:
			remaining_pool = max(0.0, flt(details.get("suggested_advance")) - boq_advance_amount)
			if cint(self.get("custom_advance_after_discount")):
				advance_pct = flt(details.get("advance_percentage"))
				desired = flt(advance_service_base * advance_pct / 100, 2)
				advance_amount = min(desired, remaining_pool)
			else:
				advance_amount = remaining_pool
			advance_amount = flt(advance_amount, 2)

		default_income_account = frappe.db.get_value("Company", self.company, "default_income_account")
		default_cost_center = self.cost_center or frappe.db.get_value("Company", self.company, "cost_center")
		from construction_management.api.boq_invoice import get_or_create_advance_item, get_or_create_retention_item

		self._sync_additional_service_deduction_row(
			"RETENTION-DEDUCTION",
			retention_amount,
			f"Retention deduction ({retention_pct}%) for additional services",
			get_or_create_retention_item,
			default_income_account,
			default_cost_center,
		)
		self._sync_additional_service_deduction_row(
			"ADVANCE-DEDUCTION",
			advance_amount,
			"Advance deduction for additional services",
			get_or_create_advance_item,
			default_income_account,
			default_cost_center,
		)

	def _sync_additional_service_deduction_row(
		self, item_code, amount, description, ensure_item, income_account, cost_center
	):
		rows = [
			item
			for item in self.items
			if item.item_code == item_code and cint(item.get("custom_service_deduction"))
		]
		if amount <= 0:
			self.set("items", [item for item in self.items if item not in rows])
			return

		ensure_item()
		row = rows[0] if rows else None
		if not row:
			row = self.append("items", {})
		row.update(
			{
				"item_code": item_code,
				"item_name": "Retention Deduction" if item_code == "RETENTION-DEDUCTION" else "Advance Deduction",
				"qty": 1,
				"rate": -amount,
				"amount": -amount,
				"description": description,
				"project": self.project,
				"income_account": income_account,
				"cost_center": cost_center,
				"uom": "Nos",
				"stock_uom": "Nos",
				"conversion_factor": 1.0,
				"custom_service_deduction": 1,
			}
		)
		self.set("items", [item for item in self.items if item not in rows[1:]])

	def _advance_release_gl_entries(self, gl_entries, boq_settings):
		"""Net-zero invoice: Dr Advance from Customer / Cr Sales. Ignore merged income lines."""
		advance_account = boq_settings.advance_account
		if not advance_account:
			frappe.throw(_("Set Advance Account in BOQ Settings for {0}").format(self.company))

		amount = sum(
			abs(flt(item.base_amount) or flt(item.amount))
			for item in self.items
			if item.item_code == "ADVANCE-DEDUCTION"
		)
		income_account = next(
			(
				item.income_account
				for item in self.items
				if item.item_code == "ADVANCE-RELEASE" and item.income_account
			),
			None,
		)
		if amount <= 0 or not income_account:
			return gl_entries

		income_accounts = {item.income_account for item in self.items if item.income_account}
		kept = [
			entry
			for entry in gl_entries
			if entry.get("account") not in income_accounts
			and (flt(entry.get("debit")) or flt(entry.get("credit")))
		]
		cost_center = self.cost_center or frappe.get_cached_value("Company", self.company, "cost_center")
		common = {
			"project": self.project,
			"cost_center": cost_center,
			"against": self.customer,
		}
		debit = self.get_gl_dict(
			{"account": advance_account, "debit": amount, **common}
		)
		credit = self.get_gl_dict(
			{"account": income_account, "credit": amount, **common}
		)
		for entry, field in ((debit, "debit"), (credit, "credit")):
			entry.update(
				{
					"transaction_currency": self.currency,
					"transaction_exchange_rate": self.get("conversion_rate") or 1,
					f"{field}_in_transaction_currency": amount,
				}
			)
		return kept + [debit, credit]

	def _settle_additional_discount_to_sales(self, gl_entries, income_accounts=None):
		"""If additional discount left credits high, reduce Sales (or debit it) so books balance."""
		discount = flt(self.base_discount_amount) or flt(self.discount_amount)
		if discount <= 0 or not gl_entries:
			return gl_entries

		precision = self.precision("base_grand_total") or 2
		diff = _gl_map_debit_credit_diff(gl_entries, precision)
		if diff >= -0.5:
			return gl_entries

		amount = flt(min(-diff, discount), precision)
		if amount <= 0:
			return gl_entries

		income_accounts = income_accounts or {
			item.income_account for item in self.items if item.income_account
		}
		template = next(
			(entry for entry in gl_entries if entry.get("account") in income_accounts),
			None,
		)
		income_account = (template or {}).get("account") or next(iter(income_accounts), None)
		if not income_account:
			return gl_entries

		for entry in gl_entries:
			if entry.get("account") != income_account:
				continue
			credit = flt(entry.get("credit"))
			if credit < amount:
				continue
			entry["credit"] = flt(credit - amount, precision)
			for field in (
				"credit_in_account_currency",
				"credit_in_transaction_currency",
				"credit_in_reporting_currency",
			):
				if field in entry and entry.get(field) is not None:
					entry[field] = flt(flt(entry.get(field)) - amount, precision)
			return gl_entries

		cost_center = (template or {}).get("cost_center") or self.cost_center
		debit_entry = self.get_gl_dict(
			{
				"account": income_account,
				"against": self.customer,
				"debit": amount,
				"project": self.project,
				"cost_center": cost_center,
				"remarks": _("Additional discount for {0}").format(self.name),
			}
		)
		debit_entry.update(
			{
				"transaction_currency": self.currency,
				"transaction_exchange_rate": self.get("conversion_rate") or 1,
				"debit_in_transaction_currency": amount,
			}
		)
		gl_entries.append(debit_entry)
		return gl_entries

	def get_gl_entries(self, warehouse_account=None):
		gl_entries = super().get_gl_entries(warehouse_account)

		# If project is not set, keep default ERPNext posting
		if not self.get("project"):
			return gl_entries

		# Fetch BOQ Settings for the company
		if not frappe.db.exists("BOQ Settings", self.company):
			return gl_entries
		boq_settings = frappe.get_doc("BOQ Settings", self.company)
		if self.get("custom_is_advance_release"):
			return self._advance_release_gl_entries(gl_entries, boq_settings)
		retention_account = boq_settings.retention_account
		advance_account = boq_settings.advance_account
		variance_account = boq_settings.varience_account_debit
		variance_item_code = boq_settings.varience_item

		if not (retention_account or advance_account or variance_account):
			# Still need to check if unearned revenue is enabled
			if not boq_settings.enable_so_unearned_revenue_jv:
				return self._settle_additional_discount_to_sales(gl_entries)

		# Reverse the remaining SO unbilled JV balance on invoice (not a % of invoice).
		# Sales = remapped income (work after additional discount, after retention/advance
		# remap) minus remaining unbilled booked at Sales Order. If work is below that
		# unbilled amount, Sales is debited for the shortfall.
		unbilled_revenue_acc = boq_settings.so_unearned_revenue_debit_account
		excluded = set(SO_UNEARNED_EXCLUDED_ITEM_CODES)
		if variance_item_code:
			excluded.add(variance_item_code)

		item_so_map = {}
		boq_item_so_map = {}
		so_reversal_budget = {}

		if boq_settings.get("enable_so_unearned_revenue_jv") and unbilled_revenue_acc and not self.get("custom_is_advance_release"):
			exclude_si = self.name if self.docstatus == 1 else None
			for item in self.items:
				if not item.sales_order or item.item_code in excluded:
					continue
				item_so_map[item.name] = item.sales_order
				if item.boq_item:
					boq_item_so_map[item.boq_item] = item.sales_order

			for so_name in {item.sales_order for item in self.items if item.sales_order}:
				if not find_journal_entry_by_so(so_name):
					continue
				remaining = get_remaining_so_unbilled_balance(
					so_name, unbilled_revenue_acc, exclude_si=exclude_si
				)
				if remaining > 0:
					so_reversal_budget[so_name] = remaining

		applied_unearned_boq_items = set()

		def _resolve_so_for_entry(entry):
			voucher_detail_no = entry.get("voucher_detail_no")
			if voucher_detail_no and voucher_detail_no in item_so_map:
				return item_so_map[voucher_detail_no]
			boq_item = entry.get("boq_item")
			if boq_item and boq_item in boq_item_so_map:
				return boq_item_so_map[boq_item]
			return None

		def _consume_unearned_budget(so_name, credit):
			budget = flt(so_reversal_budget.get(so_name))
			rev_amt = min(budget, credit)
			if rev_amt <= 0:
				return 0
			so_reversal_budget[so_name] = budget - rev_amt
			return rev_amt

		def _get_unearned_reversal_amount(entry):
			credit = flt(entry.get("credit"))
			debit = flt(entry.get("debit"))
			# Standard invoices credit income; returns debit income (same economic sign).
			rev_base = credit if credit > 0 else debit
			if rev_base <= 0:
				return 0

			so_name = _resolve_so_for_entry(entry)
			if so_name and so_name in so_reversal_budget:
				return _consume_unearned_budget(so_name, rev_base)

			# Extra / unlinked Sales lines still take leftover SO unearned on this invoice.
			for leftover_so, leftover in so_reversal_budget.items():
				if leftover > 0:
					return _consume_unearned_budget(leftover_so, rev_base)
			return 0

		def _apply_unearned_reversal(entry, rev_amt):
			if not rev_amt:
				return

			rev_amt = min(flt(rev_amt), flt(entry.get("credit")))
			if not rev_amt:
				return

			new_credit = flt(entry.get("credit")) - rev_amt
			entry["credit"] = new_credit

			if "credit_in_account_currency" in entry:
				entry["credit_in_account_currency"] = new_credit
			if "credit_in_transaction_currency" in entry:
				entry["credit_in_transaction_currency"] = new_credit

			boq_item = entry.get("boq_item")
			voucher_detail_no = entry.get("voucher_detail_no")
			if boq_item:
				applied_unearned_boq_items.add(boq_item)

			unearned_entry = self.get_gl_dict(add_party_if_needed({
				"account": unbilled_revenue_acc,
				"credit": rev_amt,
				"project": entry.get("project"),
				"boq_item": boq_item,
				"bill_no": entry.get("bill_no"),
				"cost_center": entry.get("cost_center"),
				"voucher_detail_no": voucher_detail_no,
				"against": self.customer,
				"remarks": f"Unearned revenue reversal for {self.name}",
			}, unbilled_revenue_acc))

			unearned_entry.update({
				"transaction_currency": self.currency,
				"transaction_exchange_rate": self.get("conversion_rate") or 1,
				"credit_in_transaction_currency": rev_amt,
			})
			new_entries.append(unearned_entry)

		deductions = []
		income_accounts = set()
		for item in self.items:
			if item.income_account:
				income_accounts.add(item.income_account)
			
			target_acc = None
			if item.item_code == "RETENTION-DEDUCTION": target_acc = retention_account
			elif item.item_code == "ADVANCE-DEDUCTION": target_acc = advance_account
			elif variance_item_code and item.item_code == variance_item_code: target_acc = variance_account
			
			if target_acc:
				deductions.append({
					"amount": abs(flt(item.base_amount)), # Base currency
					"transaction_amount": abs(flt(item.amount)), # Transaction currency
					"account": target_acc,
					"boq_item": item.boq_item,
					"bill_no": item.bill_no,
					"cost_center": item.cost_center or self.cost_center,
					"project": item.project or self.project,
					"item_code": item.item_code
				})

		if not deductions and not so_reversal_budget:
			return self._settle_additional_discount_to_sales(gl_entries, income_accounts)

		# 2. Reconstruct entries
		new_entries = []
		processed_deduction_indices = []
		
		def add_party_if_needed(gl_dict, account):
			acc_type = frappe.db.get_value("Account", account, "account_type")
			if acc_type in ["Receivable", "Payable"]:
				gl_dict.update({
					"party_type": "Customer",
					"party": self.customer
				})
			return gl_dict

		for entry in gl_entries:
			# Match income entries (Credits to an account used in items)
			if entry.get("account") in income_accounts and flt(entry.get("credit")) > 0:
				total_gross_up = 0
				total_gross_up_transaction = 0
				for i, d in enumerate(deductions):
					if i in processed_deduction_indices:
						continue
						
					# Loose match: Project + BOQ Item (most reliable)
					match = (d["project"] == entry.get("project") and 
							 d["boq_item"] == entry.get("boq_item"))
					
					# Fallback for parent level entries or if dimensions are slightly inconsistent
					if not match and not entry.get("boq_item") and not d["boq_item"]:
						match = (d["project"] == entry.get("project") and 
								 d["cost_center"] == entry.get("cost_center"))

					if match:
						total_gross_up += d["amount"]
						total_gross_up_transaction += d["transaction_amount"]
						
						# Create separate debit entry
						# For debit entries, get_gl_dict handles conversion if we pass basic info
						# but we want to be explicit about dimensions
						deduction_entry = self.get_gl_dict(add_party_if_needed({
							"account": d["account"],
							"debit": d["amount"],
							"debit_in_account_currency": d["amount"] if entry.get("account_currency") == self.company_currency else d["transaction_amount"],
							"project": d["project"],
							"boq_item": d["boq_item"],
							"bill_no": d["bill_no"],
							"cost_center": d["cost_center"],
							"against": self.customer,
							"remarks": f"{d['item_code']} for {self.name}"
						}, d["account"]))
						
						# Ensure transaction currency fields are set on deduction
						deduction_entry.update({
							"transaction_currency": self.currency,
							"transaction_exchange_rate": self.get("conversion_rate") or 1,
							"debit_in_transaction_currency": d["transaction_amount"]
						})
						
						new_entries.append(deduction_entry)
						processed_deduction_indices.append(i)
				if total_gross_up > 0:
					# Update all currency-specific credit fields for the income entry
					# User wants the Sales credit to include deductions (Gross Delta), 
					# so we always gross up here.
					entry["credit"] = flt(entry.get("credit", 0)) + total_gross_up
					
					if "credit_in_account_currency" in entry:
						if entry.get("account_currency") == self.currency:
							entry["credit_in_account_currency"] = flt(entry.get("credit_in_account_currency", 0)) + total_gross_up
						else:
							entry["credit_in_account_currency"] = flt(entry.get("credit_in_account_currency", 0)) + total_gross_up_transaction
					
					if "credit_in_transaction_currency" in entry:
						entry["credit_in_transaction_currency"] = flt(entry.get("credit_in_transaction_currency", 0)) + total_gross_up_transaction
					
					if "credit_in_reporting_currency" in entry:
						entry["credit_in_reporting_currency"] = flt(entry.get("credit_in_reporting_currency", 0)) + total_gross_up

				# 4b. Unearned: reduce sales by reversal; credit unbilled (by SI row or BOQ item)
				rev_amt = _get_unearned_reversal_amount(entry)
				_apply_unearned_reversal(entry, rev_amt)
			
			# Only append the income entry if it still has a non-zero amount
			# (100% unearned revenue reversal can reduce credit to 0)
			if flt(entry.get("debit"), 2) or flt(entry.get("credit"), 2):
				new_entries.append(entry)

		# 3. Add any unmatched deductions as orphans.
		# A full additional discount leaves no Sales credit to gross up, so those
		# debits must reduce the leftover Sales debit instead of sitting on top of it.
		ungrossed_deduction = 0.0
		for i, d in enumerate(deductions):
			if i not in processed_deduction_indices:
				grossed_into_income = False
				for entry in new_entries:
					if entry.get("account") in income_accounts and flt(entry.get("credit")) > 0:
						entry["credit"] = flt(entry.get("credit", 0)) + d["amount"]
						if "credit_in_transaction_currency" in entry:
							entry["credit_in_transaction_currency"] = flt(entry.get("credit_in_transaction_currency", 0)) + d["transaction_amount"]
						if "credit_in_account_currency" in entry:
							if entry.get("account_currency") == self.currency:
								entry["credit_in_account_currency"] = flt(entry.get("credit_in_account_currency", 0)) + d["transaction_amount"]
							else:
								entry["credit_in_account_currency"] = flt(entry.get("credit_in_account_currency", 0)) + d["amount"]
						grossed_into_income = True
						break

				if not grossed_into_income:
					ungrossed_deduction = flt(ungrossed_deduction + flt(d["amount"]), 2)

				deduction_entry = self.get_gl_dict(add_party_if_needed({
					"account": d["account"],
					"debit": d["amount"],
					"project": d["project"],
					"boq_item": d["boq_item"],
					"bill_no": d["bill_no"],
					"cost_center": d["cost_center"],
					"against": self.customer,
					"remarks": f"{d['item_code']} for {self.name}"
				}, d["account"]))
				
				deduction_entry.update({
					"transaction_currency": self.currency,
					"transaction_exchange_rate": self.get("conversion_rate") or 1,
					"debit_in_transaction_currency": d["transaction_amount"]
				})
				
				new_entries.append(deduction_entry)

		_flush_leftover_so_unbilled(
			self,
			new_entries,
			so_reversal_budget,
			income_accounts,
			unbilled_revenue_acc,
			add_party_if_needed,
			sales_debit_offset=ungrossed_deduction,
		)
		# Final safety: filter out any entries where both debit and credit are 0
		new_entries = [
			e for e in new_entries
			if float(e.get("debit") or 0) or float(e.get("credit") or 0)
		]
		new_entries = _consolidate_income_gl_by_boq_item(
			new_entries,
			income_accounts,
			unbilled_revenue_acc,
		)
		new_entries = _normalize_signed_gl_amounts(new_entries)
		return self._settle_additional_discount_to_sales(new_entries, income_accounts)


DEDUCTION_ITEM_CODES = ("RETENTION-DEDUCTION", "ADVANCE-DEDUCTION")


def link_deduction_rows(items) -> list:
	"""Link unlinked retention/advance rows to their Sales Order's matching deduction line.

	A per-BOQ row follows the order of its BOQ work line; a row without a BOQ item follows the
	invoice's only order. Returns the rows that were linked.
	"""
	work = [row for row in items if row.get("sales_order") and row.item_code not in DEDUCTION_ITEM_CODES]
	so_by_boq = {row.boq_item: row.sales_order for row in work if row.get("boq_item")}
	orders = {row.sales_order for row in work}
	targets = []
	for row in items:
		if row.item_code not in DEDUCTION_ITEM_CODES or row.get("sales_order") or cint(row.get("custom_service_deduction")):
			continue
		sales_order = so_by_boq.get(row.get("boq_item")) or (next(iter(orders)) if len(orders) == 1 else None)
		if sales_order:
			targets.append((row, sales_order))
	if not targets:
		return []
	so_lines = {}
	for line in frappe.get_all(
		"Sales Order Item",
		filters={"parent": ["in", list({so for _row, so in targets})], "item_code": ["in", DEDUCTION_ITEM_CODES]},
		fields=["name", "parent", "item_code", "boq_item"],
		order_by="idx asc",
	):
		so_lines.setdefault((line.parent, line.item_code, line.boq_item or ""), line.name)
	linked = []
	for row, sales_order in targets:
		so_detail = so_lines.get((sales_order, row.item_code, row.get("boq_item") or ""))
		if so_detail:
			row.sales_order = sales_order
			row.so_detail = so_detail
			linked.append(row)
	return linked


def _has_legacy_lump_boq_advance(si_name: str) -> bool:
	"""Older builds created one BOQ Advance Payment without linking the Payment Entry reference."""
	row = frappe.db.sql(
		"""
		SELECT name FROM `tabBOQ Advance Payment`
		WHERE linked_invoice = %s AND docstatus = 1 AND IFNULL(reference, '') = ''
		LIMIT 1
		""",
		si_name,
	)
	return bool(row)


def create_boq_advance_payment_from_pe_allocation(
	si_name: str,
	payment_entry_name: str,
	allocated_amount: float,
	posting_date=None,
	project=None,
):
	"""
	Create one BOQ Advance Payment per Payment Entry allocation against an advance Sales Invoice.

	The PE allocates against grand total (incl. taxes); BOQ advance pool uses net-like amounts,
	so we apply the same net/grand ratio used in patches/sync_partial_advance_payments.py.
	"""
	si = frappe.get_doc("Sales Invoice", si_name)
	if not si.get("custom_is_advanced") or si.docstatus != 1:
		return

	if _has_legacy_lump_boq_advance(si.name):
		# Older behaviour: one BOQ Advance Payment without `reference`; cancel it before using installments.
		return

	if frappe.db.exists(
		"BOQ Advance Payment",
		{
			"linked_invoice": si.name,
			"reference": payment_entry_name,
			"docstatus": ["!=", 2],
		},
	):
		return

	allocated_amount = flt(allocated_amount)
	if allocated_amount <= 0:
		return

	base_gt = flt(si.base_grand_total)
	base_nt = flt(si.base_net_total)
	if base_gt <= 0:
		return

	ratio = base_nt / base_gt
	precision = frappe.get_precision("BOQ Advance Payment", "amount") or 2
	net_amount = flt(allocated_amount * ratio, precision)
	if net_amount <= 0:
		return

	adv = frappe.new_doc("BOQ Advance Payment")
	adv.project = project or si.project
	adv.amount = net_amount
	adv.linked_invoice = si.name
	adv.reference = payment_entry_name
	adv.date = posting_date or si.posting_date
	adv.remarks = _("Advance installment from Payment Entry {0} against {1}").format(
		payment_entry_name, si.name
	)

	adv.flags.ignore_permissions = True
	adv.insert()
	adv.submit()


def sync_boq_advance_payments_from_invoice(si):
	"""Ensure BOQ Advance Payment rows exist for every submitted PE allocation against this advance SI."""
	if isinstance(si, str):
		si = frappe.get_doc("Sales Invoice", si)
	if not si.get("custom_is_advanced") or si.docstatus != 1:
		return

	rows = frappe.db.sql(
		"""
		SELECT per.parent AS pe_name, per.allocated_amount, pe.posting_date, pe.project
		FROM `tabPayment Entry Reference` per
		INNER JOIN `tabPayment Entry` pe ON pe.name = per.parent
		WHERE per.reference_doctype = 'Sales Invoice'
			AND per.reference_name = %s
			AND pe.docstatus = 1
			AND IFNULL(per.allocated_amount, 0) > 0
		""",
		si.name,
		as_dict=True,
	)

	for row in rows:
		create_boq_advance_payment_from_pe_allocation(
			si.name,
			row.pe_name,
			row.allocated_amount,
			posting_date=row.posting_date,
			project=row.project,
		)


def sync_boq_advance_payments(doc):
	"""Compatibility alias for scripts expecting this name (see fix_advance_pool.py)."""
	sync_boq_advance_payments_from_invoice(doc)


def create_boq_advance_payment_from_invoice(invoice):
	"""Sync installment-wise advances from Payment Entries (replaces single lump-sum on full payment)."""
	sync_boq_advance_payments_from_invoice(invoice)


def create_boq_ledger_entry(invoice, item, net_amount=None, retention=0, advance=0, variance=0):
	"""
	Create or Update a BOQ Progress Ledger entry for an invoice item.
	Updates existing PC/PI ledger entry if found to maintain single-row-per-cycle.
	"""
	from construction_management.api.boq_ledger import create_ledger_entry, recalculate_ledger_for_item
	from construction_management.api.boq_invoice_credit import (
		invoice_linked_to_pc_or_pi,
		ledger_source_for_boq_invoice_row,
		row_is_boq_credit_line,
	)

	boq_item = item.boq_item
	amount_to_book = net_amount if net_amount is not None else flt(item.amount)

	if row_is_boq_credit_line(invoice, item) and invoice_linked_to_pc_or_pi(invoice):
		frappe.throw(
			_("Cannot post BOQ credit on invoice {0} linked to Payment Certificate / Proforma.").format(
				invoice.name
			),
			title=_("BOQ Credit Not Allowed"),
		)

	# Try to find an existing ledger entry to update
	ledger_entry = None
	if invoice.custom_payment_certificate:
		ledger_entry = frappe.db.get_value("BOQ Progress Ledger", {
			"payment_certificate": invoice.custom_payment_certificate,
			"boq_item": boq_item,
		}, "name")
	
	if not ledger_entry and invoice.get("custom_proforma_invoice"):
		ledger_entry = frappe.db.get_value("BOQ Progress Ledger", {
			"proforma_invoice": invoice.custom_proforma_invoice,
			"boq_item": boq_item,
		}, "name")

	if not ledger_entry and item.get("sales_order"):
		ledger_entry = frappe.db.get_value("BOQ Progress Ledger", {
			"boq_item": boq_item,
			"reference_doctype": "Sales Order",
			"reference_name": item.sales_order
		}, "name")
		
	if ledger_entry:
		if row_is_boq_credit_line(invoice, item):
			frappe.throw(
				_("Cannot apply BOQ credit to an existing Payment Certificate / Proforma ledger row for {0}.").format(
					boq_item
				),
				title=_("BOQ Credit Not Allowed"),
			)
		# Update existing entry with Tax Invoice details
		frappe.db.set_value(
			"BOQ Progress Ledger",
			ledger_entry,
			{
				"tax_invoice": invoice.name,
				"tax_invoice_amount": flt(amount_to_book),
				"source": "Invoice",
				"amount": flt(amount_to_book),
				"retention_amount": flt(retention),
				"advance_deduction": flt(advance),
				"variance": flt(variance)
			},
			update_modified=False
		)
		
		recalculate_ledger_for_item(boq_item)
		return

	if invoice.custom_payment_certificate or invoice.get("custom_proforma_invoice") or any(it.get("sales_order") for it in invoice.items):
		frappe.logger().warning(
			f"Missing ledger row for BOQ Item {boq_item} on invoice {invoice.name}; skipping creation to avoid duplication."
		)
		return
	
	existing = frappe.db.get_value(
		"BOQ Progress Ledger",
		{
			"boq_item": boq_item,
			"reference_doctype": "Sales Invoice",
			"reference_name": invoice.name
		},
		"name"
	)
	if existing:
		return

	ledger_source = ledger_source_for_boq_invoice_row(invoice, item)

	create_ledger_entry(
		boq_item=boq_item,
		qty=flt(item.qty),
		amount=flt(amount_to_book),
		source=ledger_source,
		reference_doctype="Sales Invoice",
		reference_name=invoice.name,
		posting_date=invoice.posting_date or today(),
		remarks=f"Invoice {invoice.name}",
		tax_invoice=invoice.name,
		tax_invoice_amount=flt(amount_to_book),
		retention_amount=flt(retention),
		advance_deduction=flt(advance),
		variance=flt(variance)
	)
	
	recalculate_ledger_for_item(boq_item)


def create_boq_reversal_entry(invoice, item):
	"""
	Undo Tax Invoice impact on the existing BOQ Progress Ledger row.
	"""
	from construction_management.api.boq_ledger import recalculate_ledger_for_item
	
	boq_item = item.boq_item
	is_orphan = not invoice.custom_payment_certificate and not invoice.get("custom_proforma_invoice") and not item.get("sales_order")
	
	ledger_entry = None
	if invoice.custom_payment_certificate:
		ledger_entry = frappe.db.get_value(
			"BOQ Progress Ledger",
			{
				"boq_item": boq_item,
				"payment_certificate": invoice.custom_payment_certificate
			},
			"name"
		)
	
	if not ledger_entry and invoice.get("custom_proforma_invoice"):
		ledger_entry = frappe.db.get_value(
			"BOQ Progress Ledger",
			{
				"boq_item": boq_item,
				"proforma_invoice": invoice.custom_proforma_invoice
			},
			"name"
		)
	
	if not ledger_entry and item.get("sales_order"):
		ledger_entry = frappe.db.get_value(
			"BOQ Progress Ledger",
			{
				"boq_item": boq_item,
				"reference_doctype": "Sales Order",
				"reference_name": item.sales_order
			},
			"name"
		)
	
	if not ledger_entry:
		ledger_entry = frappe.db.get_value(
			"BOQ Progress Ledger",
			{
				"boq_item": boq_item,
				"tax_invoice": invoice.name
			},
			"name"
		)
	
	if ledger_entry:
		if is_orphan:
			frappe.flags.allow_boq_ledger_deletion = True
			try:
				frappe.delete_doc("BOQ Progress Ledger", ledger_entry, force=1, ignore_permissions=True)
			finally:
				frappe.flags.allow_boq_ledger_deletion = False
		else:
			# Get original proforma/order amount to restore
			orig_val = frappe.db.get_value("BOQ Progress Ledger", ledger_entry, "proforma_amount")
			
			frappe.db.set_value(
				"BOQ Progress Ledger",
				ledger_entry,
				{
					"tax_invoice": None,
					"tax_invoice_amount": 0,
					"amount": flt(orig_val), # Restore original value
					"remarks": f"Reversal of Invoice {invoice.name}",
					"source": "Order" if item.get("sales_order") else ("Proforma" if invoice.get("custom_proforma_invoice") else "Adjustment")
				},
				update_modified=False
			)
		
		recalculate_ledger_for_item(boq_item)


def update_boq_item_after_invoice(boq_item_name):
	"""
	Update BOQ Item calculated fields after invoice submit/cancel.
	"""
	boq_item = frappe.get_doc("BOQ Item", boq_item_name)
	boq_item.current_qty = 0
	boq_item.calculate_amounts()
	boq_item.update_billing_status()
	boq_item.db_update()
	
	if boq_item.parent_bill:
		bill = frappe.get_doc("BOQ Bill", boq_item.parent_bill)
		bill.calculate_totals()
		bill.db_update()
	
	if boq_item.project_boq:
		project_boq = frappe.get_doc("Project BOQ", boq_item.project_boq)
		project_boq.calculate_totals()
		project_boq.db_update()
