# Copyright (c) 2026, Construction Management
# License: MIT

"""Opening retention on subcontract Purchase Orders and the release flag on Purchase Invoice."""

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields(
		{
			"Purchase Order": [
				{
					"fieldname": "custom_opening_retention",
					"fieldtype": "Currency",
					"label": "Opening Retention",
					"insert_after": "custom_retention_",
					"options": "currency",
					"allow_on_submit": 1,
					"description": (
						"Retention already held on this order before purchase invoices "
						"were recorded. Allocates the opening balance to this order and "
						"does not post a journal. Amount excludes VAT."
					),
				},
			],
			"Purchase Invoice": [
				{
					"fieldname": "custom_is_retention_release",
					"fieldtype": "Check",
					"label": "Retention Release",
					"insert_after": "custom_is_advance",
					"default": "0",
					"description": (
						"Releases held retention to the supplier. Posts Retention Payable "
						"and VAT to Accounts Payable, and does not deduct retention again."
					),
				},
			],
		},
		update=True,
	)
