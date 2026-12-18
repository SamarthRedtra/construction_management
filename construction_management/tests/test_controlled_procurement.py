from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.api import controlled_procurement
from construction_management.api import item_tree_part_2_expanded_import as expanded_import


class TestControlledProcurement(UnitTestCase):
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	def test_workbook_uom_aliases(self, exists):
		self.assertEqual(controlled_procurement._catalog_uom("Nos."), "Nos")
		self.assertEqual(controlled_procurement._catalog_uom("TON"), "Tonne")
		self.assertEqual(controlled_procurement._catalog_uom("HRS"), "Hour")
		self.assertEqual(controlled_procurement._catalog_uom("Monthly"), "Months")
		self.assertEqual(controlled_procurement._catalog_uom("ROLL"), "ROLL")
		self.assertEqual([call.args for call in exists.call_args_list],
			[("UOM", "Nos"), ("UOM", "Tonne"), ("UOM", "Hour"), ("UOM", "Months"), ("UOM", "ROLL")])

	def test_expanded_import_adopts_only_an_exact_uom_match(self):
		row = {"item_name": "Binder Clip", "item_type": "Consumable", "stock_uom": "PKT"}
		entry = {"source_row": 1, "item_name": "Binder Clip"}
		legacy = SimpleNamespace(name="BINDER-CLIP-PKT", controlled_procurement_catalog=0, stock_uom="PKT")

		action, result_item = expanded_import._item_action([legacy], row, [], [entry])
		self.assertEqual((action, result_item), ("Adopt", "BINDER-CLIP-PKT"))

		action, result_item = expanded_import._item_action([], row, [], [entry])
		self.assertEqual((action, result_item), ("Create", ""))

	def test_expanded_import_keeps_distinct_supplier_prices(self):
		entries = [
			{"supplier": "SUP-1", "rate": 10, "item_group": "Products", "asset_category": "", "expense_account": "", "source_row": 1, "item_name": "Paper"},
			{"supplier": "SUP-2", "rate": 12, "item_group": "Products", "asset_category": "", "expense_account": "", "source_row": 2, "item_name": "Paper"},
		]
		held = []

		self.assertEqual(expanded_import._deduplicate_identity(entries, held), entries)
		self.assertEqual(held, [])

		entries[1]["supplier"] = "SUP-1"
		self.assertEqual(expanded_import._deduplicate_identity(entries, held), [])
		self.assertEqual(len(held), 2)

	def test_unique_catalog_rows_prefers_original_item_code(self):
		rows = [
			frappe._dict(name="CP-GR-118665-2", item_name="Lubricant Grease", item_group="Tools", stock_uom="Nos", controlled_item_type="Consumable"),
			frappe._dict(name="CP-OTHER", item_name="Other Item", item_group="Tools", stock_uom="Nos", controlled_item_type="Consumable"),
			frappe._dict(name="CP-GR-118665", item_name="Lubricant Grease", item_group="Tools", stock_uom="Nos", controlled_item_type="Consumable"),
		]

		result = controlled_procurement._unique_catalog_rows(rows)

		self.assertEqual([row.name for row in result], ["CP-OTHER", "CP-GR-118665"])

	@patch("construction_management.api.controlled_procurement.frappe.db.sql")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_unique_catalog_picker_counts_and_paginates_unique_items(self, _require, _company, sql):
		sql.return_value = [
			frappe._dict(name="CP-GR-118665", item_name="Lubricant Grease", item_group="Tools", stock_uom="Nos", controlled_item_type="Consumable"),
			frappe._dict(name="CP-GR-118665-2", item_name="Lubricant Grease", item_group="Tools", stock_uom="Nos", controlled_item_type="Consumable"),
			frappe._dict(name="CP-SPRING", item_name="Spring", item_group="Tools", stock_uom="Nos", controlled_item_type="Consumable"),
		]

		result = controlled_procurement.get_catalog(unique_items=1, page_length=1)

		self.assertEqual(result["total_count"], 2)
		self.assertEqual([row.name for row in result["rows"]], ["CP-GR-118665"])
		sql.assert_called_once()

	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	@patch("construction_management.api.controlled_procurement.frappe.get_all", return_value=["CP-GR-118665-2", "CP-GR-118665"])
	def test_existing_catalog_item_prefers_original_item_code(self, get_all, get_doc):
		row = SimpleNamespace(item_name="Lubricant Grease", item_group="Tools", stock_uom="Nos", item_type="Consumable")

		controlled_procurement._existing_catalog_item(row)

		self.assertEqual(get_doc.call_args.args, ("Item", "CP-GR-118665"))
		self.assertEqual(get_all.call_args.kwargs["filters"]["controlled_procurement_catalog"], 1)

	def test_expanded_import_uses_the_agreed_accounting_mappings(self):
		self.assertEqual(
			expanded_import._accounting_mapping("Asset", "SCAFFOLDING & FORMWORK"),
			("Scaffolding Item", ""),
		)
		self.assertEqual(
			expanded_import._accounting_mapping("Service", "TESTING & CERTIFICATION"),
			("", "Professional Charges - MRG"),
		)

	@patch("construction_management.api.controlled_procurement._existing_catalog_item", return_value=None)
	@patch("construction_management.api.controlled_procurement._add_supplier_and_price", return_value="")
	@patch("construction_management.api.controlled_procurement.frappe.new_doc")
	def test_multiple_supplier_prices_create_one_catalog_item(self, new_doc, add_supplier, _existing):
		item = new_doc.return_value
		item.name = "CP-PAPER"
		item.is_new.return_value = True
		rows = [
			SimpleNamespace(action="Create", result_item="", item_code="", item_name="Paper", item_group="Products",
				item_type="Consumable", stock_uom="PKT", asset_category="", expense_account="", supplier="SUP-1", rate=10),
			SimpleNamespace(action="Create", result_item="", item_code="", item_name="Paper", item_group="Products",
				item_type="Consumable", stock_uom="PKT", asset_category="", expense_account="", supplier="SUP-2", rate=12),
		]

		controlled_procurement._materialize_catalog_request_items(
			SimpleNamespace(items=rows, source="Workbook Import", company="MRG", name="CCR-EXPANDED"),
		)

		new_doc.assert_called_once_with("Item")
		self.assertEqual(add_supplier.call_count, 2)
		self.assertEqual([row.result_item for row in rows], ["CP-PAPER", "CP-PAPER"])

	@patch("construction_management.api.controlled_procurement._add_supplier_and_price", return_value="")
	@patch("construction_management.api.controlled_procurement._existing_catalog_item")
	@patch("construction_management.api.controlled_procurement.frappe.new_doc")
	def test_new_catalog_request_reuses_matching_catalog_item(self, new_doc, existing, add_supplier):
		item = MagicMock(name="CP-PAPER", stock_uom="PKT")
		item.name = "CP-PAPER"
		item.is_new.return_value = False
		existing.return_value = item
		row = SimpleNamespace(action="Create", result_item="", item_code="", item_name="Paper", item_group="Products",
			item_type="Consumable", stock_uom="PKT", asset_category="", expense_account="", supplier="SUP-1", rate=10)

		controlled_procurement._materialize_catalog_request_items(
			SimpleNamespace(items=[row], source="Workbook Import", company="MRG", name="CCR-NEW")
		)

		new_doc.assert_not_called()
		self.assertEqual(row.result_item, "CP-PAPER")
		add_supplier.assert_called_once()

	@patch("construction_management.api.controlled_procurement._add_supplier_and_price", return_value="")
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	def test_catalog_request_updates_supplier_for_explicit_legacy_item(self, get_doc, add_supplier):
		item = MagicMock(name="LEGACY-PAPER", stock_uom="PKT")
		item.name = "LEGACY-PAPER"
		item.is_new.return_value = False
		get_doc.return_value = item
		row = SimpleNamespace(action="Update", result_item="LEGACY-PAPER", item_code="LEGACY-PAPER",
			item_name="Paper", item_group="Products", item_type="Consumable", stock_uom="PKT",
			asset_category="", expense_account="", supplier="SUP-1", rate=10)

		controlled_procurement._materialize_catalog_request_items(
			SimpleNamespace(items=[row], source="Workbook Import", company="MRG", name="CCR-LEGACY")
		)

		get_doc.assert_called_once_with("Item", "LEGACY-PAPER")
		add_supplier.assert_called_once_with(item, "SUP-1", 10)
		self.assertEqual(row.result_item, "LEGACY-PAPER")

	@patch("construction_management.api.controlled_procurement.create_catalog_request")
	@patch("construction_management.api.controlled_procurement.frappe.get_all")
	@patch("construction_management.api.controlled_procurement._selected_catalog_items")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	def test_batch_supplier_link_request_uses_existing_catalog_items(
		self, exists, require, company, selected_items, get_all, create_request
	):
		selected_items.return_value = [
			frappe._dict(name="ITEM-1", item_name="Item One", item_group="Products", stock_uom="Nos",
				controlled_item_type="Stockable", asset_category=""),
			frappe._dict(name="ITEM-2", item_name="Item Two", item_group="Tools", stock_uom="PKT",
				controlled_item_type="Consumable", asset_category=""),
		]
		get_all.return_value = ["ITEM-1"]
		create_request.return_value = {"name": "CCR-NEW", "status": "Pending Accounts"}

		result = controlled_procurement.create_catalog_supplier_link_request(
			{"company": "MRG", "supplier": "SUP-1", "item_codes": ["ITEM-1", "ITEM-2", "ITEM-2"]}
		)

		self.assertEqual(result, {"name": "CCR-NEW", "status": "Pending Accounts", "requested": 1, "already_linked": 1})
		selected_items.assert_called_once_with(["ITEM-1", "ITEM-2"])
		create_request.assert_called_once_with(
			{
				"company": "MRG",
				"source": "Manual",
				"supplier_link_only": 1,
				"items": [
					{
						"item_code": "ITEM-2", "item_name": "Item Two", "item_group": "Tools",
						"item_type": "Consumable", "stock_uom": "PKT", "asset_category": "",
						"supplier": "SUP-1", "rate": 0,
					}
				],
				"request_origin": "Purchase",
			}
		)

	@patch("construction_management.api.controlled_procurement.frappe.get_all")
	@patch("construction_management.api.controlled_procurement._selected_catalog_items")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	def test_batch_supplier_link_request_returns_no_op_when_already_linked(
		self, exists, require, company, selected_items, get_all
	):
		selected_items.return_value = [
			frappe._dict(name="ITEM-1", item_name="Item One", item_group="Products", stock_uom="Nos",
				controlled_item_type="Stockable", asset_category=""),
		]
		get_all.return_value = ["ITEM-1"]

		result = controlled_procurement.create_catalog_supplier_link_request(
			{"company": "MRG", "supplier": "SUP-1", "item_codes": ["ITEM-1"]}
		)

		self.assertEqual(result, {"name": "", "status": "", "requested": 0, "already_linked": 1})

	@patch("construction_management.api.controlled_procurement.create_catalog_request")
	@patch("construction_management.api.controlled_procurement._selected_catalog_items")
	@patch("construction_management.api.controlled_procurement._catalog_leaf_item_group", return_value="PU COATING")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_batch_item_group_change_request_uses_existing_catalog_items(
		self, require, company, target_group, selected_items, create_request
	):
		selected_items.return_value = [
			frappe._dict(name="ITEM-1", item_group="Products"),
			frappe._dict(name="ITEM-2", item_group="PU COATING"),
		]
		create_request.return_value = {"name": "CCR-GROUP", "status": "Pending Accounts"}

		result = controlled_procurement.create_catalog_item_group_change_request({
			"company": "MRG", "item_group": "PU COATING", "item_codes": ["ITEM-1", "ITEM-2", "ITEM-2"],
		})

		self.assertEqual(result, {"name": "CCR-GROUP", "status": "Pending Accounts", "requested": 1, "already_correct": 1})
		selected_items.assert_called_once_with(["ITEM-1", "ITEM-2"])
		create_request.assert_called_once_with({
			"company": "MRG", "source": "Manual", "request_origin": None, "item_group_change_only": 1,
			"items": [{"item_code": "ITEM-1", "item_group": "PU COATING"}],
		})

	@patch("construction_management.api.controlled_procurement._selected_catalog_items")
	@patch("construction_management.api.controlled_procurement._catalog_leaf_item_group", return_value="PU COATING")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_batch_item_group_change_request_is_no_op_when_already_correct(
		self, require, company, target_group, selected_items
	):
		selected_items.return_value = [frappe._dict(name="ITEM-1", item_group="PU COATING")]

		result = controlled_procurement.create_catalog_item_group_change_request({
			"company": "MRG", "item_group": "PU COATING", "item_codes": ["ITEM-1"],
		})

		self.assertEqual(result, {"name": "", "status": "", "requested": 0, "already_correct": 1})

	@patch("construction_management.api.controlled_procurement._apply_catalog_request_now", return_value="Approved")
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	@patch("construction_management.api.controlled_procurement._append_catalog_log")
	@patch("construction_management.api.controlled_procurement._catalog_request_status", return_value="Pending Accounts")
	@patch("construction_management.api.controlled_procurement._catalog_request_row")
	@patch("construction_management.api.controlled_procurement._allowed_companies", return_value=["MRG"])
	@patch("construction_management.api.controlled_procurement._require")
	def test_supplier_link_request_marks_rows_link_only(
		self, require, companies, catalog_row, request_status, append_log, get_doc, apply_now
	):
		catalog_row.return_value = {
			"item_code": "ITEM-1", "item_name": "Item One", "supplier": "SUP-1", "rate": 0,
		}
		doc = MagicMock(name="CCR-LINK", status="Pending Accounts")
		doc.name = "CCR-LINK"
		get_doc.return_value = doc

		controlled_procurement.create_catalog_request({
			"company": "MRG",
			"supplier_link_only": 1,
			"items": [{"item_code": "ITEM-1"}],
		})

		catalog_row.assert_called_once_with(
			{"item_code": "ITEM-1"}, "MRG", supplier_link_only=True, allow_uom_edit=False
		)

	@patch("construction_management.api.controlled_procurement._apply_catalog_request_now", return_value="Approved")
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	@patch("construction_management.api.controlled_procurement._append_catalog_log")
	@patch("construction_management.api.controlled_procurement._catalog_request_status", return_value="Pending Accounts")
	@patch("construction_management.api.controlled_procurement._catalog_group_change_request_row")
	@patch("construction_management.api.controlled_procurement._allowed_companies", return_value=["MRG"])
	@patch("construction_management.api.controlled_procurement._require")
	def test_item_group_change_request_marks_rows_group_only(
		self, require, companies, group_row, request_status, append_log, get_doc, apply_now
	):
		group_row.return_value = {
			"item_code": "ITEM-1", "item_name": "Item One", "item_group": "PU COATING", "rate": 0,
		}
		doc = MagicMock(name="CCR-GROUP", status="Pending Accounts")
		doc.name = "CCR-GROUP"
		get_doc.return_value = doc

		controlled_procurement.create_catalog_request({
			"company": "MRG",
			"item_group_change_only": 1,
			"items": [{"item_code": "ITEM-1", "item_group": "PU COATING"}],
		})

		group_row.assert_called_once_with({"item_code": "ITEM-1", "item_group": "PU COATING"})

	@patch("construction_management.api.controlled_procurement._apply_catalog_supplier_mapping")
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	def test_supplier_link_action_does_not_update_item_master(self, get_doc, apply_mapping):
		item = MagicMock(name="LEGACY-PAPER", stock_uom="PKT")
		get_doc.return_value = item
		row = SimpleNamespace(action="Link Supplier", result_item="LEGACY-PAPER", item_name="Paper",
			supplier="SUP-1", rate=0)

		controlled_procurement._materialize_catalog_request_items(
			SimpleNamespace(items=[row], source="Manual", company="MRG", name="CCR-LINK")
		)

		get_doc.assert_called_once_with("Item", "LEGACY-PAPER")
		apply_mapping.assert_called_once_with(item, "SUP-1", 0, "Paper")
		item.update.assert_not_called()

	@patch("construction_management.api.controlled_procurement._catalog_leaf_item_group", return_value="PU COATING")
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	def test_item_group_change_action_only_updates_item_group(self, get_doc, target_group):
		item = MagicMock(name="NETOPROOF", item_group="Products", disabled=0, is_purchase_item=1,
			controlled_procurement_catalog=1)
		get_doc.return_value = item
		row = SimpleNamespace(action="Change Item Group", result_item="NETOPROOF", item_group="PU COATING")

		controlled_procurement._materialize_catalog_request_items(
			SimpleNamespace(items=[row], source="Manual", company="MRG", name="CCR-GROUP")
		)

		self.assertEqual(item.item_group, "PU COATING")
		item.update.assert_not_called()
		item.save.assert_called_once_with(ignore_permissions=True)

	@patch("construction_management.api.controlled_procurement._add_supplier_and_price", return_value="")
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	@patch("construction_management.api.controlled_procurement.now_datetime")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value", return_value="LEGACY-NETOPROOF")
	@patch("construction_management.api.controlled_procurement._ensure_group")
	def test_legacy_catalog_reuse_applies_source_item_group(self, ensure_group, get_value, now, get_doc, add_supplier):
		item = MagicMock(name="LEGACY-NETOPROOF")
		get_doc.return_value = item

		controlled_procurement._import_catalog_rows(
			[{"row": 1, "item_name": "Netoproof 600 (20LTR)", "item_group": "PU COATING",
				"supplier": "SUP-1", "rate": 450}],
			[], "catalog.json", "Workbook Import", "v1", "checksum",
		)

		self.assertEqual(item.item_group, "PU COATING")
		item.save.assert_called_once()

	@patch("construction_management.api.controlled_procurement._materialize_catalog_request_items")
	@patch("construction_management.api.controlled_procurement.frappe.db.sql")
	@patch("construction_management.api.controlled_procurement._catalog_ceo", return_value=True)
	def test_catalog_materialization_locks_company_before_reuse(self, _ceo, sql, materialize):
		doc = SimpleNamespace(name="CCR-NEW", company="MRG", items=[SimpleNamespace(rate=0)])

		controlled_procurement._materialize_catalog_request(doc)

		sql.assert_called_once_with("select name from `tabCompany` where name = %s for update", "MRG")
		materialize.assert_called_once_with(doc)

	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	def test_adoption_preserves_existing_item_master_fields(self, get_doc):
		item = MagicMock(name="LEGACY-PKT", stock_uom="PKT")
		get_doc.return_value = item
		row = SimpleNamespace(action="Adopt", result_item="LEGACY-PKT", item_name="Binder Clip",
			item_group="Products", item_type="Consumable", stock_uom="PKT")
		doc = SimpleNamespace(source="Workbook Import", name="CCR-EXPANDED")

		controlled_procurement._adopt_catalog_item(doc, row)

		update = item.update.call_args.args[0]
		self.assertEqual(update["controlled_procurement_catalog"], 1)
		self.assertNotIn("stock_uom", update)
		self.assertEqual(update["item_group"], "Products")
		self.assertNotIn("is_stock_item", update)
		item.save.assert_called_once_with(ignore_permissions=True)

	@patch("construction_management.api.controlled_procurement._apply_allocation")
	@patch("construction_management.api.controlled_procurement._catalog_item",
		return_value=SimpleNamespace(name="CP-ROLL", stock_uom="ROLL", controlled_item_type="Stockable"))
	def test_po_line_preserves_catalog_uom(self, _item, _allocation):
		doc = MagicMock(doctype="Purchase Order", company="MRG", set_warehouse="Stores - MRG")
		controlled_procurement._append_item(doc, {"item_code": "CP-ROLL", "qty": 2, "rate": 10}, {}, False)
		line = doc.append.call_args.args[1]
		self.assertEqual((line["uom"], line["stock_uom"], line["conversion_factor"]), ("ROLL", "ROLL", 1))

	@patch("construction_management.api.controlled_procurement.frappe.db.sql", side_effect=[[], [[0]]])
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_consumable_catalog_filter_and_stock_status(self, _require, _company, sql):
		controlled_procurement.get_catalog(item_type="Consumable", stock_status="in_stock")
		self.assertIn("item.controlled_item_type = %(item_type)s", sql.call_args_list[0].args[0])
		self.assertIn("item.controlled_item_type IN ('Stockable', 'Consumable')", sql.call_args_list[0].args[0])
		self.assertEqual(sql.call_args_list[0].args[1]["item_type"], "Consumable")

	@patch("construction_management.api.controlled_procurement.frappe.db.sql", side_effect=[[], [[0]]])
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_catalog_maintain_stock_filter(self, _require, _company, sql):
		controlled_procurement.get_catalog(maintain_stock="no")
		self.assertIn("item.is_stock_item = %(is_stock_item)s", sql.call_args_list[0].args[0])
		self.assertEqual(sql.call_args_list[0].args[1]["is_stock_item"], 0)
		self.assertIn("item.is_stock_item", sql.call_args_list[0].args[0])

	@patch("construction_management.api.controlled_procurement._item_code", return_value="CP-CONSUMABLE")
	@patch("construction_management.api.controlled_procurement.frappe.new_doc")
	def test_approved_consumable_is_created_as_stock_item(self, new_doc, _item_code):
		item = new_doc.return_value
		item.is_new.return_value = True
		item.name = "CP-CONSUMABLE"
		row = SimpleNamespace(result_item="", item_code="", item_name="Consumable", item_group="Products",
			item_type="Consumable", stock_uom="Box", asset_category="", expense_account="", supplier="", rate=0)
		doc = SimpleNamespace(items=[row], source="Manual Request", company="MRG", name="CCR-1")

		controlled_procurement._materialize_catalog_request_items(doc)

		self.assertTrue(any(call.args[0].get("is_stock_item") == 1 for call in item.update.call_args_list))
		self.assertTrue(any(call.args[0].get("stock_uom") == "Box" for call in item.update.call_args_list))
		self.assertEqual(row.result_item, "CP-CONSUMABLE")

	@patch("construction_management.api.controlled_procurement.frappe.get_all", return_value=[])
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._catalog_item",
		return_value=SimpleNamespace(controlled_item_type="Consumable", is_stock_item=1))
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_consumable_transfer_stock_preview(self, _require, _company, _item, _exists, _bins):
		result = controlled_procurement.get_transfer_stock_preview("Stores - MRG", ["CP-CONSUMABLE"])
		self.assertEqual(result["balances"], {"CP-CONSUMABLE": 0.0})

	@patch("construction_management.api.controlled_procurement.frappe.new_doc")
	@patch("construction_management.api.controlled_procurement._validate_company_links")
	@patch("construction_management.api.controlled_procurement._catalog_item",
		return_value=SimpleNamespace(name="CP-CONSUMABLE", controlled_item_type="Consumable", is_stock_item=1))
	@patch("construction_management.api.controlled_procurement._allowed_companies", return_value={"MRG"})
	@patch("construction_management.api.controlled_procurement._require")
	def test_consumable_opening_stock(self, _require, _companies, _item, _links, new_doc):
		new_doc.return_value.doctype = "Stock Reconciliation"
		new_doc.return_value.name = "MAT-RECO-1"
		result = controlled_procurement.record_opening_stock({"company": "MRG", "posting_date": "2026-10-04",
			"items": [{"item_code": "CP-CONSUMABLE", "warehouse": "Stores - MRG", "qty": 5, "valuation_rate": 10}]})
		self.assertEqual(result["name"], "MAT-RECO-1")
		new_doc.return_value.submit.assert_called_once()

	@patch("construction_management.api.mrg_stock_snapshot.run", return_value={"status": "completed"})
	@patch("construction_management.api.controlled_procurement._allowed_companies", return_value={"M R G INSULATION WORKS L.L.C"})
	@patch("construction_management.api.controlled_procurement._require")
	def test_mrg_opening_stock_snapshot_uses_the_guarded_runner(self, require, companies, run):
		result = controlled_procurement.run_mrg_opening_stock_snapshot("M R G INSULATION WORKS L.L.C")

		self.assertEqual(result, {"status": "completed"})
		run.assert_called_once_with()

	@patch("construction_management.api.controlled_procurement.frappe.get_list")
	@patch("construction_management.api.controlled_procurement.frappe.get_all", return_value=["SUP-2", "SUP-1"])
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value", side_effect=[0, 1])
	@patch("construction_management.api.controlled_procurement._catalog_item")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_item_first_supplier_choices_are_permission_filtered(self, require, company, item, get_value, get_all, get_list):
		get_list.return_value = [{"name": "SUP-1", "supplier_name": "Awazel"}]
		result = controlled_procurement.get_catalog_item_suppliers("ITEM-1", "MRG")
		self.assertEqual(result, get_list.return_value)
		self.assertEqual(get_list.call_args.kwargs["filters"], {"name": ["in", ["SUP-1", "SUP-2"]], "disabled": 0})
		company.assert_called_once_with("MRG")

	@patch("construction_management.api.controlled_procurement.frappe.get_list")
	@patch("construction_management.api.controlled_procurement.frappe.get_all", return_value=[])
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value", side_effect=[0, 1])
	@patch("construction_management.api.controlled_procurement._catalog_item")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_item_without_supplier_returns_no_choice(self, require, company, item, get_value, get_all, get_list):
		self.assertEqual(controlled_procurement.get_catalog_item_suppliers("ITEM-1"), [])
		get_list.assert_not_called()

	@patch("construction_management.api.controlled_procurement.frappe.get_list")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_project_choices_search_name_and_number_in_company(self, require, company, get_list):
		get_list.return_value = [{"name": "100", "project_name": "Awazel Works"}]
		result = controlled_procurement.get_procurement_projects(search="Awazel", company="MRG")
		self.assertEqual(result[0]["name"], "100")
		self.assertEqual(result[0]["project_name"], "Awazel Works")
		self.assertEqual(get_list.call_args.kwargs["filters"], {"company": "MRG"})
		self.assertIn(["project_name", "like", "%Awazel%"], get_list.call_args.kwargs["or_filters"])

	@patch("construction_management.api.controlled_procurement.frappe.get_list")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_saved_project_label_loads_exact_project(self, require, company, get_list):
		controlled_procurement.get_procurement_projects(selected="100", company="MRG")
		self.assertEqual(get_list.call_args.kwargs["filters"], {"company": "MRG", "name": "100"})
		self.assertEqual(get_list.call_args.kwargs["limit_page_length"], 1)

	@patch("construction_management.api.controlled_procurement.frappe.db.sql", side_effect=[[], [[0]]])
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._require")
	def test_catalog_supplier_filter_applies_before_pagination(self, require, company, sql):
		result = controlled_procurement.get_catalog(supplier="SUP-1")
		self.assertEqual(result["total_count"], 0)
		for query in sql.call_args_list:
			sql_text = " ".join(query.args[0].split())
			self.assertIn("EXISTS ( SELECT 1 FROM `tabItem Supplier`", sql_text)
			self.assertIn("OR item.controlled_item_type IN ('Consumable', 'Service')", sql_text)
			self.assertEqual(query.args[1]["supplier"], "SUP-1")

	@patch("construction_management.api.controlled_procurement._item_has_supplier", return_value=True)
	def test_new_standard_order_accepts_multiple_supplier_linked_items(self, has_supplier):
		controlled_procurement._validate_order_supplier_items(
			{"lpo_type": "Standard", "supplier": "SUP-1"},
			[{"item_code": "ITEM-1"}, {"item_code": "ITEM-2"}],
		)
		self.assertEqual(has_supplier.call_count, 2)

	@patch("construction_management.api.controlled_procurement._allows_unlinked_supplier", return_value=False)
	@patch("construction_management.api.controlled_procurement._item_has_supplier", return_value=False)
	def test_open_order_rejects_item_from_another_supplier(self, has_supplier, allows_unlinked):
		with self.assertRaisesRegex(frappe.ValidationError, "not linked to supplier"):
			controlled_procurement._validate_order_supplier_items(
				{"lpo_type": "Open", "supplier": "SUP-1"}, [{"item_code": "ITEM-1"}],
			)
		has_supplier.assert_called_once_with("ITEM-1", "SUP-1")

	@patch("construction_management.api.controlled_procurement._allows_unlinked_supplier", return_value=True)
	@patch("construction_management.api.controlled_procurement._item_has_supplier", return_value=False)
	def test_consumable_may_draft_without_supplier_link(self, has_supplier, allows_unlinked):
		controlled_procurement._validate_order_supplier_items(
			{"lpo_type": "Standard", "supplier": "SUP-1"}, [{"item_code": "CONS-1"}],
		)
		has_supplier.assert_called_once_with("CONS-1", "SUP-1")
		allows_unlinked.assert_called_once_with("CONS-1")

	@patch("construction_management.api.controlled_procurement._item_has_supplier", return_value=True)
	def test_supplier_link_allows_standard_order(self, has_supplier):
		controlled_procurement._validate_order_supplier_items(
			{"lpo_type": "Standard", "supplier": "SUP-1"}, [{"item_code": "ITEM-1"}],
		)

	@patch("construction_management.api.controlled_procurement._allows_unlinked_supplier", return_value=False)
	@patch("construction_management.api.controlled_procurement._item_has_supplier", return_value=False)
	def test_existing_unlinked_line_can_be_kept_but_new_line_needs_supplier_link(self, has_supplier, allows_unlinked):
		existing = SimpleNamespace(supplier="SUP-1", items=[SimpleNamespace(item_code="ITEM-1")], get=lambda key: "Standard" if key == "custom_lpo_type" else None)
		controlled_procurement._validate_order_supplier_items(
			{"lpo_type": "Standard", "supplier": "SUP-1"}, [{"item_code": "ITEM-1"}], existing,
		)
		has_supplier.assert_not_called()
		with self.assertRaisesRegex(frappe.ValidationError, "not linked to supplier"):
			controlled_procurement._validate_order_supplier_items(
				{"lpo_type": "Standard", "supplier": "SUP-1"},
				[{"item_code": "ITEM-1"}, {"item_code": "ITEM-2"}], existing,
			)
		has_supplier.assert_called_once_with("ITEM-2", "SUP-1")

	def test_split_receipt_quantity_is_checked_across_rows(self):
		po = SimpleNamespace(items=[SimpleNamespace(name="PO-ROW", item_code="ITEM-1", item_name="Item 1",
			qty=10, received_qty=4, uom="Nos", get=lambda field: 0)])
		lines = [{"purchase_order_item": "PO-ROW", "item_code": "ITEM-1", "qty": 4},
			{"purchase_order_item": "PO-ROW", "item_code": "ITEM-1", "qty": 3}]
		with self.assertRaisesRegex(frappe.ValidationError, "across all rows"):
			controlled_procurement._receipt_items_by_po_line(po, lines, False)
		self.assertEqual(len(controlled_procurement._receipt_items_by_po_line(po, lines, True)["PO-ROW"]), 2)
		lines[1]["qty"] = 2
		self.assertEqual(len(controlled_procurement._receipt_items_by_po_line(po, lines, False)["PO-ROW"]), 2)

	def test_split_receipt_rejects_unrelated_po_line(self):
		po = SimpleNamespace(items=[SimpleNamespace(name="PO-ROW", item_code="ITEM-1", item_name="Item 1",
			qty=10, received_qty=0, uom="Nos", get=lambda field: 0)])
		with self.assertRaisesRegex(frappe.ValidationError, "selected Purchase Order"):
			controlled_procurement._receipt_items_by_po_line(po,
				[{"purchase_order_item": "OTHER", "item_code": "ITEM-1", "qty": 1}], False)

	@patch("construction_management.api.controlled_procurement._allows_unlinked_supplier", return_value=False)
	@patch("construction_management.api.controlled_procurement._item_has_supplier", return_value=False)
	def test_changing_existing_order_supplier_requires_link(self, has_supplier, allows_unlinked):
		existing = SimpleNamespace(supplier="SUP-1", items=[SimpleNamespace(item_code="ITEM-1")], get=lambda key: "Open" if key == "custom_lpo_type" else None)
		with self.assertRaisesRegex(frappe.ValidationError, "not linked to supplier"):
			controlled_procurement._validate_order_supplier_items(
				{"lpo_type": "Open", "supplier": "SUP-2"}, [{"item_code": "ITEM-1"}], existing,
			)

	@patch("construction_management.api.controlled_procurement._allows_unlinked_supplier", return_value=True)
	@patch("construction_management.api.controlled_procurement._item_has_supplier", return_value=False)
	def test_consumable_service_order_accepts_any_supplier(self, has_supplier, allows_unlinked):
		controlled_procurement._validate_order_supplier_items(
			{"lpo_type": "Standard", "supplier": "SUP-2"}, [{"item_code": "CONS-1"}],
		)

	@patch("construction_management.api.controlled_procurement.frappe.db.get_value", return_value=frappe._dict(controlled_asset_category=None, controlled_service_expense_account=None))
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	def test_catalog_request_requires_supplier(self, exists, get_value):
		with self.assertRaisesRegex(frappe.ValidationError, "Supplier is required"):
			controlled_procurement._catalog_request_row(
				{"item_name": "Test", "item_group": "Products", "item_type": "Stockable", "supplier": "  "}, "MRG",
			)

	@patch(
		"redtra_customisation.redtra_customisation.service_item_validator.ServiceItemValidator.validate_expense_account"
	)
	@patch("construction_management.api.controlled_procurement._catalog_uom", side_effect=lambda value: value or "Nos")
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	def test_catalog_request_coerces_uom_for_controlled_item(self, get_value, exists, catalog_uom, validate_expense):
		def _get_value(doctype, name, field=None, as_dict=False, **kwargs):
			if doctype == "Company":
				return frappe._dict(controlled_asset_category=None, controlled_service_expense_account=None)
			if doctype == "Item" and field == "name":
				return "GRP-LADDER"
			if doctype == "Item" and field == "disabled":
				return 0
			if doctype == "Item" and (isinstance(field, (list, tuple)) or as_dict):
				return frappe._dict(stock_uom="Nos", controlled_procurement_catalog=1)
			return None

		get_value.side_effect = _get_value
		row = controlled_procurement._catalog_request_row(
			{
				"item_name": "supply and installation of grp ladder for underground water tank",
				"item_group": "SUBCONTRACTOR SERVICES",
				"item_type": "Service",
				"stock_uom": "Hour",
				"supplier": "SUP-1",
				"expense_account": "Expenses - MRG",
			},
			"MRG",
		)
		self.assertEqual(row["stock_uom"], "Nos")
		self.assertEqual(row["action"], "Update")
		self.assertEqual(row["result_item"], "GRP-LADDER")

	@patch("construction_management.api.controlled_procurement._catalog_uom", side_effect=lambda value: value or "Nos")
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	def test_catalog_request_throws_for_legacy_uom_mismatch(self, get_value, exists, catalog_uom):
		def _get_value(doctype, name, field=None, as_dict=False, **kwargs):
			if doctype == "Company":
				return frappe._dict(controlled_asset_category=None, controlled_service_expense_account=None)
			if doctype == "Item" and field == "name":
				return "LEGACY-ITEM"
			if doctype == "Item" and field == "disabled":
				return 0
			if doctype == "Item" and (isinstance(field, (list, tuple)) or as_dict):
				return frappe._dict(stock_uom="Nos", controlled_procurement_catalog=0)
			return None

		get_value.side_effect = _get_value
		with self.assertRaisesRegex(frappe.ValidationError, r"stock UOM Nos; requested Hour"):
			controlled_procurement._catalog_request_row(
				{
					"item_name": "Legacy Binder",
					"item_group": "Products",
					"item_type": "Consumable",
					"stock_uom": "Hour",
					"supplier": "SUP-1",
				},
				"MRG",
			)

	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	def test_get_catalog_item_by_name_returns_match(self, get_value, require):
		get_value.return_value = frappe._dict(
			name="GRP-LADDER",
			item_name="supply and installation of grp ladder for underground water tank",
			item_group="SUBCONTRACTOR SERVICES",
			stock_uom="Nos",
			controlled_item_type="Service",
		)
		result = controlled_procurement.get_catalog_item_by_name(
			"supply and installation of grp ladder for underground water tank"
		)
		self.assertTrue(result["matched"])
		self.assertEqual(result["stock_uom"], "Nos")
		self.assertEqual(result["item_code"], "GRP-LADDER")

	def _item_doc(self, *, is_new=False, controlled=1, changed=(), api=False, before_controlled=None):
		changed = set(changed)
		fields = set(controlled_procurement.CATALOG_ITEM_MASTER_FIELDS) | set(
			controlled_procurement.CATALOG_ITEM_MASTER_TABLES
		) | {"valuation_rate", "last_purchase_rate"}
		meta = SimpleNamespace(has_field=lambda field: field in fields)
		before = None
		if before_controlled is not None:
			before = SimpleNamespace(controlled_procurement_catalog=before_controlled)
		doc = SimpleNamespace(
			controlled_procurement_catalog=controlled,
			stock_uom="Nos",
			meta=meta,
			flags=SimpleNamespace(controlled_procurement_api=api),
			is_new=lambda: is_new,
			has_value_changed=lambda field: field in changed,
			get_doc_before_save=lambda: before,
			get=lambda key, default=None: getattr(doc, key, default),
		)
		return doc

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._roles", return_value={"Purchase User"})
	def test_validate_item_allows_operational_save(self, roles, exists):
		controlled_procurement.validate_item(self._item_doc(changed=("valuation_rate",)))

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._roles", return_value={"Purchase User"})
	def test_validate_item_blocks_master_field_change(self, roles, exists):
		with self.assertRaisesRegex(frappe.PermissionError, "catalog request"):
			controlled_procurement.validate_item(self._item_doc(changed=("item_name",)))

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._roles", return_value={"Purchase User"})
	def test_validate_item_blocks_new_item_for_purchase_user(self, roles, exists):
		with self.assertRaisesRegex(frappe.PermissionError, "Only CEO and System Manager"):
			controlled_procurement.validate_item(self._item_doc(is_new=True))

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._roles", return_value={"System Manager"})
	def test_validate_item_allows_master_change_for_system_manager(self, roles, exists):
		controlled_procurement.validate_item(self._item_doc(changed=("item_name",)))

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._roles", return_value={"CEO"})
	def test_validate_item_allows_master_change_for_ceo(self, roles, exists):
		controlled_procurement.validate_item(self._item_doc(changed=("stock_uom",)))

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._roles", return_value={"Purchase User"})
	def test_validate_item_allows_master_change_with_api_flag(self, roles, exists):
		controlled_procurement.validate_item(self._item_doc(changed=("stock_uom",), api=True))

	def test_search_user_emails_requires_query(self):
		with patch("construction_management.api.controlled_procurement.frappe.session", frappe._dict(user="buyer@example.com")):
			self.assertEqual(controlled_procurement.search_user_emails(""), [])
			self.assertEqual(controlled_procurement.search_user_emails("  "), [])

	@patch("construction_management.api.controlled_procurement.frappe.db.sql")
	def test_search_user_emails_returns_matches(self, sql):
		sql.return_value = [
			frappe._dict(name="salman@mrggroup.ae", full_name="Salman", email="salman@mrggroup.ae"),
			frappe._dict(name="sal.other@mrggroup.ae", full_name="Sally Other", email="sal.other@mrggroup.ae"),
		]
		with patch("construction_management.api.controlled_procurement.frappe.session", frappe._dict(user="buyer@example.com")):
			result = controlled_procurement.search_user_emails("sal")
		self.assertEqual(len(result), 2)
		self.assertEqual(result[0]["email"], "salman@mrggroup.ae")
		self.assertEqual(result[0]["full_name"], "Salman")
		sql.assert_called_once()
		self.assertIn("%sal%", sql.call_args.args[1]["like"])

	@patch("construction_management.api.controlled_procurement.create_catalog_request", return_value={"name": "CCR-1"})
	@patch("construction_management.api.controlled_procurement._catalog_buying_rate", return_value=1.91)
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=False)
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	@patch("construction_management.api.controlled_procurement._catalog_item")
	@patch("construction_management.api.controlled_procurement._require")
	def test_item_edit_request_ignores_client_rate(self, require, catalog_item, get_value, exists, buying_rate, create_request):
		catalog_item.return_value = frappe._dict(name="PACKERS")
		get_value.side_effect = [
			0,  # disabled
			frappe._dict(
				item_name="INJECTION PACKERS ALLUMINIUM",
				item_group="INJECTION ITEMS",
				stock_uom="Nos",
				controlled_item_type="Stockable",
				asset_category="",
			),
			"",  # expense account via _item_expense_account path — overridden below
		]

		with patch(
			"construction_management.api.controlled_procurement._item_expense_account", return_value=""
		):
			controlled_procurement.create_catalog_item_edit_request({
				"item_code": "PACKERS",
				"item_name": "INJECTION PACKERS ALLUMINIUM",
				"item_group": "INJECTION ITEMS",
				"item_type": "Stockable",
				"stock_uom": "Nos",
				"supplier": "SUP-1",
				"rate": 999.0,
				"company": "MRG",
			})

		row = create_request.call_args.args[0]["items"][0]
		self.assertEqual(row["rate"], 1.91)
		buying_rate.assert_called_once_with("PACKERS", "SUP-1")

	@patch("construction_management.api.controlled_procurement.frappe.get_all", return_value=["CAT-1"])
	def test_filter_stock_reco_rows_to_catalog(self, get_all):
		rows = [
			{"item_code": "CAT-1", "qty": 2},
			{"item_code": "LEGACY-1", "qty": 5},
		]
		filtered = controlled_procurement._filter_stock_reco_rows_to_catalog(rows)
		self.assertEqual(filtered, [{"item_code": "CAT-1", "qty": 2}])
		get_all.assert_called_once()

	@patch("construction_management.api.controlled_procurement._allowed_companies", return_value=["MRG"])
	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	def test_catalog_stock_reco_rejects_non_catalog_item(self, get_value, require, companies):
		get_value.return_value = frappe._dict(
			controlled_procurement_catalog=0, is_stock_item=1, disabled=0,
		)
		with self.assertRaisesRegex(frappe.ValidationError, "controlled catalogue stock item"):
			controlled_procurement.get_controlled_catalog_stock_reconciliation_items(
				"Stores - MRG", "2026-10-16", "12:00:00", "MRG", item_code="LEGACY-1",
			)

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._active_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement._workbook_rows")
	@patch("construction_management.api.controlled_procurement._uploaded_file_path", return_value=Path("catalog.xlsx"))
	@patch("construction_management.api.controlled_procurement._require")
	def test_workbook_preview_reports_missing_supplier(self, require, path, workbook_rows, company, exists):
		workbook_rows.return_value = ([{"row": 2, "item_name": "Test", "item_group": "Products", "item_type": "Stockable", "supplier": ""}], [])
		preview = controlled_procurement.preview_catalog_workbook("/private/files/catalog.xlsx")
		self.assertEqual(preview["valid_rows"], 0)
		self.assertIn("Supplier is required", preview["errors"][0]["reason"])

	@patch("construction_management.api.controlled_procurement._catalog_request_row")
	@patch("construction_management.api.controlled_procurement._allowed_companies", return_value=["MRG"])
	@patch("construction_management.api.controlled_procurement._roles", return_value={"Purchase User"})
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	@patch("construction_management.api.controlled_procurement._require")
	def test_resubmit_revalidates_existing_catalog_rows(self, require, get_doc, roles, companies, validate_row):
		row = MagicMock()
		row.as_dict.return_value = {"item_name": "Test", "supplier": ""}
		get_doc.return_value = SimpleNamespace(status="Needs Correction", requested_by="buyer@example.com", company="MRG", items=[row])
		validate_row.side_effect = frappe.ValidationError("Supplier is required")
		with patch("construction_management.api.controlled_procurement.frappe.session", frappe._dict(user="buyer@example.com")):
			with self.assertRaisesRegex(frappe.ValidationError, "Supplier is required"):
				controlled_procurement.resubmit_catalog_request("REQUEST-1")
		validate_row.assert_called_once()

	@patch("construction_management.api.controlled_procurement.frappe.get_all", return_value=["M R G INSULATION WORKS L.L.C"])
	def test_allowed_companies_prefers_company_user_permissions(self, get_all):
		self.assertEqual(controlled_procurement._allowed_companies(), ["M R G INSULATION WORKS L.L.C"])

	@patch("construction_management.api.controlled_procurement._allowed_companies", return_value=["M R G INSULATION WORKS L.L.C"])
	@patch("construction_management.api.controlled_procurement.frappe.defaults.get_user_default", return_value="SKADA CONSTRUCTION L.L.C")
	def test_active_company_uses_only_permitted_mrg_company(self, get_default, allowed_companies):
		self.assertEqual(controlled_procurement._active_company(), "M R G INSULATION WORKS L.L.C")

	def test_mrg_requires_project(self):
		with patch("construction_management.api.controlled_procurement.frappe.db.get_value", return_value="MRG"):
			with self.assertRaisesRegex(frappe.ValidationError, "Project is required"):
				controlled_procurement._validate_allocation({"project": "", "bill_no": "", "boq_item": ""}, "MRG")

	def test_blank_browser_allocation_values_are_normalized(self):
		self.assertEqual(
			controlled_procurement._normalized_allocation({"project": " null ", "bill_no": "undefined", "boq_item": None}),
			{"project": "", "bill_no": "", "boq_item": ""},
		)

	@patch("construction_management.api.controlled_procurement.frappe.has_permission", return_value=True)
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	def test_mrg_allows_project_without_bill_and_boq_item(self, get_doc, has_permission):
		get_doc.return_value = frappe._dict(name="PROJECT-1")
		with patch("construction_management.api.controlled_procurement.frappe.db.get_value", return_value="MRG"):
			controlled_procurement._validate_allocation({"project": "PROJECT-1", "bill_no": "", "boq_item": ""}, "MRG")

	def test_mrg_rejects_boq_item_without_bill(self):
		with patch("construction_management.api.controlled_procurement.frappe.db.get_value", return_value="MRG"):
			with self.assertRaisesRegex(frappe.ValidationError, "Select the Bill No"):
				controlled_procurement._validate_allocation({"project": "PROJECT-1", "bill_no": "", "boq_item": "BOQ-1"}, "MRG")

	def test_skada_requires_bill_and_boq_item_with_project(self):
		with patch("construction_management.api.controlled_procurement.frappe.db.get_value", return_value="SC"):
			with self.assertRaisesRegex(frappe.ValidationError, "Project, Bill No, and BOQ Item are required"):
				controlled_procurement._validate_allocation({"project": "PROJECT-1", "bill_no": "", "boq_item": ""}, "SKADA CONSTRUCTION L.L.C")

	@patch("construction_management.api.controlled_procurement._allowed_companies", return_value=["M R G INSULATION WORKS L.L.C"])
	@patch("construction_management.api.controlled_procurement._active_company", return_value="M R G INSULATION WORKS L.L.C")
	def test_document_company_uses_active_workspace_company_when_request_omits_it(self, active_company, allowed_companies):
		self.assertEqual(controlled_procurement._document_company(""), "M R G INSULATION WORKS L.L.C")

	def test_skada_requires_complete_allocation(self):
		with self.assertRaises(frappe.ValidationError):
			controlled_procurement._validate_allocation({"project": "", "bill_no": "", "boq_item": ""}, "SKADA")

	def test_allocation_requires_project_bill_and_boq_item(self):
		with self.assertRaises(frappe.ValidationError):
			controlled_procurement._validate_allocation({"project": "PROJECT-1", "bill_no": "", "boq_item": "BOQ-1"})

	@patch("construction_management.api.controlled_procurement.frappe.has_permission", return_value=True)
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	def test_allocation_rejects_item_from_another_bill(self, get_value, get_doc, has_permission):
		get_doc.return_value = frappe._dict(name="PROJECT-1")
		get_value.side_effect = [frappe._dict(project="PROJECT-1"), frappe._dict(project="PROJECT-1", parent_bill="BILL-2")]
		with self.assertRaises(frappe.ValidationError):
			controlled_procurement._validate_allocation({"project": "PROJECT-1", "bill_no": "BILL-1", "boq_item": "BOQ-1"})

	@patch("construction_management.api.controlled_procurement.frappe.has_permission", return_value=True)
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value")
	def test_allocation_accepts_matching_project_bill_and_boq_item(self, get_value, get_doc, has_permission):
		get_doc.return_value = frappe._dict(name="PROJECT-1")
		get_value.side_effect = [frappe._dict(project="PROJECT-1"), frappe._dict(project="PROJECT-1", parent_bill="BILL-1")]
		controlled_procurement._validate_allocation({"project": "PROJECT-1", "bill_no": "BILL-1", "boq_item": "BOQ-1"})

	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement._upsert_supplier_address")
	@patch("construction_management.api.controlled_procurement._upsert_supplier_contact")
	@patch("construction_management.api.controlled_procurement._set_supplier_naming_series")
	@patch("construction_management.api.controlled_procurement.frappe.new_doc")
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", side_effect=[False, True])
	def test_create_supplier_uses_workspace_fields(self, exists, new_doc, set_series, upsert_contact, upsert_address, require):
		supplier = new_doc.return_value
		supplier.name = "SUP-0001"
		supplier.supplier_name = "Acme Trading"

		data = {
			"supplier_name": "Acme Trading",
			"supplier_group": "Local Suppliers",
			"supplier_type": "Company",
			"tax_id": "TRN-123",
			"trade_licence_no": "LIC-456",
			"po_box_no": "PO 789",
			"contact_first_name": "Jane",
			"address_line1": "123 Main Street",
		}
		result = controlled_procurement.create_supplier(data)

		supplier.update.assert_called_once_with({
			"supplier_name": "Acme Trading",
			"supplier_group": "Local Suppliers",
			"supplier_type": "Company",
			"tax_id": "TRN-123",
			"custom_trade_licence_no": "LIC-456",
			"custom_po_box_no": "PO 789",
			"payment_terms": None,
		})
		supplier.insert.assert_called_once_with(ignore_permissions=True)
		upsert_contact.assert_called_once_with("SUP-0001", data)
		upsert_address.assert_called_once_with("SUP-0001", data)
		self.assertEqual(result, {"name": "SUP-0001", "supplier_name": "Acme Trading", "payment_terms": supplier.payment_terms or ""})

	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement.frappe.has_permission", return_value=True)
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	def test_supplier_profile_returns_contact_and_address_fields(self, get_doc, has_permission, require):
		supplier = MagicMock(supplier_name="Acme Trading", supplier_group="Local Suppliers",
			supplier_type="Company", tax_id="TRN-123", payment_terms="Net 30",
			supplier_primary_contact="CONTACT-1", supplier_primary_address="ADDRESS-1")
		supplier.get.side_effect = {"custom_trade_licence_no": "LIC-456", "custom_po_box_no": "PO 789"}.get
		contact = MagicMock(first_name="Jane", last_name="Doe", email_id="jane@example.com", mobile_no="0501234567")
		address = MagicMock(address_line1="123 Main Street", address_line2="Office 2", city="Dubai",
			state="Dubai", pincode="12345", country="United Arab Emirates")
		get_doc.side_effect = [supplier, contact, address]

		profile = controlled_procurement.get_supplier_profile("SUP-0001")

		self.assertEqual(profile["trade_licence_no"], "LIC-456")
		self.assertEqual(profile["po_box_no"], "PO 789")
		self.assertEqual(profile["contact_last_name"], "Doe")
		self.assertEqual(profile["address_line2"], "Office 2")
		self.assertEqual(profile["state"], "Dubai")
		self.assertEqual(profile["pincode"], "12345")

	@patch("construction_management.api.controlled_procurement.frappe.new_doc")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value", return_value=None)
	@patch("construction_management.api.controlled_procurement.frappe.db.set_value")
	def test_supplier_contact_creates_primary_contact(self, set_value, get_value, new_doc):
		contact = new_doc.return_value
		contact.name = "CONTACT-1"
		contact.links = []
		contact.is_new.return_value = True
		contact.get.return_value = []

		controlled_procurement._upsert_supplier_contact("SUP-0001", {
			"contact_first_name": "Jane", "contact_last_name": "Doe",
			"contact_email": "jane@example.com", "contact_mobile": "0501234567",
		})

		self.assertEqual((contact.first_name, contact.last_name), ("Jane", "Doe"))
		self.assertEqual(contact.is_primary_contact, 1)
		contact.append.assert_any_call("email_ids", {"email_id": "jane@example.com", "is_primary": 1})
		contact.append.assert_any_call("phone_nos", {"phone": "0501234567", "is_primary_mobile_no": 1})
		contact.insert.assert_called_once_with(ignore_permissions=True)
		set_value.assert_called_once_with("Supplier", "SUP-0001", "supplier_primary_contact", "CONTACT-1")

	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	@patch("construction_management.api.controlled_procurement.frappe.db.get_value", side_effect=["ADDRESS-1", "Acme Trading"])
	@patch("construction_management.api.controlled_procurement.frappe.db.set_value")
	def test_supplier_address_saves_secondary_fields(self, set_value, get_value, get_doc):
		address = get_doc.return_value
		address.links = []
		address.is_new.return_value = False

		controlled_procurement._upsert_supplier_address("SUP-0001", {
			"address_line1": "123 Main Street", "address_line2": "Office 2", "city": "Dubai",
			"state": "Dubai", "pincode": "12345", "country": "United Arab Emirates",
		})

		self.assertEqual(address.update.call_args.args[0]["address_line2"], "Office 2")
		self.assertEqual(address.update.call_args.args[0]["state"], "Dubai")
		self.assertEqual(address.update.call_args.args[0]["pincode"], "12345")
		address.save.assert_called_once_with(ignore_permissions=True)
		set_value.assert_called_once_with("Supplier", "SUP-0001", "supplier_primary_address", address.name)

	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement._upsert_supplier_address")
	@patch("construction_management.api.controlled_procurement._upsert_supplier_contact")
	@patch("construction_management.api.controlled_procurement.frappe.get_doc")
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	def test_update_supplier_profile_saves_new_fields(self, exists, get_doc, upsert_contact, upsert_address, require):
		supplier = get_doc.return_value
		supplier.name = "SUP-0001"
		supplier.supplier_group = "Local Suppliers"
		supplier.supplier_type = "Company"
		supplier.supplier_name = "Acme Trading"
		data = {"supplier_name": "Acme Trading", "trade_licence_no": "LIC-456", "po_box_no": "PO 789",
			"contact_last_name": "Doe", "address_line2": "Office 2", "state": "Dubai", "pincode": "12345"}

		controlled_procurement.update_supplier_profile("SUP-0001", data)

		self.assertEqual(supplier.update.call_args.args[0]["custom_trade_licence_no"], "LIC-456")
		self.assertEqual(supplier.update.call_args.args[0]["custom_po_box_no"], "PO 789")
		upsert_contact.assert_called_once_with("SUP-0001", data)
		upsert_address.assert_called_once_with("SUP-0001", data)

	def _insert_item_price_calls(self, price_list_buying, item_controlled):
		import construction_management as app

		def get_value(doctype, name, field, cache=False):
			return price_list_buying if doctype == "Price List" else item_controlled

		ctx = frappe._dict(item_code="CP-ITEM", price_list="Standard Buying", rate=10)
		with patch.object(app, "_original_insert_item_price") as original, patch.object(app.frappe.db, "get_value", side_effect=get_value):
			app._patched_insert_item_price(ctx)
		return original.call_count

	def test_insert_item_price_skips_controlled_buying_price(self):
		self.assertEqual(self._insert_item_price_calls(price_list_buying=1, item_controlled=1), 0)

	def test_insert_item_price_keeps_erpnext_behavior_elsewhere(self):
		self.assertEqual(self._insert_item_price_calls(price_list_buying=1, item_controlled=0), 1)
		self.assertEqual(self._insert_item_price_calls(price_list_buying=0, item_controlled=1), 1)

	@patch("construction_management.api.controlled_procurement._validate_allocation")
	def test_line_allocation_inherits_order_or_keeps_its_own_set(self, _validate):
		order = {"project": "P-ORDER", "bill_no": "BILL-ORDER", "boq_item": "BOQ-ORDER"}
		cases = [
			({"project": "", "bill_no": "", "boq_item": ""}, order),
			({"project": "P-LINE", "bill_no": "", "boq_item": ""}, {"project": "P-LINE", "bill_no": "", "boq_item": ""}),
			({"project": "P-LINE", "bill_no": "BILL-LINE", "boq_item": "BOQ-LINE"}, {"project": "P-LINE", "bill_no": "BILL-LINE", "boq_item": "BOQ-LINE"}),
		]
		for line, expected in cases:
			row = SimpleNamespace()
			controlled_procurement._apply_allocation(row, line, order, "MRG")
			self.assertEqual({field: getattr(row, field) for field in order}, expected)

	def _catalog_price(self, as_of_rows, first_rows):
		module = "construction_management.api.controlled_procurement"
		lookup = MagicMock(side_effect=lambda params, as_of_order_date: as_of_rows if as_of_order_date else first_rows)
		with patch(f"{module}._require"), patch(f"{module}._document_company", return_value="MRG"), \
			patch(f"{module}._catalog_item"), \
			patch(f"{module}.frappe.db.get_value", side_effect=lambda doctype, name, field: 0 if field == "disabled" else 1), \
			patch(f"{module}.frappe.db.exists", return_value=True), patch(f"{module}.frappe.has_permission"), \
			patch(f"{module}.frappe.get_cached_value", return_value="AED"), \
			patch(f"{module}._catalog_buying_price_rows", lookup):
			result = controlled_procurement.get_catalog_buying_price("ITEM", "SUP", "MRG", "2026-01-20")
		return result, [call.kwargs["as_of_order_date"] for call in lookup.call_args_list]

	def test_backdated_order_uses_new_items_first_price(self):
		first = frappe._dict(name="IP-NEW", price_list_rate=0.2, price_list="Standard Buying", supplier="SUP")
		result, lookups = self._catalog_price([], [first])
		self.assertEqual((result["rate"], result["item_price"]), (0.2, "IP-NEW"))
		self.assertEqual(lookups, [True, False])

	def test_price_valid_on_order_date_wins_over_first_price(self):
		old = frappe._dict(name="IP-OLD", price_list_rate=10, price_list="Standard Buying", supplier="SUP")
		first = frappe._dict(name="IP-FIRST", price_list_rate=5, price_list="Standard Buying", supplier="SUP")
		result, lookups = self._catalog_price([old], [first])
		self.assertEqual((result["rate"], result["item_price"]), (10, "IP-OLD"))
		self.assertEqual(lookups, [True])

	def test_item_without_any_price_has_no_rate(self):
		result, _ = self._catalog_price([], [])
		self.assertIsNone(result["rate"])

	def test_first_price_lookup_drops_only_the_valid_from_filter(self):
		with patch("construction_management.api.controlled_procurement.frappe.db.sql", return_value=[]) as sql:
			controlled_procurement._catalog_buying_price_rows({}, as_of_order_date=True)
			controlled_procurement._catalog_buying_price_rows({}, as_of_order_date=False)
		as_of_query, first_query = (call.args[0] for call in sql.call_args_list)
		self.assertIn("ip.valid_from <= %(order_date)s", as_of_query)
		self.assertNotIn("ip.valid_from <= %(order_date)s", first_query)
		self.assertIn("ip.valid_upto >= %(order_date)s", first_query)
		self.assertIn("ip.valid_from asc", first_query)

	def test_update_purchase_order_replaces_row_whose_item_changed(self):
		doc = MagicMock(doctype="Purchase Order", docstatus=0, controlled_procurement=1, company="MRG",
			transaction_date="2026-10-27", payment_terms_template=None)
		doc.name = "PO-1"
		doc.get.return_value = None
		doc.items = [SimpleNamespace(name="ROW-A", item_code="ITEM-A"), SimpleNamespace(name="ROW-C", item_code="ITEM-C")]
		doc.set.side_effect = lambda field, value: setattr(doc, field, value)
		append = lambda target, row, defaults: target.items.append(SimpleNamespace(name=None, item_code=row["item_code"]))
		items = [{"docname": "ROW-A", "item_code": "ITEM-B", "qty": 1}, {"docname": "ROW-C", "item_code": "ITEM-C", "qty": 2}]
		module = "construction_management.api.controlled_procurement"
		with patch(f"{module}._controlled_doc", return_value=doc), \
			patch(f"{module}._order_discount", return_value={}), \
			patch(f"{module}._normalized_allocation", return_value={}), \
			patch(f"{module}._validate_line_data"), \
			patch(f"{module}._validate_order_supplier_items") as validate_suppliers, \
			patch(f"{module}._allocation_defaults", return_value={"project": None, "bill_no": None, "boq_item": None}), \
			patch(f"{module}._validate_company_links"), \
			patch(f"{module}._append_item", side_effect=append), \
			patch(f"{module}._apply_taxes"), \
			patch(f"{module}._payment_terms_template", return_value=None), \
			patch(f"{module}.frappe.db.get_value", return_value=None), \
			patch("construction_management.api.po_price_approvals.prepare_rates", return_value=[]) as prepare_rates, \
			patch("construction_management.api.po_price_approvals.stage"), \
			patch("construction_management.api.po_price_approvals.apply_catalog_decreases_from_rows") as apply_decreases:
			controlled_procurement.update_purchase_order("PO-1", {"supplier": "SUP", "lpo_type": "Open", "items": items})

		self.assertEqual([row["docname"] for row in validate_suppliers.call_args.args[1]], [None, "ROW-C"])
		self.assertEqual([row["docname"] for row in prepare_rates.call_args.args[3]], [None, "ROW-C"])
		self.assertEqual([(row.name, row.item_code) for row in doc.items], [(None, "ITEM-B"), ("ROW-C", "ITEM-C")])
		doc.save.assert_called_once()
		self.assertEqual(apply_decreases.call_args.kwargs["lpo_type"], "Open")
		self.assertTrue(apply_decreases.call_args.kwargs["defer_po_only"])
		self.assertNotIn("previous", apply_decreases.call_args.kwargs)

	def test_update_purchase_receipt_resets_received_qty_to_edited_qty(self):
		original = MagicMock(purchase_order="PO-1", purchase_order_item="POI-1", received_qty=4, rejected_qty=0)
		original.name = "PRI-1"
		original.as_dict.return_value = {"name": "PRI-1", "qty": 4, "received_qty": 4, "rejected_qty": 0}
		doc = MagicMock(docstatus=0, controlled_procurement=1, company="MRG", items=[original])
		doc.set.side_effect = lambda field, value: setattr(doc, field, value)
		doc.append.side_effect = lambda field, row: doc.items.append(SimpleNamespace(**row)) or doc.items[-1]
		po_row = SimpleNamespace(name="POI-1", item_code="CP-EXTRA_CHARGES___PRINTER", uom="Nos", stock_uom="Nos", conversion_factor=1, rate=10)
		po = MagicMock(company="MRG", items=[po_row])
		po.name = "PO-1"
		po.get.return_value = None
		module = "construction_management.api.controlled_procurement"
		with patch(f"{module}._controlled_doc", side_effect=lambda doctype, *_: doc if doctype == "Purchase Receipt" else po), \
			patch(f"{module}._is_open_lpo", return_value=True), \
			patch(f"{module}._validate_receivable_po"), \
			patch(f"{module}._receipt_items_by_po_line"), \
			patch(f"{module}._validate_allocation"), \
			patch(f"{module}._validate_company_links"), \
			patch(f"{module}.get_warehouse_project", return_value="PROJ-1"), \
			patch(f"{module}._apply_allocation"), \
			patch(f"{module}._catalog_item"), \
			patch(f"{module}._set_row_type"), \
			patch(f"{module}._apply_taxes"):
			controlled_procurement.update_purchase_receipt("PR-1", {"purchase_order": "PO-1", "warehouse": "Stores - MRG",
				"items": [{"name": "PRI-1", "purchase_order_item": "POI-1", "qty": 2}]})

		self.assertEqual([(row.qty, row.received_qty, row.rejected_qty) for row in doc.items], [(2, 2, 0)])
		doc.save.assert_called_once()

	def test_preview_totals_applies_order_discount(self):
		doc = SimpleNamespace(items=[], taxes=[])
		doc.append = lambda field, row: getattr(doc, field).append(SimpleNamespace(**row))
		doc.update = lambda values: doc.__dict__.update(values)
		doc.get = lambda field: getattr(doc, field, None)

		def calculate(target):
			target.total = sum(row.qty * row.rate for row in target.items)
			target.net_total = target.total - target.discount_amount
			target.total_taxes_and_charges = target.net_total * 0.05
			target.grand_total = target.net_total + target.total_taxes_and_charges

		module = "construction_management.api.controlled_procurement"
		with patch(f"{module}._require"), \
			patch(f"{module}.frappe.new_doc", return_value=doc), \
			patch(f"{module}.frappe.get_cached_value", return_value="AED"), \
			patch(f"{module}._apply_taxes"), \
			patch("erpnext.controllers.taxes_and_totals.calculate_taxes_and_totals", side_effect=calculate):
			totals = controlled_procurement.preview_totals("Purchase Order", {
				"company": "MRG", "items": [{"item_code": "ITEM-A", "qty": 1, "rate": 650, "uom": "Nos"}],
				"apply_discount_on": "Net Total", "discount_amount": 170,
			})

		self.assertEqual(doc.apply_discount_on, "Net Total")
		self.assertEqual((totals["total"], totals["discount_amount"], totals["net_total"], totals["grand_total"]), (650, 170, 480, 504))

	def test_preview_totals_rejects_percentage_and_amount_together(self):
		module = "construction_management.api.controlled_procurement"
		with patch(f"{module}._require"), \
			patch(f"{module}.frappe.new_doc", return_value=MagicMock(items=[], taxes=[])), \
			patch(f"{module}.frappe.get_cached_value", return_value="AED"), \
			patch(f"{module}._apply_taxes"), \
			self.assertRaises(frappe.ValidationError):
			controlled_procurement.preview_totals("Purchase Order", {
				"company": "MRG", "items": [], "additional_discount_percentage": 10, "discount_amount": 170,
			})
