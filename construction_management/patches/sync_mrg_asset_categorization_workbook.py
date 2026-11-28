# Copyright (c) 2026, Construction Management
# License: MIT

"""Sync MRG catalog Asset items from Asset Categorization workbook (Sheet 1 + Sheet 2)."""

from __future__ import annotations

import frappe
from frappe.utils import cint

from construction_management.api import controlled_procurement as catalog

PATCH_NOTE = "construction_management: sync_mrg_asset_categorization_workbook"

# Sheet 1 — catalog type Asset; ERPNext fixed-asset fields missing
SHEET1_ROWS = [
	("PROPANE HIGH PRESSURE REGULATOR WITH GUAGE", "Tools & Equipments"),
	("WALKIE-TALKIE", "Tools & Equipments"),
	("LAMINATION MACHINE", "Computer, Printers & Accessories- Office"),
	("FIRE EXTINGUISHER DCP 6KG", "Tools & Equipments"),
	("14 MM LIFELINE ROPE 50 METER", "Tools & Equipments"),
	("WATER BARRIER", "Tools & Equipments"),
	("ARMOURED CABLE 35MM", "Tools & Equipments"),
	("ARMOURED CABLE 25MM", "Tools & Equipments"),
	("ARMOUR CABLE 150MM", "Tools & Equipments"),
	("HIGH PRESSURE REGULATOR", "Tools & Equipments"),
	("LIFTING CHAIN", "Tools & Equipments"),
	("FIRE EXTINGUSHERS DRY POWDER", "Tools & Equipments"),
	("FIRST AID KIT", "Tools & Equipments"),
]

# Sheet 2 — type reclassifications (after preflight)
SHEET2_ROWS = [
	("SMOKE DETECTOR", "Consumable", ""),
	("BATON LIGHT GREEN WITH BATTERY", "Consumable", ""),
	("BATON LIGHT RED WITH BATTERY", "Consumable", ""),
	("SAFETY CONES", "Consumable", ""),
	("ALLUMINIUM LADDER A TYPE 3.0MTR", "Asset", "Tools & Equipments"),
	("ALLUMINIUM LADDER A TYPE 2.0MTR", "Asset", "Tools & Equipments"),
	("PALLET JACK TROLLEY 3.0 TON", "Asset", "Tools & Equipments"),
]


def execute() -> None:
	result = run()
	frappe.logger("controlled_procurement").info({"event": PATCH_NOTE, **result})


def run() -> dict:
	sheet1 = _apply_sheet1()
	sheet2 = _apply_sheet2()
	return {"sheet1": sheet1, "sheet2": sheet2}


def _apply_sheet1() -> dict:
	updated, skipped = [], []
	for item_code, category in SHEET1_ROWS:
		if not frappe.db.exists("Item", item_code):
			skipped.append({"item_code": item_code, "reason": "missing item"})
			continue
		if not frappe.db.exists("Asset Category", category):
			skipped.append({"item_code": item_code, "reason": f"missing Asset Category {category}"})
			continue
		try:
			_apply_item_master(
				item_code,
				catalog.ASSET,
				asset_category=category,
				sync_flags_only=True,
			)
			updated.append(item_code)
		except Exception as exc:
			skipped.append({"item_code": item_code, "reason": str(exc)})
	return {"updated": updated, "skipped": skipped}


def _apply_sheet2() -> dict:
	updated, skipped = [], []
	for item_code, new_type, category in SHEET2_ROWS:
		if not frappe.db.exists("Item", item_code):
			skipped.append({"item_code": item_code, "reason": "missing item"})
			continue
		current_type = frappe.db.get_value("Item", item_code, "controlled_item_type")
		block = catalog.catalog_item_type_change_blocked(item_code, new_type, current_type)
		if block:
			skipped.append({"item_code": item_code, "reason": block})
			continue
		if new_type == catalog.ASSET:
			if not category or not frappe.db.exists("Asset Category", category):
				skipped.append({"item_code": item_code, "reason": f"missing Asset Category {category}"})
				continue
		try:
			_apply_item_master(item_code, new_type, asset_category=category or None)
			updated.append(item_code)
		except Exception as exc:
			skipped.append({"item_code": item_code, "reason": str(exc)})
	return {"updated": updated, "skipped": skipped}


def _apply_item_master(
	item_code: str,
	item_type: str,
	asset_category: str | None = None,
	sync_flags_only: bool = False,
) -> None:
	item = frappe.get_doc("Item", item_code)
	if sync_flags_only and item_type == catalog.ASSET:
		item.controlled_item_type = catalog.ASSET
		item.is_stock_item = 0
		item.is_fixed_asset = 1
		item.asset_category = asset_category
	elif item_type in catalog.STOCK_TYPES:
		item.controlled_item_type = item_type
		item.is_stock_item = 1
		item.is_fixed_asset = 0
		item.asset_category = None
	elif item_type == catalog.ASSET:
		item.controlled_item_type = catalog.ASSET
		item.is_stock_item = 0
		item.is_fixed_asset = 1
		item.asset_category = asset_category
	else:
		item.controlled_item_type = item_type
		item.is_stock_item = 0
		item.is_fixed_asset = 0
		item.asset_category = None
	if not cint(item.controlled_procurement_catalog):
		item.controlled_procurement_catalog = 1
	item.flags.controlled_procurement_api = True
	item.save(ignore_permissions=True)