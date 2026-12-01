# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

from frappe.tests import UnitTestCase

from construction_management.api import controlled_procurement as catalog


class TestAssetCatalogTypeChange(UnitTestCase):
	def _item_get_value(self, item_code, field):
		def _get_value(doctype, name, fieldname, *args, **kwargs):
			if doctype != "Item" or name != item_code:
				return None
			if fieldname == "controlled_item_type":
				return field["controlled_item_type"]
			if fieldname == "is_fixed_asset":
				return field["is_fixed_asset"]
			return None

		return _get_value

	@patch("construction_management.api.controlled_procurement.frappe.db.exists")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	def test_blocks_asset_to_consumable_with_submitted_assets(self, get_value, exists):
		get_value.side_effect = self._item_get_value(
			"ITEM-A", {"controlled_item_type": "Asset", "is_fixed_asset": 1}
		)

		def _exists(doctype, filters=None, *args, **kwargs):
			if doctype == "Item" and filters == "ITEM-A":
				return True
			return doctype == "Asset" and filters == {"item_code": "ITEM-A", "docstatus": 1}

		exists.side_effect = _exists

		with self.assertRaises(Exception):
			catalog.validate_catalog_item_type_change("ITEM-A", catalog.CONSUMABLE, "Asset")

	@patch("construction_management.api.controlled_procurement.frappe.db.exists")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	def test_blocks_consumable_to_asset_with_stock_ledger(self, get_value, exists):
		get_value.side_effect = self._item_get_value(
			"ITEM-C", {"controlled_item_type": "Consumable", "is_fixed_asset": 0}
		)

		def _exists(doctype, filters=None, *args, **kwargs):
			if doctype == "Item" and filters == "ITEM-C":
				return True
			return doctype == "Stock Ledger Entry" and filters == {
				"item_code": "ITEM-C",
				"is_cancelled": 0,
			}

		exists.side_effect = _exists

		with self.assertRaises(Exception):
			catalog.validate_catalog_item_type_change("ITEM-C", catalog.ASSET, "Consumable")

	@patch("construction_management.api.controlled_procurement.frappe.db.exists")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	def test_preflight_reason_none_when_allowed(self, get_value, exists):
		get_value.side_effect = self._item_get_value(
			"ITEM-OK", {"controlled_item_type": "Consumable", "is_fixed_asset": 0}
		)

		def _exists(doctype, filters=None, *args, **kwargs):
			if doctype == "Item" and filters == "ITEM-OK":
				return True
			return False

		exists.side_effect = _exists

		self.assertIsNone(
			catalog.catalog_item_type_change_blocked("ITEM-OK", catalog.ASSET, "Consumable")
		)

	@patch("construction_management.api.controlled_procurement.frappe.db.exists")
	def test_asset_with_stock_ledger_stays_a_stock_item(self, exists):
		exists.return_value = True
		flags = catalog._catalog_item_stock_flags("FIRE EXTINGUISHER DCP 6KG", catalog.ASSET, "Plant")
		self.assertEqual(flags, {"is_stock_item": 1, "is_fixed_asset": 0, "asset_category": None})

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=False)
	def test_asset_without_stock_ledger_becomes_fixed_asset(self, exists):
		flags = catalog._catalog_item_stock_flags("NEW-ASSET", catalog.ASSET, "Plant")
		self.assertEqual(flags, {"is_stock_item": 0, "is_fixed_asset": 1, "asset_category": "Plant"})
		exists.assert_called_once()