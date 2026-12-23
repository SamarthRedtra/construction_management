# Copyright (c) 2026, Construction Management
# License: MIT

"""API behind the mobile site report form (/site-report/<name>)."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, formatdate, getdate, now_datetime

from construction_management.dpr_bot import engine

REPORT = engine.REPORT
MANAGER_ROLES = {"System Manager", "Projects Manager", "CEO"}
EDIT_DAYS = 3  # site users may fill / correct a report up to this many days after its date
IMAGE_TYPES = {"jpg", "jpeg", "png", "webp", "heic", "heif", "gif"}
MAX_PHOTO_BYTES = 10 * 1024 * 1024
NUMBER_FIELDS = ("staff_on_site", "labour_worked", "subcontractor_workers")
TEXT_FIELDS = ("equipment_used", "work_done", "plan_for_tomorrow", "blockers", "needs_from_office")
OVERHEAD_CATEGORIES = ("Transport", "Equipment hire", "Fuel", "Food & accommodation", "Tools", "Other")


def _is_manager(user: str | None = None) -> bool:
	return bool(MANAGER_ROLES.intersection(frappe.get_roles(user or frappe.session.user)))


def _team_users(project: str) -> set[str]:
	employees = frappe.get_all(
		"Project Team Member",
		filters={"parent": project, "parenttype": "Project"},
		pluck="employee",
	)
	if not employees:
		return set()
	return set(
		frappe.get_all("Employee", filters={"name": ["in", employees], "user_id": ["is", "set"]}, pluck="user_id")
	)


def can_access(report, user: str | None = None) -> bool:
	user = user or frappe.session.user
	if user == "Guest":
		return False
	if user == "Administrator" or _is_manager(user):
		return True
	if user in (report.engineer_users or "").splitlines():
		return True
	return user in _team_users(report.project)


def _get(name: str, for_edit: bool = False):
	if not frappe.db.exists(REPORT, name):
		frappe.throw(_("Site report {0} not found").format(name), frappe.DoesNotExistError)
	report = frappe.get_doc(REPORT, name)
	if not can_access(report):
		frappe.throw(_("You are not on the site team of this project."), frappe.PermissionError)
	if for_edit and not can_edit(report):
		frappe.throw(_("This report is closed. Ask the project manager to correct it."), frappe.PermissionError)
	return report


def can_edit(report) -> bool:
	if _is_manager() or frappe.session.user == "Administrator":
		return True
	return getdate(add_days(report.report_date, EDIT_DAYS)) >= getdate(now_datetime())


def _payload(report) -> dict:
	settings = engine.get_settings()
	files = {
		f.file_url: f.name
		for f in frappe.get_all(
			"File",
			filters={"attached_to_doctype": REPORT, "attached_to_name": report.name},
			fields=["name", "file_url"],
		)
	}
	return {
		"name": report.name,
		"project": report.project,
		"project_label": engine._project_label(report.project),
		"company": report.company,
		"report_date": str(report.report_date),
		"report_date_label": formatdate(report.report_date),
		"status": report.status,
		"on_time": bool(report.on_time),
		"deadline": engine.report_deadline(settings, report.report_date).strftime("%H:%M"),
		"roster": report.roster,
		"roster_workers": cint(report.roster_workers),
		**{f: cint(report.get(f)) if report.get(f) is not None else None for f in NUMBER_FIELDS},
		**{f: report.get(f) or "" for f in TEXT_FIELDS},
		"materials": [
			{
				"item_code": m.item_code,
				"item_name": m.item_name,
				"qty": flt(m.qty),
				"uom": m.uom,
				"source": m.source,
				"stock_entry": m.stock_entry,
			}
			for m in report.materials
		],
		**warehouse_materials(report.project, report.report_date),
		**project_boq_work(report),
		"overheads": [
			{"category": o.category, "description": o.description, "amount": flt(o.amount)} for o in report.overheads
		],
		"photos": [{"image": p.image, "caption": p.caption, "file": files.get(p.image)} for p in report.photos],
		"overhead_categories": list(OVERHEAD_CATEGORIES),
		"quality_flags": [f for f in (report.quality_flags or "").splitlines() if f.strip()],
		"checks": [
			{
				"key": c.key,
				"check": c.check,
				"severity": c.severity,
				"detail": c.detail,
				"question": c.question if cint(c.needs_answer) else None,
				"answer": c.answer or "",
				"answer_status": c.answer_status or None,
			}
			for c in report.checks
		],
		"submitted_by": engine._full_name(report.submitted_by) if report.submitted_by else None,
		"submitted_at": str(report.submitted_at) if report.submitted_at else None,
		"can_edit": can_edit(report),
	}


@frappe.whitelist()
def get_site_report(name: str) -> dict:
	return _payload(_get(name))


def _apply(report, data: dict) -> None:
	for field in NUMBER_FIELDS:
		if field in data:
			value = data.get(field)
			report.set(field, None if value in (None, "") else max(cint(value), 0))
	for field in TEXT_FIELDS:
		if field in data:
			report.set(field, (data.get(field) or "").strip())

	if "work_items" in data:
		_apply_work_items(report, data.get("work_items") or [])

	if "materials" in data:
		# ERP issues stay as they are; the site's own lines are replaced
		rows = [m.as_dict() for m in report.materials if m.source == "Issued in ERP"]
		for line in data.get("materials") or []:
			if line.get("source") == "Issued in ERP":
				continue
			name = (line.get("item_name") or "").strip()
			item_code = line.get("item_code") or None
			if item_code and not frappe.db.exists("Item", item_code):
				item_code = None
			if not (name or item_code) or flt(line.get("qty")) <= 0:
				continue
			if item_code and not name:
				name = frappe.db.get_value("Item", item_code, "item_name")
			uom = line.get("uom") or None
			if uom and not frappe.db.exists("UOM", uom):
				uom = None
			rows.append(
				{"item_code": item_code, "item_name": name, "qty": flt(line.get("qty")), "uom": uom, "source": "Reported by site"}
			)
		report.set("materials", [{k: r.get(k) for k in ("item_code", "item_name", "qty", "uom", "source", "stock_entry")} for r in rows])

	if "overheads" in data:
		rows = []
		for line in data.get("overheads") or []:
			category = line.get("category") if line.get("category") in OVERHEAD_CATEGORIES else "Other"
			if flt(line.get("amount")) <= 0 and not (line.get("description") or "").strip():
				continue
			rows.append({"category": category, "description": (line.get("description") or "").strip(), "amount": flt(line.get("amount"))})
		report.set("overheads", rows)

	if "photos" in data:
		allowed = set(
			frappe.get_all(
				"File",
				filters={"attached_to_doctype": REPORT, "attached_to_name": report.name},
				pluck="file_url",
			)
		)
		report.set(
			"photos",
			[
				{"image": p.get("image"), "caption": (p.get("caption") or "").strip()}
				for p in data.get("photos") or []
				if p.get("image") in allowed
			],
		)


def _data(data) -> dict:
	if isinstance(data, str):
		data = json.loads(data or "{}")
	return data or {}


def _refresh_checks(report, data: dict) -> None:
	from construction_management.dpr_bot import checks

	checks.refresh(report, engine.get_settings(), answers=data.get("answers"), user=frappe.session.user)


def _after_save(report) -> None:
	"""Form answers to questions asked in Raven, and questions that appeared after an edit."""
	from construction_management.ai_employees import questions

	for name, text in report.flags.question_answers or []:
		questions.answer_from_form(engine.employee(), name, text, frappe.session.user)
	report.reload()


@frappe.whitelist(methods=["POST"])
def save_site_report(name: str, data) -> dict:
	report = _get(name, for_edit=True)
	data = _data(data)
	_apply(report, data)
	if report.status == "Submitted":
		_refresh_checks(report, data)
		report.add_comment("Edit", _("Site report updated after submission by {0}").format(frappe.session.user))
	report.save(ignore_permissions=True)
	if report.status == "Submitted":
		pending = report.flags.question_answers
		frappe.db.commit()
		report.flags.question_answers = pending
		_after_save(report)
		if engine.ready() and report.channel_id:
			engine.ask_questions(report)
	return _payload(report)


@frappe.whitelist(methods=["POST"])
def submit_site_report(name: str, data=None) -> dict:
	report = _get(name, for_edit=True)
	data = _data(data)
	if data:
		_apply(report, data)
	missing = []
	if report.labour_worked is None or report.labour_worked == "":
		missing.append(_("Labour worked"))
	if project_boq_work(report)["boq_items"]:
		if not report.get("work_items"):
			missing.append(_("Today's quantity for a BOQ item"))
	elif not (report.work_done or "").strip():
		missing.append(_("Work done today"))
	if missing:
		frappe.throw(_("Please fill: {0}").format(", ".join(missing)))

	first_submit = report.status != "Submitted"
	if first_submit:
		now = now_datetime()
		report.status = "Submitted"
		report.submitted_by = frappe.session.user
		report.submitted_at = now
		report.on_time = 1 if now <= engine.report_deadline(engine.get_settings(), report.report_date) else 0
	_refresh_checks(report, data)
	report.save(ignore_permissions=True)
	pending = report.flags.question_answers
	frappe.db.commit()
	report.flags.question_answers = pending
	_after_save(report)
	if first_submit:
		engine.acknowledge(report, first_submit)
	elif engine.ready() and report.channel_id:
		engine.ask_questions(report)
	return _payload(report)


@frappe.whitelist(methods=["POST"])
def upload_site_photo(name: str) -> dict:
	report = _get(name, for_edit=True)
	upload = frappe.request.files.get("file") if getattr(frappe, "request", None) else None
	if not upload:
		frappe.throw(_("No photo received"))
	filename = upload.filename or "photo.jpg"
	extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
	if extension not in IMAGE_TYPES:
		frappe.throw(_("Only photos can be attached (jpg, png, webp, heic)."))
	content = upload.stream.read()
	if len(content) > MAX_PHOTO_BYTES:
		frappe.throw(_("The photo is larger than 10 MB."))
	file_doc = frappe.get_doc(
		{
			"doctype": "File",
			"file_name": f"{report.project}-{report.report_date}-{filename}",
			"attached_to_doctype": REPORT,
			"attached_to_name": report.name,
			"is_private": 1,
			"content": content,
		}
	).insert(ignore_permissions=True)
	return {"image": file_doc.file_url, "file": file_doc.name}


@frappe.whitelist()
def my_site_reports() -> list[dict]:
	"""Recent site reports the current user is asked for (landing page of /site-report)."""
	user = frappe.session.user
	since = add_days(getdate(now_datetime()), -EDIT_DAYS)
	rows = frappe.get_all(
		REPORT,
		filters={"report_date": [">=", since]},
		fields=["name", "project", "report_date", "status", "engineer_users"],
		order_by="report_date desc, project asc",
	)
	manager = _is_manager(user) or user == "Administrator"
	result = []
	for row in rows:
		if manager or user in (row.engineer_users or "").splitlines() or user in _team_users(row.project):
			result.append(
				{
					"name": row.name,
					"project_label": engine._project_label(row.project),
					"report_date_label": formatdate(row.report_date),
					"status": row.status,
				}
			)
	return result


@frappe.whitelist()
def site_photo(name: str, file: str) -> None:
	"""Stream one of the report's photos to the site team (they may not have Desk access to the file)."""
	report = _get(name)
	file_doc = frappe.get_doc("File", file)
	if file_doc.attached_to_doctype != REPORT or file_doc.attached_to_name != report.name:
		frappe.throw(_("Photo not found"), frappe.DoesNotExistError)
	frappe.local.response.update(
		{
			"type": "download",
			"filename": file_doc.file_name,
			"filecontent": file_doc.get_content(),
			"display_content_as": "inline",
		}
	)


def project_boq_work(report) -> dict:
	"""BOQ lines for the project, with any quantity already saved on this report."""
	saved = {row.boq_item: flt(row.qty) for row in (report.get("work_items") or []) if row.boq_item}
	rows = frappe.get_all(
		"BOQ Item",
		filters={"project": report.project},
		fields=["name", "label", "description", "unit", "balance_qty"],
		order_by="label asc, name asc",
	)
	return {
		"boq_items": [
			{
				"boq_item": row.name,
				"label": _boq_label(row),
				"unit": row.unit or "",
				"balance_qty": flt(row.balance_qty),
				"qty": saved.get(row.name) or None,
			}
			for row in rows
		],
		"work_items": [
			{"boq_item": row.boq_item, "label": row.label, "qty": flt(row.qty), "unit": row.unit}
			for row in (report.get("work_items") or [])
		],
	}


def _boq_label(row) -> str:
	label = (row.label or "").strip()
	if label:
		return label
	return frappe.utils.strip_html(row.description or "").strip() or row.name


def _apply_work_items(report, lines: list) -> None:
	allowed = {
		row.name: row
		for row in frappe.get_all(
			"BOQ Item",
			filters={"project": report.project},
			fields=["name", "label", "description", "unit"],
		)
	}
	saved = []
	for line in lines:
		boq_item = line.get("boq_item")
		qty = flt(line.get("qty"))
		item = allowed.get(boq_item)
		if not item or qty <= 0:
			continue
		saved.append({"boq_item": boq_item, "label": _boq_label(item), "qty": qty, "unit": item.unit or ""})
	had_lines = bool(report.get("work_items"))
	report.set("work_items", saved)
	if saved:
		report.work_done = "\n".join(
			f"{row['label']}: {flt(row['qty'])} {row['unit']}".strip() for row in saved
		)
	elif had_lines:
		report.work_done = ""


def warehouse_materials(project: str, report_date=None) -> dict:
	"""Items the project warehouse currently holds, so the site report can select them."""
	warehouse = frappe.db.get_value("Project", project, "site_location") if project else None
	if not warehouse:
		return {"warehouse": "", "warehouse_items": []}
	rows = frappe.db.sql(
		"""
		select b.item_code, i.item_name, i.stock_uom, b.actual_qty
		from `tabBin` b
		left join `tabItem` i on i.name = b.item_code
		where b.warehouse = %s and b.actual_qty > 0
		order by coalesce(i.item_name, b.item_code)
		""",
		warehouse,
		as_dict=True,
	)
	return {
		"warehouse": warehouse,
		"warehouse_items": [
			{
				"item_code": row.item_code,
				"item_name": row.item_name or row.item_code,
				"uom": row.stock_uom or "",
				"available_qty": flt(row.actual_qty),
			}
			for row in rows
		],
	}


@frappe.whitelist()
def search_items(txt: str = "") -> list[dict]:
	txt = (txt or "").strip()
	if len(txt) < 2:
		return []
	return frappe.get_all(
		"Item",
		filters={"disabled": 0},
		or_filters={"item_code": ["like", f"%{txt}%"], "item_name": ["like", f"%{txt}%"]},
		fields=["item_code", "item_name", "stock_uom"],
		limit_page_length=15,
		order_by="item_name asc",
	)
