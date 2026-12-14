# Copyright (c) 2026, Construction Management
# License: MIT

"""Drop the unique constraint on auto-consumption source links.

Frappe's unique check counts cancelled documents, so amending a consumption
Stock Entry failed while the cancelled original still held the GRN link.
consumable_receipt still refuses a second non-cancelled issue for one source.
"""

import frappe


SOURCE_FIELDS = (
	"custom_source_purchase_receipt",
	"custom_source_material_transfer",
)


def execute():
	for fieldname in SOURCE_FIELDS:
		name = frappe.db.get_value("Custom Field", {"dt": "Stock Entry", "fieldname": fieldname}, "name")
		if name:
			frappe.db.set_value("Custom Field", name, "unique", 0, update_modified=False)
		_drop_unique_index(fieldname)
	frappe.clear_cache(doctype="Stock Entry")


def _drop_unique_index(column):
	rows = frappe.db.sql(
		"show index from `tabStock Entry` where Column_name = %s and Non_unique = 0",
		column,
		as_dict=True,
	)
	dropped = set()
	for row in rows:
		key = row.Key_name
		if not key or key == "PRIMARY" or key in dropped:
			continue
		frappe.db.sql_ddl(f"alter table `tabStock Entry` drop index `{key}`")
		dropped.add(key)
