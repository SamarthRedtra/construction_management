"""Work lines saved before they had their own number of subcontractor workers: all of the report's."""

import frappe


def execute():
	frappe.db.sql(
		"""update `tabSite Daily Report Work` w join `tabSite Daily Report` r on r.name = w.parent
		set w.subcontractors = r.subcontractor_workers
		where ifnull(w.subcontractors, 0) = 0 and ifnull(r.subcontractor_workers, 0) > 0"""
	)
