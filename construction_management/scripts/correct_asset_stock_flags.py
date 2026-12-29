"""Correct catalogue items that are fixed assets and also maintain stock (ERPNext does not allow both).

An Asset item that maintains stock and is not a fixed asset is a valid choice in the catalogue form
("Maintain stock?"), so those are left alone unless they are listed below.

Check (applies every change, verifies it, then undoes it; nothing is saved):
    bench --site <site> execute construction_management.scripts.correct_asset_stock_flags.run
Apply (take a backup first):
    bench --site <site> execute construction_management.scripts.correct_asset_stock_flags.run --kwargs "{'apply': 1}"

What happens to each item:
- no active stock ledger entry (none, or only from cancelled documents): Maintain Stock off, stays a fixed asset;
- listed in KEEP_AS_STOCK: stays a stock item, type becomes Stockable, Is Fixed Asset off;
- listed in REPLACE: a new asset item is used from now on, and old documents are never edited. The old item is disabled
  when nothing is in stock, on order, unbilled or in a draft; until then it stays active as a plain stock item, so it can
  be finished. Run the script again later to disable it;
- anything else: reported as "needs a decision", never changed.

Stock ledger, bins and GL entries are never written. If their totals move, everything is rolled back.
"""

from unittest.mock import patch

import frappe
from frappe.utils import cint, flt

# Stockable, not Consumable: consumables are issued automatically on receipt, which would change how these work today.
# Sites use these up, and an asset can't be issued as material in a DPR.
KEEP_AS_STOCK = (
	"14 MM LIFELINE ROPE 50 METER",
	"ARMOUR CABLE 150MM",
	"ARMOURED CABLE 25MM",
	"ARMOURED CABLE 35MM",
	"FIRST AID KIT",
)
# Old stock item -> its asset item, when one already exists under another code (None: item code + NEW_CODE_SUFFIX).
REPLACE = {
	"CP-FIRE_EXTINGUISHER_CO2__5KG": "CP-FIRE_EXTINGUISHER_CO2_5KG",
	"FIRE EXTINGUISHER DCP 6KG": None,
	"FIRE EXTINGUSHERS DRY POWDER": None,
	"LAMINATION MACHINE": None,
	"LIFTING CHAIN": None,
	"PROPANE HIGH PRESSURE REGULATOR WITH GUAGE": None,
	"WALKIE-TALKIE": None,
	"WATER BARRIER": None,
}
NEW_CODE_SUFFIX = " - ASSET"
DEFAULT_ASSET_CATEGORY = "Tools & Equipments"


def run(apply=0):
	apply = cint(apply)
	frappe.set_user("Administrator")
	before = _totals()
	rows = []
	# Hooks must not commit half-way: either everything is right or nothing is kept.
	with patch.object(frappe.db, "commit"):
		for name in _affected():
			rows.append(_correct(name))
		after = _totals()
	failed = [r for r in rows if r["result"].startswith("ERROR")]
	same = before == after
	_print(rows, before, after)
	if apply and same and not failed:
		frappe.db.commit()
		print("\nAPPLIED.")
	else:
		frappe.db.rollback()
		frappe.clear_cache(doctype="Item")
		for name in [r["item"] for r in rows]:
			frappe.clear_document_cache("Item", name)
		if failed or not same:
			print("\nNOT APPLIED: fix the errors above first. Nothing was saved.")
		else:
			print("\nCHECK ONLY: every change worked and was undone. Nothing was saved.")


def _affected():
	return frappe.db.sql_list(
		"""select name from `tabItem`
		where is_stock_item = 1 and disabled = 0 and controlled_procurement_catalog = 1
			and (is_fixed_asset = 1 or name in %s or (controlled_item_type = 'Asset' and name in %s))
		order by name""",
		(tuple(REPLACE), KEEP_AS_STOCK),
	)


def _facts(name):
	return frappe._dict(
		ledger=frappe.db.count("Stock Ledger Entry", {"item_code": name, "is_cancelled": 0}),
		cancelled=frappe.db.count("Stock Ledger Entry", {"item_code": name, "is_cancelled": 1}),
		qty=flt(frappe.db.sql("select sum(actual_qty) from tabBin where item_code = %s", name)[0][0]),
		assets=frappe.db.count("Asset", {"item_code": name, "docstatus": ["<", 2]}),
		open_orders=frappe.db.sql_list(
			"""select distinct po.name from `tabPurchase Order Item` i join `tabPurchase Order` po on po.name = i.parent
			where i.item_code = %s and po.docstatus = 1 and i.received_qty < i.qty
				and po.status in ('To Receive', 'To Receive and Bill')""",
			name,
		),
		unbilled=frappe.db.sql_list(
			"""select distinct pr.name from `tabPurchase Receipt Item` i join `tabPurchase Receipt` pr on pr.name = i.parent
			where i.item_code = %s and pr.docstatus = 1 and pr.is_return = 0 and i.billed_amt < i.amount
				and pr.status in ('To Bill', 'Partly Billed')""",
			name,
		),
		drafts=[
			parent
			for doctype in ("Purchase Order Item", "Purchase Receipt Item", "Purchase Invoice Item", "Stock Entry Detail")
			for parent in frappe.get_all(doctype, {"item_code": name, "docstatus": 0}, pluck="parent", distinct=True)
		],
	)


def _correct(name):
	facts = _facts(name)
	frappe.db.savepoint("asset_item")
	try:
		if name in REPLACE:
			result = "HELD: has Asset records" if facts.assets else _replace(name, facts)
		elif not facts.ledger and not facts.qty:
			result = _turn_stock_off(name)
		elif name in KEEP_AS_STOCK:
			result = "HELD: has Asset records" if facts.assets else _keep_as_stock(name)
		else:
			result = "NEEDS A DECISION: has stock history"
	except Exception as e:
		frappe.db.rollback(save_point="asset_item")
		frappe.clear_messages()
		result = f"ERROR: {frappe.utils.strip_html(str(e))}"
	return {"item": name, **facts, "result": result}


def _save(item):
	item.flags.controlled_procurement_api = True
	item.save(ignore_permissions=True)


def _turn_stock_off(name):
	# ERPNext refuses this in the form because of the receipts, although none has active stock entries.
	frappe.db.set_value("Item", name, {"is_stock_item": 0, "is_fixed_asset": 1})
	frappe.clear_document_cache("Item", name)
	item = frappe.get_doc("Item", name)
	item.asset_category = item.asset_category or DEFAULT_ASSET_CATEGORY
	_save(item)  # proves the Item form accepts it now
	item.add_comment("Comment", "Maintain Stock turned off: fixed asset without active stock ledger entries.")
	return "Maintain Stock OFF, fixed asset"


def _keep_as_stock(name):
	item = frappe.get_doc("Item", name)
	item.update({"is_fixed_asset": 0, "asset_category": None, "controlled_item_type": "Stockable"})
	if item.meta.has_field("auto_create_assets"):
		item.auto_create_assets = 0
	_save(item)
	item.add_comment("Comment", "Changed from Asset to Stockable: the item has stock history.")
	return "Stock item, type Stockable"


def _replace(name, facts):
	new_code = REPLACE[name] or f"{name}{NEW_CODE_SUFFIX}"
	pending = bool(facts.qty or facts.open_orders or facts.unbilled or facts.drafts)
	old = frappe.get_doc("Item", name)
	if frappe.db.exists("Item", new_code):
		new = frappe.db.get_value("Item", new_code, ["is_stock_item", "is_fixed_asset", "disabled"], as_dict=True)
		if new.is_stock_item or not new.is_fixed_asset or new.disabled:
			frappe.throw(f"{new_code} exists but is not an active fixed asset without stock")
		done = f"Asset item {new_code} already there"
	else:
		new = frappe.copy_doc(old)
		new.item_code = new_code
		new.update(
			{
				"is_stock_item": 0,
				"is_fixed_asset": 1,
				"asset_category": old.asset_category or DEFAULT_ASSET_CATEGORY,
				"controlled_item_type": "Asset",
				"opening_stock": 0,
			}
		)
		if pending:  # both stay active for a while, so people must be able to tell them apart
			new.item_name = f"{old.item_name.strip()}{NEW_CODE_SUFFIX}"
		new.flags.controlled_procurement_api = True
		new.insert(ignore_permissions=True)
		done = f"New asset item {new_code}"
	# First make the old one a plain stock item: ERPNext won't save, or disable, a fixed asset with stock history.
	if old.is_fixed_asset or old.controlled_item_type == "Asset":
		_keep_as_stock(name)
		old = frappe.get_doc("Item", name)
	if not pending:
		old.disabled = 1
		_save(old)
		old.add_comment("Comment", f"Replaced by asset item {new_code}.")
		return f"{done}, old one disabled"
	return f"{done}, old one stays active until its stock, orders, bills and drafts are finished"


def _totals():
	return {
		"stock ledger": frappe.db.sql(
			"select count(*), sum(actual_qty), sum(stock_value_difference) from `tabStock Ledger Entry`"
		)[0],
		"bins": frappe.db.sql("select sum(actual_qty), sum(stock_value) from tabBin")[0],
		"GL": frappe.db.sql("select count(*), sum(debit), sum(credit) from `tabGL Entry`")[0],
	}


def _print(rows, before, after):
	for r in rows:
		print(f"\n{r['item']}")
		print(
			f"   ledger entries {r['ledger']} (+{r['cancelled']} cancelled), in stock {flt(r['qty']):g}, assets {r['assets']}, "
			f"open LPO {', '.join(r['open_orders']) or 'none'}, unbilled {', '.join(r['unbilled']) or 'none'}, "
			f"drafts {', '.join(r['drafts']) or 'none'}"
		)
		print(f"   -> {r['result']}")
	print()
	for key in before:
		print(f"{key} totals: {'unchanged' if before[key] == after[key] else f'CHANGED {before[key]} -> {after[key]}'}")
