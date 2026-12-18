# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.patches import release_pending_approvals as patch_mod
from construction_management.patches.approve_pending_catalog_prices import _approve_pending_orders


class TestReleasePendingApprovals(UnitTestCase):
	@patch("construction_management.patches.approve_pending_catalog_prices._approve_order", return_value="Approved")
	@patch("construction_management.patches.approve_pending_catalog_prices.frappe.get_all", return_value=["PO-PRICE"])
	def test_pending_price_order_is_approved(self, get_all, approve_order):
		self.assertEqual(_approve_pending_orders(), 1)
		approve_order.assert_called_once_with("PO-PRICE")

	@patch.object(patch_mod, "_set_lpo_status")
	@patch.object(patch_mod.frappe, "get_all")
	@patch.object(patch_mod.frappe, "get_doc")
	def test_pending_manual_lpo_is_submitted(self, get_doc, get_all, set_status):
		doc = MagicMock()
		doc.docstatus = 0
		doc.custom_lpo_approval_status = "Pending CEO"
		get_doc.return_value = doc
		get_all.side_effect = [["PO-MANUAL"], []]
		self.assertEqual(patch_mod._release_manual_lpos(), (1, 0))
		set_status.assert_called_once_with(doc, "Approved")
		doc.submit.assert_called_once()

	@patch.object(patch_mod, "_apply_catalog_request_now", return_value="Approved")
	@patch.object(patch_mod.frappe, "get_doc")
	@patch.object(patch_mod.frappe, "get_all", return_value=["CCR-1"])
	def test_pending_catalog_request_is_applied(self, get_all, get_doc, apply):
		doc = frappe._dict(name="CCR-1", status="Pending Accounts")
		get_doc.return_value = doc
		self.assertEqual(patch_mod._release_catalog_requests(), 1)
		apply.assert_called_once_with(doc)
