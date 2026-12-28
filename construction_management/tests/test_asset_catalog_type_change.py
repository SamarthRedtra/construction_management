# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import patch

import frappe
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


class TestAssetMaintainStock(UnitTestCase):
	"""The "Maintain stock?" tick box of Asset items: off unless chosen."""

	def _choice(self, requested, item=None, ledger=False, assets=False, linked=None):
		def exists(doctype, *args):
			return {"Stock Ledger Entry": ledger, "Asset": assets}[doctype]

		doc = frappe._dict(_get_linked_submitted_documents=lambda fields: linked)
		with (
			patch.object(catalog.frappe.db, "get_value", return_value=item and frappe._dict(item)),
			patch.object(catalog.frappe.db, "exists", side_effect=exists),
			patch.object(catalog.frappe, "get_doc", return_value=doc),
		):
			return catalog._catalog_maintain_stock(item and item["name"], requested)

	FIXED = {"name": "A", "controlled_item_type": "Asset", "is_stock_item": 0}
	STOCK = {"name": "A", "controlled_item_type": "Asset", "is_stock_item": 1}

	def test_new_item_is_off_by_default(self):
		self.assertEqual(self._choice(None), 0)
		self.assertEqual(self._choice(0), 0)
		self.assertEqual(self._choice(1), 1)

	def test_not_asked_keeps_what_the_item_has(self):
		self.assertEqual(self._choice(None, self.FIXED), 0)
		self.assertEqual(self._choice(None, self.STOCK), 1)
		self.assertEqual(self._choice(None, self.STOCK, ledger=True), 1)
		self.assertEqual(self._choice(None, {**self.STOCK, "controlled_item_type": "Stockable"}), 0)

	def test_cannot_turn_off_with_stock_history(self):
		self.assertRaises(frappe.ValidationError, self._choice, 0, self.STOCK, ledger=True)

	def test_cannot_turn_on_with_asset_records(self):
		self.assertRaises(frappe.ValidationError, self._choice, 1, self.FIXED, assets=True)

	def test_cannot_change_once_used_in_documents(self):
		linked = frappe._dict(doctype="Purchase Order", docname="LPO-1")
		self.assertRaises(frappe.ValidationError, self._choice, 1, self.FIXED, linked=linked)
		self.assertEqual(self._choice(1, self.FIXED), 1)
		self.assertEqual(self._choice(0, self.FIXED, linked=linked), 0)

	def test_flags_follow_the_choice(self):
		with patch.object(catalog.frappe.db, "exists", return_value=False):
			on = catalog._catalog_item_stock_flags(None, catalog.ASSET, "Plant", 1)
			off = catalog._catalog_item_stock_flags(None, catalog.ASSET, "Plant", 0)
		self.assertEqual(on, {"is_stock_item": 1, "is_fixed_asset": 0, "asset_category": None})
		self.assertEqual(off, {"is_stock_item": 0, "is_fixed_asset": 1, "asset_category": "Plant"})

	def test_which_items_hold_stock(self):
		def holds(item_type, stock, fixed=0):
			return catalog._holds_stock(
				frappe._dict(controlled_item_type=item_type, is_stock_item=stock, is_fixed_asset=fixed)
			)

		self.assertTrue(holds("Stockable", 1) and holds("Consumable", 1) and holds("Asset", 1))
		self.assertFalse(holds("Asset", 0, 1) or holds("Asset", 1, 1) or holds("Service", 1) or holds("Stockable", 0))

	def test_edit_form_gets_the_item_type_and_choice(self):
		with (
			patch.object(catalog, "_require"),
			patch.object(catalog, "_catalog_item", return_value=frappe._dict(name="A")),
			patch.object(catalog, "_item_expense_account", return_value=""),
			patch.object(catalog, "_active_company", return_value="MRG"),
			patch.object(catalog.frappe.db, "get_value", side_effect=[0, frappe._dict(self.STOCK), "", 0]),
		):
			form = catalog.get_catalog_item_edit_form("A")
		self.assertEqual((form.item_type, form.maintain_stock), ("Asset", 1))
