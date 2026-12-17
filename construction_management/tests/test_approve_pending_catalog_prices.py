# Copyright (c) 2026, Construction Management
# License: MIT

from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import UnitTestCase

from construction_management.patches import approve_pending_catalog_prices as patch_mod


class TestApprovePendingCatalogPrices(UnitTestCase):
	@patch.object(patch_mod, "_approve")
	@patch.object(patch_mod.frappe, "get_doc")
	@patch.object(patch_mod.frappe, "get_all", return_value=["CBPR-1"])
	def test_standalone_pending_request_is_approved(self, get_all, get_doc, approve):
		request = frappe._dict(name="CBPR-1", status="Pending CEO", purchase_order="")

		def apply(doc, comment):
			doc.status = "Approved"

		approve.side_effect = apply
		get_doc.return_value = request
		self.assertEqual(patch_mod._approve_standalone_requests(), 1)
		approve.assert_called_once()

	@patch.object(patch_mod, "_submit_if_requested")
	@patch.object(patch_mod, "_write_order_rates")
	@patch.object(patch_mod, "_set_price_status")
	@patch.object(patch_mod, "_approve")
	@patch.object(patch_mod.frappe, "get_doc")
	def test_pending_order_applies_its_catalog_request(self, get_doc, approve, set_status, write_rates, submit):
		request = frappe._dict(name="CBPR-9", status="Pending CEO")
		order = frappe._dict(
			name="PO-1",
			custom_po_price_status="Pending CEO",
			custom_po_price_proposal='{"requests":["CBPR-9"],"changes":[],"submit_on_approval":true}',
		)

		def apply(doc, comment):
			doc.status = "Approved"

		approve.side_effect = apply
		get_doc.side_effect = lambda doctype, name: order if doctype == "Purchase Order" else request
		self.assertEqual(patch_mod._approve_order("PO-1"), "Approved")
		write_rates.assert_called_once()
		set_status.assert_called_once()
		self.assertEqual(set_status.call_args.args[1], "Approved")
		submit.assert_called_once()

	@patch.object(patch_mod, "_set_price_status")
	@patch.object(patch_mod, "_approve")
	@patch.object(patch_mod.frappe, "get_doc")
	def test_moved_price_leaves_the_order_for_correction(self, get_doc, approve, set_status):
		request = frappe._dict(name="CBPR-9", status="Pending CEO")
		order = frappe._dict(
			name="PO-1",
			custom_po_price_status="Pending Accounts",
			custom_po_price_proposal='{"requests":["CBPR-9"],"changes":[]}',
		)

		def apply(doc, comment):
			doc.status = "Needs Correction"

		approve.side_effect = apply
		get_doc.side_effect = lambda doctype, name: order if doctype == "Purchase Order" else request
		self.assertEqual(patch_mod._approve_order("PO-1"), "Needs Correction")
		self.assertEqual(set_status.call_args.args[1], "Needs Correction")
