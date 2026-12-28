"""Focused checks for warehouse-only transfers and procurement audit summaries."""

import json
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.api import controlled_procurement as procurement
from construction_management.api import procurement_insights


class TestProcurementRevisions(UnitTestCase):
	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._catalog_item")
	@patch("construction_management.api.controlled_procurement.frappe.get_all", return_value=[])
	def test_transfer_stock_preview_uses_zero_for_missing_bin(self, get_all, catalog_item, exists, company, require):
		catalog_item.return_value = frappe._dict(controlled_item_type="Stockable", is_stock_item=1)
		result = procurement.get_transfer_stock_preview("Stores - MRG", ["ITEM-1", "ITEM-1"])
		self.assertEqual(result["balances"], {"ITEM-1": 0.0})
		require.assert_called_once_with(procurement.STOCK_ROLES)
		get_all.assert_called_once()
		self.assertEqual(get_all.call_args.kwargs["filters"]["item_code"], ["in", ["ITEM-1"]])

	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=False)
	def test_transfer_stock_preview_rejects_other_company_warehouse(self, exists, company, require):
		with self.assertRaises(frappe.PermissionError):
			procurement.get_transfer_stock_preview("Other company warehouse", ["ITEM-1"])
		self.assertEqual(exists.call_args.args[0], "Warehouse")
		self.assertEqual(exists.call_args.args[1]["company"], "MRG")

	@patch("construction_management.api.controlled_procurement._require")
	@patch("construction_management.api.controlled_procurement._document_company", return_value="MRG")
	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	@patch("construction_management.api.controlled_procurement._catalog_item")
	def test_transfer_stock_preview_rejects_nonstock_item(self, catalog_item, exists, company, require):
		catalog_item.return_value = frappe._dict(controlled_item_type="Service", is_stock_item=0)
		with self.assertRaisesRegex(frappe.ValidationError, "maintain stock"):
			procurement.get_transfer_stock_preview("Stores - MRG", ["SERVICE-1"])

	def test_insights_include_every_procurement_workspace_role(self):
		self.assertEqual(procurement_insights.INSIGHT_ROLES, procurement.CATALOG_ROLES)
		self.assertIn("Purchase User", procurement_insights.INSIGHT_ROLES)
		self.assertIn("Stock User", procurement_insights.INSIGHT_ROLES)
		self.assertIn("Accounts User", procurement_insights.INSIGHT_ROLES)

	@patch("construction_management.api.procurement_insights._warehouse_scope_filters", return_value=("wh.custom_project = %(project)s", {"company": "MRG", "project": "PROJ-1", "site_location": ""}))
	@patch("construction_management.api.procurement_insights.frappe.get_cached_value", return_value="AED")
	@patch("construction_management.api.procurement_insights.frappe.get_all", return_value=[])
	@patch("construction_management.api.procurement_insights.frappe.db.sql", return_value=[])
	@patch("construction_management.api.procurement_insights._insight_project", return_value=("MRG", "PROJ-1"))
	def test_procurement_insights_adds_item_names_and_metrics(self, insight_project, sql, get_all, currency, warehouse_scope):
		sql.side_effect = [
			[frappe._dict(item_code="ITEM-1", qty=5, amount=250)],
			[],
			[],
		]
		get_all.return_value = [frappe._dict(name="ITEM-1", item_name="Sample Item")]
		report = procurement_insights.get_procurement_insights("PROJ-1")
		self.assertEqual(report["metrics"]["ordered"]["qty_kind"], "qty")
		self.assertEqual(report["currency"], "AED")
		self.assertEqual(report["rows"][0]["item_name"], "Sample Item")
		self.assertEqual(report["rows"][0]["ordered"], 5.0)
		self.assertEqual(report["rows"][0]["ordered_value"], 250.0)
		self.assertEqual(report["summary"]["ordered"]["qty"], 5.0)
		self.assertEqual(report["summary"]["ordered"]["value"], 250.0)

	@patch("construction_management.api.procurement_insights._warehouse_scope_filters", return_value=("wh.custom_project = %(project)s", {"company": "MRG", "project": "PROJ-1", "site_location": ""}))
	@patch("construction_management.api.procurement_insights.frappe.get_cached_value", return_value="AED")
	@patch("construction_management.api.procurement_insights.frappe.get_all", return_value=[])
	@patch("construction_management.api.procurement_insights.frappe.db.sql")
	@patch("construction_management.api.procurement_insights._insight_project", return_value=("MRG", "PROJ-1"))
	def test_procurement_insights_respects_date_filters(self, insight_project, sql, get_all, currency, warehouse_scope):
		sql.side_effect = [[], [], []]
		report = procurement_insights.get_procurement_insights("PROJ-1", "2026-01-01", "2026-01-31")
		self.assertTrue(report["filtered"])
		self.assertEqual(report["from_date"], "2026-01-01")
		self.assertEqual(report["to_date"], "2026-01-31")
		po_sql = sql.call_args_list[0].args[0]
		self.assertIn("transaction_date", po_sql)
		self.assertEqual(sql.call_args_list[0].args[1]["from_date"], "2026-01-01")
		sle_sql = sql.call_args_list[1].args[0]
		self.assertIn("posting_date", sle_sql)
		self.assertEqual(sql.call_args_list[1].args[1]["to_date"], "2026-01-31")

	@patch("construction_management.api.procurement_insights._warehouse_scope_filters", return_value=("wh.custom_project = %(project)s", {"company": "MRG", "project": "PROJ-1", "site_location": ""}))
	@patch("construction_management.api.procurement_insights.frappe.get_cached_value", return_value="AED")
	@patch("construction_management.api.procurement_insights.frappe.get_all", return_value=[])
	@patch("construction_management.api.procurement_insights.frappe.db.sql")
	@patch("construction_management.api.procurement_insights._insight_project", return_value=("MRG", "PROJ-1"))
	def test_procurement_insights_movement_values(self, insight_project, sql, get_all, currency, warehouse_scope):
		sql.side_effect = [
			[],
			[frappe._dict(
				item_code="ITEM-1",
				voucher_type="Purchase Receipt",
				purpose=None,
				inbound=3,
				outbound=0,
				inbound_value=120,
				outbound_value=0,
			)],
			[],
		]
		report = procurement_insights.get_procurement_insights("PROJ-1")
		self.assertEqual(report["rows"][0]["received"], 3.0)
		self.assertEqual(report["rows"][0]["received_value"], 120.0)
		self.assertEqual(report["summary"]["received"]["value"], 120.0)

	@patch("construction_management.api.procurement_insights._insight_project", return_value=("MRG", "PROJ-1"))
	def test_insight_breakdown_rejects_invalid_metric(self, insight_project):
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid insight metric"):
			procurement_insights.get_procurement_insight_breakdown("PROJ-1", "ITEM-1", "invalid")

	@patch("construction_management.api.procurement_insights._breakdown_row")
	@patch("construction_management.api.procurement_insights.frappe.db.sql")
	@patch("construction_management.api.procurement_insights.frappe.db.exists", return_value=True)
	@patch("construction_management.api.procurement_insights._insight_project", return_value=("MRG", "PROJ-1"))
	def test_insight_breakdown_ordered_rows(self, insight_project, exists, sql, breakdown_row):
		sql.return_value = [
			frappe._dict(name="PO-1", posting_date="2026-01-01", qty=2, amount=100, warehouse="Stores - MRG"),
		]
		breakdown_row.return_value = {
			"doctype": "Purchase Order", "name": "PO-1", "qty": 2, "kind": "orders",
		}
		result = procurement_insights.get_procurement_insight_breakdown("PROJ-1", "ITEM-1", "ordered")
		self.assertEqual(result["metric"], "ordered")
		self.assertEqual(result["rows"][0]["name"], "PO-1")
		breakdown_row.assert_called_once_with("Purchase Order", "PO-1", "2026-01-01", 2, 100, "Stores - MRG")

	@patch("construction_management.api.procurement_insights._require")
	@patch("construction_management.api.procurement_insights._company", return_value="MRG")
	def test_unrestricted_ledger_keeps_separate_permission(self, company, require):
		procurement_insights._ledger_scope("", "", "", "", "", "")
		require.assert_called_once_with(procurement_insights.LEDGER_ROLES)
		self.assertNotIn("Purchase User", procurement_insights.LEDGER_ROLES)
		self.assertIn("Stock Manager", procurement_insights.LEDGER_ROLES)

	@patch("construction_management.api.procurement_insights._require")
	@patch("construction_management.api.procurement_insights._company", return_value="MRG")
	def test_ledger_scope_limits_to_controlled_catalog_items(self, company, require):
		_, where, _ = procurement_insights._ledger_scope("", "", "", "", "", "")
		self.assertIn("controlled_procurement_catalog = 1", where)

	@patch("construction_management.api.controlled_procurement._require")
	def test_document_sort_rejects_unapproved_sql_field(self, require):
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid document sort"):
			procurement.get_controlled_documents("Purchase Order", sort_by="name; drop table")

	def test_ledger_export_escapes_spreadsheet_formulas(self):
		self.assertEqual(procurement_insights._csv_text("=1+1"), "'=1+1")
		self.assertEqual(procurement_insights._csv_text("ITEM-1"), "ITEM-1")

	def test_ledger_filter_options_reject_unapproved_field(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Invalid stock-ledger filter"):
			procurement_insights.get_stock_ledger_options("voucher_no")

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=False)
	def test_tagging_excludes_users_without_enabled_raven(self, exists):
		doc = frappe._dict(doctype="Purchase Order", company="MRG")
		self.assertFalse(procurement._eligible_tag_user(doc, "disabled@example.com"))

	@patch("construction_management.api.controlled_procurement._validate_transfer_stock")
	@patch("construction_management.api.controlled_procurement._validate_allocation")
	@patch("construction_management.api.controlled_procurement._validate_transfer_warehouses")
	@patch("construction_management.api.controlled_procurement._catalog_item")
	def test_transfer_validation_does_not_require_boq(self, catalog_item, validate_warehouses, validate_allocation, validate_stock):
		catalog_item.return_value = frappe._dict(controlled_item_type="Stockable", is_stock_item=1, stock_uom="Tonne")
		row = frappe._dict(item_code="ITEM-1", uom="Tonne", stock_uom="Tonne", s_warehouse="From", t_warehouse="To")
		doc = MagicMock()
		doc.doctype = "Stock Entry"
		doc.purpose = "Material Transfer"
		doc.company = "MRG"
		doc.from_warehouse = "From"
		doc.to_warehouse = "To"
		doc.flags.controlled_procurement_api = True
		doc.get.side_effect = lambda field: {"controlled_procurement": 1, "items": [row]}.get(field)
		doc.is_new.return_value = False
		doc.docstatus = 0
		procurement.validate_transaction(doc)
		validate_warehouses.assert_called_once_with("MRG", "From", "To")
		validate_stock.assert_not_called()  # a short draft may be saved
		validate_allocation.assert_not_called()

		doc.docstatus = 1
		procurement.validate_transaction(doc)
		validate_stock.assert_called_once_with(doc)  # submitting needs the stock

	@patch("construction_management.api.controlled_procurement.frappe.db.exists", return_value=True)
	def test_transfer_warehouses_need_no_project(self, exists):
		procurement._validate_transfer_warehouses("MRG", "Stores - MRG", "Site - MRG")
		self.assertEqual(exists.call_count, 2)

	def test_transfer_rejects_same_warehouse(self):
		with self.assertRaisesRegex(frappe.ValidationError, "different From and To"):
			procurement._validate_transfer_warehouses("MRG", "Stores - MRG", "Stores - MRG")

	@patch("construction_management.api.controlled_procurement.frappe.get_meta")
	def test_version_summary_includes_field_and_item_edits(self, get_meta):
		get_meta.return_value.get_label.side_effect = lambda name: name.replace("_", " ").title()
		changes = procurement._version_changes("Purchase Receipt", json.dumps({
			"changed": [["supplier_delivery_note", "DN-1", "DN-2"], ["grand_total", 100, 200]],
			"added": [["items", {"item_code": "ITEM-2", "qty": 3}]],
			"removed": [["items", {"item_code": "ITEM-1"}]],
			"row_changed": [["items", "ROW-1", 1, [["qty", 1, 2]]]],
		}))
		self.assertIn("Supplier Delivery Note: DN-1 → DN-2", changes)
		self.assertIn("Added item ITEM-2 (qty 3)", changes)
		self.assertIn("Removed item ITEM-1", changes)
		self.assertIn("Item ROW-1: Qty 1 → 2", changes)
		self.assertEqual(len(changes), 4)

	@patch("construction_management.api.controlled_procurement.frappe.copy_doc")
	@patch("construction_management.api.controlled_procurement._controlled_doc")
	def test_amendment_links_native_predecessor(self, controlled_doc, copy_doc):
		original = MagicMock(name="GRN-1")
		original.name = "GRN-1"
		original.docstatus = 2
		controlled_doc.return_value = original
		amended = MagicMock()
		amended.name = "GRN-1-1"
		amended.docstatus = 0
		amended.doctype = "Purchase Receipt"
		amended.meta.has_field.return_value = True
		# Cancel tombstones the DO on the cancelled predecessor; amend restores the original.
		amended.get = MagicMock(side_effect=lambda key, default=None: {
			"supplier_delivery_note": "87567252#CANCELLED#GRN-1",
		}.get(key, default))
		copy_doc.return_value = amended
		result = procurement._cancel_and_amend("Purchase Receipt", "GRN-1", True)
		self.assertEqual(amended.amended_from, "GRN-1")
		self.assertEqual(amended.supplier_delivery_note, "87567252")
		amended.insert.assert_called_once()
		self.assertEqual(result["name"], "GRN-1-1")

	def test_release_supplier_delivery_note_tombstones_cancelled_do(self):
		doc = MagicMock()
		doc.name = "GRN-1"
		doc.meta.has_field.return_value = True
		doc.get = MagicMock(return_value="87567252")
		procurement.release_supplier_delivery_note_on_cancel(doc)
		doc.db_set.assert_called_once_with(
			"supplier_delivery_note", "87567252#CANCELLED#GRN-1", update_modified=False,
		)
		self.assertEqual(doc.supplier_delivery_note, "87567252#CANCELLED#GRN-1")

	def test_original_supplier_delivery_note_strips_tombstone(self):
		self.assertEqual(
			procurement.original_supplier_delivery_note("87567252#CANCELLED#GRN-1"),
			"87567252",
		)
		self.assertEqual(procurement.original_supplier_delivery_note("87567252"), "87567252")

	def test_material_transfer_sets_posting_time_flag(self):
		"""Regression: without set_posting_time ERPNext overwrites posting_date to today."""
		doc = MagicMock()
		doc.company = "MRG"
		doc.posting_date = None
		doc.items = []
		with patch("construction_management.api.controlled_procurement._require"), \
			patch("construction_management.api.controlled_procurement._document_company", return_value="MRG"), \
			patch("construction_management.api.controlled_procurement._validate_line_data"), \
			patch("construction_management.api.controlled_procurement._validate_transfer_warehouses"), \
			patch("construction_management.api.controlled_procurement._catalog_item", return_value=frappe._dict(controlled_item_type="Stockable", is_stock_item=1)), \
			patch("construction_management.api.controlled_procurement._append_item"), \
			patch("construction_management.api.controlled_procurement.frappe.new_doc", return_value=doc), \
			patch("construction_management.api.controlled_procurement.frappe.db.get_value", return_value="Material Transfer"):
			procurement.create_material_transfer({
				"company": "MRG", "source_warehouse": "From", "target_warehouse": "To",
				"posting_date": "2026-01-15", "posting_time": "14:30",
				"items": [{"item_code": "ITEM-1", "qty": 1, "rate": 10, "notes": "line note"}],
			})
		self.assertEqual(doc.set_posting_time, 1)
		self.assertEqual(str(doc.posting_date), "2026-01-15")
		self.assertEqual(doc.posting_time, "14:30:00")

	def test_transfer_posting_time_is_kept_unless_given(self):
		doc = frappe._dict(posting_time="16:58:33.316011")
		procurement._set_transfer_posting(doc, "2026-12-05")
		self.assertEqual(doc.posting_time, "16:58:33.316011")
		procurement._set_transfer_posting(doc, "2026-12-05", "08:05:09")
		self.assertEqual(doc.posting_time, "08:05:09")
		with self.assertRaises(frappe.ValidationError):
			procurement._set_transfer_posting(doc, "2026-12-05", "25:99")

	@patch("construction_management.api.controlled_procurement._controlled_doc")
	def test_only_draft_transfers_can_be_deleted(self, controlled_doc):
		def transfer(docstatus, purpose="Material Transfer"):
			doc = MagicMock(docstatus=docstatus, purpose=purpose)
			doc.get = MagicMock(side_effect=lambda key, default=None: {"controlled_procurement": 1}.get(key, default))
			return doc

		draft = transfer(0)
		controlled_doc.return_value = draft
		self.assertEqual(procurement.delete_material_transfer("MAT-STE-1"), {"name": "MAT-STE-1", "deleted": True})
		draft.delete.assert_called_once()
		controlled_doc.assert_called_with("Stock Entry", "MAT-STE-1", "delete")

		for doc in (transfer(1), transfer(2), transfer(0, "Material Issue")):
			controlled_doc.return_value = doc
			with self.assertRaises(frappe.ValidationError):
				procurement.delete_material_transfer("MAT-STE-2")
			doc.delete.assert_not_called()

	@patch("construction_management.api.controlled_procurement.frappe.copy_doc")
	@patch("construction_management.api.controlled_procurement._controlled_doc")
	def test_amend_purchase_order_clears_creation_request_id(self, controlled_doc, copy_doc):
		original = MagicMock()
		original.name = "PUR-ORD-1"
		original.docstatus = 2
		original.get = MagicMock(side_effect=lambda key, default=None: {
			"controlled_procurement": 1, "custom_lpo_type": "Standard",
		}.get(key, default))
		controlled_doc.return_value = original
		amended = MagicMock()
		amended.name = "PUR-ORD-1-1"
		amended.docstatus = 0
		amended.custom_creation_request_id = "5986ee97-755b-411c-8f33-652c5c5f2c35"
		copy_doc.return_value = amended
		result = procurement.amend_purchase_order("PUR-ORD-1")
		self.assertIsNone(amended.custom_creation_request_id)
		amended.insert.assert_called_once()
		self.assertEqual(result["name"], "PUR-ORD-1-1")

	@patch("construction_management.api.controlled_procurement._controlled_doc")
	def test_cancellation_restrictions_are_not_bypassed(self, controlled_doc):
		doc = controlled_doc.return_value
		doc.docstatus = 1
		doc.cancel.side_effect = frappe.ValidationError("Linked invoice prevents cancellation")
		with self.assertRaisesRegex(frappe.ValidationError, "Linked invoice"):
			procurement._cancel_and_amend("Purchase Receipt", "GRN-1", False)
