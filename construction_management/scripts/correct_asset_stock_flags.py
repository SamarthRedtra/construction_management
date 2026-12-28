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
- listed in REPLACE: a new asset item is created and the old one disabled, only when nothing is in stock or on order;
- anything else: reported as "needs a decision", never changed.

Stock ledger, bins and GL entries are never written. If their totals move, everything is rolled back.
"""

from unittest.mock import patch

import frappe
from frappe.utils import cint, flt

# Stockable, not Consumable: consumables are issued automatically on receipt, which would change how these work today.
KEEP_AS_STOCK = (
	"14 MM LIFELINE ROPE 50 METER",
	"ARMOUR CABLE 150MM",
	"ARMOURED CABLE 25MM",
	"ARMOURED CABLE 35MM",
	"CP-FIRE_EXTINGUISHER_CO2__5KG",
	"FIRE EXTINGUISHER DCP 6KG",
	"FIRE EXTINGUSHERS DRY POWDER",
	"FIRST AID KIT",
	"LIFTING CHAIN",
	"PROPANE HIGH PRESSURE REGULATOR WITH GUAGE",
	"WATER BARRIER",
)
REPLACE = ("LAMINATION MACHINE", "WALKIE-TALKIE")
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
			and (is_fixed_asset = 1 or (controlled_item_type = 'Asset' and name in %s))
		order by name""",
		(KEEP_AS_STOCK + REPLACE,),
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
	)


def _correct(name):
	facts = _facts(name)
	frappe.db.savepoint("asset_item")
	try:
		if not facts.ledger and not facts.qty:
			result = _turn_stock_off(name)
		elif name in KEEP_AS_STOCK:
			result = "HELD: has Asset records" if facts.assets else _keep_as_stock(name)
		elif name in REPLACE:
			if facts.qty or facts.open_orders or facts.assets:
				result = "HELD: receive or close the open LPO, clear stock, then run again"
			else:
				result = _replace(name)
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


def _replace(name):
	old = frappe.get_doc("Item", name)
	new = frappe.copy_doc(old)
	new.item_code = f"{name}{NEW_CODE_SUFFIX}"
	new.update(
		{
			"is_stock_item": 0,
			"is_fixed_asset": 1,
			"asset_category": old.asset_category or DEFAULT_ASSET_CATEGORY,
			"controlled_item_type": "Asset",
			"opening_stock": 0,
		}
	)
	old.disabled = 1
	_save(old)
	new.flags.controlled_procurement_api = True
	new.insert(ignore_permissions=True)
	old.add_comment("Comment", f"Replaced by asset item {new.name}.")
	return f"New asset item {new.name}, old one disabled"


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
			f"open LPO {', '.join(r['open_orders']) or 'none'}"
		)
		print(f"   -> {r['result']}")
	print()
	for key in before:
		print(f"{key} totals: {'unchanged' if before[key] == after[key] else f'CHANGED {before[key]} -> {after[key]}'}")
