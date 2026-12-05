# Copyright (c) 2026, Construction Management
# License: MIT

"""Make the LPO delivery contact (our side) editable instead of hard-coded in the print formats.

Existing non-SKADA LPOs printed "Mr. Shayan Azeem / 0566284045"; they get those values saved so
their prints do not change. SKADA LPOs never printed a contact and stay blank.
"""

import frappe

from construction_management.patches.import_lpo_print_formats import LPO_MRG_SKADA, _import_format, _sync_lpo_pf_html
from construction_management.purchase_order_print_context import (
	DEFAULT_DELIVERY_CONTACT_NAME,
	DEFAULT_DELIVERY_CONTACT_PHONE,
)
from construction_management.setup.install import create_lpo_fields


def execute():
	create_lpo_fields()
	frappe.clear_cache(doctype="Purchase Order")
	frappe.db.sql(
		"""
		UPDATE `tabPurchase Order`
		SET custom_delivery_contact_name = %(name)s, custom_delivery_contact_phone = %(phone)s
		WHERE UPPER(TRIM(IFNULL(company, ''))) != 'SKADA CONSTRUCTION L.L.C'
			AND IFNULL(custom_delivery_contact_name, '') = ''
			AND IFNULL(custom_delivery_contact_phone, '') = ''
		""",
		{"name": DEFAULT_DELIVERY_CONTACT_NAME, "phone": DEFAULT_DELIVERY_CONTACT_PHONE},
	)
	if frappe.db.exists("Print Format", LPO_MRG_SKADA):
		_import_format(LPO_MRG_SKADA)
	_sync_lpo_pf_html()
	frappe.db.commit()
