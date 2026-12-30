# Copyright (c) 2026, Construction Management
# License: MIT

"""API behind the mobile site report form (/site-report/<name>)."""

from __future__ import annotations

import json
from collections import Counter
from html import escape

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, formatdate, getdate, now_datetime

from construction_management.construction_management.doctype.daily_progress_record.daily_progress_record import (
	MAX_DPRS_PER_DAY,
)
from construction_management.dpr_bot import approvals, checkins, engine, form_data

REPORT = engine.REPORT
MANAGER_ROLES = {"System Manager", "Projects Manager", "CEO"}
EDIT_DAYS = 7  # site users may fill / correct a report up to this many days after its date
IMAGE_TYPES = {"jpg", "jpeg", "png", "webp", "heic", "heif", "gif"}
FILE_TYPES = IMAGE_TYPES | {"pdf"}
MAX_PHOTO_BYTES = 10 * 1024 * 1024
LINE_FIELDS = ("boq_item", "project_site", "activity")  # a material or photo carries those of its BOQ line
NUMBER_FIELDS = ("staff_on_site", "labour_worked", "subcontractor_workers")
TEXT_FIELDS = ("remarks", "equipment_used", "work_done", "plan_for_tomorrow", "blockers", "needs_from_office")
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
	if {"HR User", "HR Manager"}.intersection(frappe.get_roles(user)):  # they add people to the attendance
		return True
	if any(approvals.can_approve(part, user) for part in approvals.STATUS):
		return True
	return user in _team_users(report.project)


def _get(name: str, for_edit: bool = False):
	if not frappe.db.exists(REPORT, name):
		frappe.throw(_("Site report {0} not found").format(name), frappe.DoesNotExistError)
	report = frappe.get_doc(REPORT, name)
	if not can_access(report):
		frappe.throw(_("You are not on the site team of this project."), frappe.PermissionError)
	if for_edit and not (can_edit(report) or can_add_dpr(report) or (report.status == "Submitted" and approvals.editable_parts(report))):
		frappe.throw(_("This report is closed. Ask the project manager to correct it."), frappe.PermissionError)
	return report


def can_edit(report) -> bool:
	"""Fill in the report. Once it is sent only the approvers change it (approvals.editable_parts)."""
	if report.status == "Submitted":
		return False
	return _open_for_site(report)


def _open_for_site(report) -> bool:
	if _is_manager() or frappe.session.user == "Administrator":
		return True
	return in_edit_days(report)


def in_edit_days(report) -> bool:
	return getdate(add_days(report.report_date, EDIT_DAYS)) >= getdate(now_datetime())


def can_add_dpr(report) -> bool:
	"""Add another DPR to a report that was already sent; what was sent stays as it is."""
	return (
		report.status == "Submitted"
		and _open_for_site(report)
		and bool(frappe.db.exists("BOQ Item", {"project": report.project}))
	)


def sees_stock(user: str | None = None) -> bool:
	"""Site engineers count their stock and tell it; what the ERP has is only for the office and the approvers."""
	user = user or frappe.session.user
	if approvals.can_approve(approvals.WORK, user):
		return True
	employees = frappe.get_all("Employee", filters={"user_id": user}, pluck="name")
	site_engineer = "Site Engineer" in frappe.get_roles(user) or frappe.db.exists(
		"Project Team Member",
		{"parenttype": "Project", "employee": ["in", employees or [""]], "role": ["in", list(engine.ENGINEER_ROLES)]},
	)
	return not site_engineer


def _without_stock(values: dict) -> dict:
	for row in values["warehouse_items"]:
		row["available_qty"] = None
	for row in values["materials"]:
		row["system_stock"] = None
	for row in values["work_items"]:
		if "stock" in (row.get("dpr_note") or "").lower():
			row["dpr_note"] = _("The office checks the material of this line.")
	return values


def _payload(report) -> dict:
	values = _all_values(report)
	return values if sees_stock() else _without_stock(values)


def _all_values(report) -> dict:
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
				"boq_item": m.get("boq_item"),
				"project_site": m.get("project_site"),
				"activity": form_data.activity(m),
				"said": m.get("said") or "",
				"suggested": cint(m.get("suggested")),
				"stock_counted": cint(m.get("stock_counted")),
				"physical_stock": flt(m.get("physical_stock")),
				"system_stock": flt(m.get("system_stock")),
			}
			for m in report.materials
		],
		**warehouse_materials(report.project, report.report_date),
		**project_boq_work(report),
		**form_data.for_form(report),
		**approvals.for_form(report),
		"overheads": [
			{"category": o.category, "description": o.description, "amount": flt(o.amount)} for o in report.overheads
		],
		"photos": [
			{
				"image": p.image,
				"caption": p.caption,
				"file": files.get(p.image),
				"boq_item": p.get("boq_item"),
				"project_site": p.get("project_site"),
				"activity": form_data.activity(p),
			}
			for p in report.photos
		],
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
		"can_add_dpr": can_add_dpr(report),
		"dprs_per_day": MAX_DPRS_PER_DAY,
		"other_dprs": approvals.other_dprs(report),
	}


@frappe.whitelist()
def get_site_report(name: str) -> dict:
	return _payload(_get(name))


def _apply(report, data: dict, draft: bool = False) -> None:
	for field in NUMBER_FIELDS:
		if field in data:
			value = data.get(field)
			report.set(field, None if value in (None, "") else max(cint(value), 0))
	for field in TEXT_FIELDS:
		if field in data:
			report.set(field, (data.get(field) or "").strip())

	for field in form_data.TIME_FIELDS:
		if field in data:
			report.set(field, form_data.clean_time(data.get(field)))

	if "workers" in data:
		form_data.apply_workers(report, data.get("workers") or [])

	if "work_items" in data:
		_apply_work_items(report, data.get("work_items") or [], draft)
	lines = {form_data.line_key(row) for row in report.get("work_items") or []}

	def work_line(row) -> dict:
		"""The BOQ line a material or photo belongs to; empty when that line is not in the report."""
		key = form_data.line_key(row)
		return dict(zip(LINE_FIELDS, key, strict=True)) if key in lines else {}

	if "materials" in data:
		# ERP issues stay as they are; the site's own lines are replaced
		rows = [m.as_dict() for m in report.materials if m.source == "Issued in ERP"]
		for line in data.get("materials") or []:
			if line.get("source") == "Issued in ERP":
				continue
			material = _clean_material(line)
			if material:
				rows.append({**material, **work_line(line)})
		report.set("materials", [{k: r.get(k) for k in ("item_code", "item_name", "qty", "uom", "source", "stock_entry", "said", "suggested", "stock_counted", "physical_stock", *LINE_FIELDS)} for r in rows])
		form_data.set_system_stock(report)

	if "overheads" in data:
		rows = []
		for line in data.get("overheads") or []:
			category = line.get("category") if line.get("category") in OVERHEAD_CATEGORIES else "Other"
			if flt(line.get("amount")) <= 0 and not (line.get("description") or "").strip():
				continue
			rows.append({"category": category, "description": (line.get("description") or "").strip(), "amount": flt(line.get("amount"))})
		report.set("overheads", rows)

	if "photos" in data:
		report.set(
			"photos",
			[
				{"image": photo["image"], "caption": photo["caption"], **work_line(photo)}
				for photo in _clean_photos(report, data.get("photos") or [])
			],
		)


def _clean_material(line: dict) -> dict | None:
	name = (line.get("item_name") or "").strip()
	item_code = line.get("item_code") or None
	if item_code and not frappe.db.exists("Item", item_code):
		item_code = None
	if not (name or item_code) or flt(line.get("qty")) <= 0:
		return None
	if item_code and not name:
		name = frappe.db.get_value("Item", item_code, "item_name")
	uom = line.get("uom") or None
	if uom and not frappe.db.exists("UOM", uom):
		uom = None
	return {"item_code": item_code, "item_name": name, "qty": flt(line.get("qty")), "uom": uom, "source": "Reported by site", **_match(line, item_code), "stock_counted": int(bool(item_code and cint(line.get("stock_counted")))), "physical_stock": max(flt(line.get("physical_stock")), 0)}


def _match(line: dict, matched) -> dict:
	"""What the site wrote, and whether the bot chose the BOQ item or material itself (report by chat)."""
	return {"said": (line.get("said") or "").strip()[:200], "suggested": int(bool(matched and cint(line.get("suggested"))))}


def _clean_photos(report, photos: list) -> list[dict]:
	"""Only files uploaded to this report."""
	allowed = set(
		frappe.get_all("File", filters={"attached_to_doctype": REPORT, "attached_to_name": report.name}, pluck="file_url")
	)
	return [
		{"image": p.get("image"), "caption": (p.get("caption") or "").strip(), **{f: p.get(f) for f in LINE_FIELDS}}
		for p in photos
		if p.get("image") in allowed
	]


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


def _save_sent(report, data: dict) -> None:
	"""An approver's edit of a sent report: recorded, and carried to the draft DPRs and the other sites."""
	known = data.pop("known_lines", None)
	data = approvals.allowed_data(report, data)
	if known is not None and "work_items" in data:
		# The page sends all lines: one that was added after it was opened must not be lost
		if {_line_id(row) for row in report.work_items} - set(known):
			frappe.throw(_("Another DPR was added to this report. Reload the page to see it."))
	before, moved = approvals.snapshot(report), approvals.moves(report)
	approved = approvals.approved_lines(report)
	drafts = {row.dpr for row in report.work_items if row.dpr and not row.dpr_existing}
	if set(data) - {"answers"}:
		_apply(report, data, draft=True)
		approvals.check_approved_lines(report, approved)
	if data.get("answers"):
		_refresh_checks(report, data)
	report.save(ignore_permissions=True)
	approvals.record_edit(report, before)
	if "workers" in data:
		approvals.sync_moves(report, moved)
	if report.dpr_status == approvals.WAITING and set(data) & {"work_items", "materials", "remarks", "workers"}:
		approvals.sync_drafts(report, removed=drafts - {row.dpr for row in report.work_items})


@frappe.whitelist(methods=["POST"])
def save_site_report(name: str, data) -> dict:
	report, data = _get(name), _data(data)
	if report.status == "Submitted":
		_save_sent(report, data)
		if data.get("answers"):
			_after_save(report)
		if report.attendance_status == approvals.APPROVED and checkins.made(report):
			checkins.sync(report)
		return _payload(report)
	report = _get(name, for_edit=True)
	_apply(report, data, draft=True)
	report.save(ignore_permissions=True)
	return _payload(report)


@frappe.whitelist(methods=["POST"])
def submit_site_report(name: str, data=None) -> dict:
	"""Send for approval: lock the report for the engineer and make the draft DPRs."""
	if _get(name).status == "Submitted":
		return save_site_report(name, data)
	return _submit(name, data)


def send_from_chat(name: str, data: dict) -> dict:
	"""The same for a report taken by chat, where a day without a quantity has its reason in the remarks."""
	return _submit(name, data, quantity_needed=False)


def _submit(name: str, data, quantity_needed: bool = True) -> dict:
	report = _get(name, for_edit=True)
	data = _data(data)
	if data:
		_apply(report, data, draft=True)
	missing = form_data.missing_times(report)
	if report.labour_worked is None or report.labour_worked == "":
		missing.append(_("Labour worked"))
	if project_boq_work(report)["boq_items"]:
		if quantity_needed and not report.get("work_items"):
			missing.append(_("Today's quantity for a BOQ item"))
	elif not (report.work_done or "").strip():
		missing.append(_("Work done today"))
	missing += form_data.incomplete_lines(report)
	if missing:
		frappe.throw(_("Please fill: {0}").format(", ".join(missing)))

	now = now_datetime()
	report.update(
		{
			"status": "Submitted",
			"submitted_by": frappe.session.user,
			"submitted_at": now,
			"on_time": 1 if now <= engine.report_deadline(engine.get_settings(), report.report_date) else 0,
			"attendance_status": approvals.WAITING,
			"dpr_status": approvals.WAITING,
		}
	)
	_refresh_checks(report, data)
	report.save(ignore_permissions=True)
	approvals.sync_moves(report)
	approvals.sync_drafts(report)
	pending = report.flags.question_answers
	frappe.db.commit()
	report.flags.question_answers = pending
	_after_save(report)
	engine.acknowledge(report, True)
	approvals.notify(report)
	return _payload(report)


def _line_id(row) -> str:
	return "|".join(str(value or "") for value in form_data.line_key(row))


@frappe.whitelist(methods=["POST"])
def add_dpr(name: str, data) -> dict:
	"""Another DPR on a report that was already sent, also for a BOQ item and site it already has.

	Each of ``data.work_items`` may carry its own ``materials`` and ``photos``. The lines already sent and the
	attendance stay as they are; the DPR approver gets the new lines to approve.
	"""
	report = _get(name)
	if report.status != "Submitted":
		frappe.throw(_("This report is not sent yet. Add the work in the report itself."))
	if not can_add_dpr(report):
		frappe.throw(
			_("A DPR can be added up to {0} days after its date. Ask the project manager.").format(EDIT_DAYS),
			frappe.PermissionError,
		)
	present = [w.employee for w in form_data.labourers(report)]
	others = Counter((d.boq_item, d.project_site or None) for d in approvals.other_dprs(report))
	lines = []
	for line in _data(data).get("work_items") or []:
		key = (line.get("boq_item"), line.get("project_site") or None)
		number = approvals.next_activity(frappe._dict(work_items=[*report.work_items, *lines]), *key)
		if number == 1 and others[key]:
			number = 2  # the first one was entered in the ERP
		lines.append(frappe._dict({"workers": present, **line, "dpr": None, "activity": number}))
	rows = [frappe._dict(row) for row in _clean_lines(report, lines, draft=True)]
	if not rows:
		frappe.throw(_("Select the BOQ item and enter the quantity."))
	missing = form_data.incomplete_lines(frappe._dict(project=report.project, work_items=rows))
	if missing:
		frappe.throw(_("Please fill: {0}").format(", ".join(missing)))
	per_line = Counter((r.boq_item, r.project_site or None) for r in [*report.work_items, *rows])
	for row in rows:
		key = (row.boq_item, row.project_site or None)
		if per_line[key] + others[key] > MAX_DPRS_PER_DAY:
			_too_many(row.label)

	before = approvals.snapshot(report)
	by_key = {form_data.line_key(line): line for line in lines}
	for row in rows:
		line, place = by_key.get(form_data.line_key(row)) or {}, {f: row.get(f) for f in LINE_FIELDS}
		report.append("work_items", row)
		for material in filter(None, map(_clean_material, line.get("materials") or [])):
			report.append("materials", {**material, **place})
		for photo in _clean_photos(report, line.get("photos") or []):
			report.append("photos", {**photo, **place})
	report.work_done = _work_text(report)
	report.update({"dpr_status": approvals.WAITING, "dpr_approved_by": None, "dpr_approved_at": None})
	_refresh_checks(report, {})
	report.save(ignore_permissions=True)
	approvals.record_edit(report, before)
	approvals.sync_drafts(report)
	frappe.db.commit()
	engine.acknowledge_dpr(report, rows)
	approvals.notify(report, parts=(approvals.WORK,))
	report.reload()
	return _payload(report)


def _too_many(label: str) -> None:
	frappe.throw(
		_("{0} already has {1} DPRs for this site and day, which is the limit.").format(label, MAX_DPRS_PER_DAY),
		title=_("Daily Limit Reached"),
	)


def _for_approval(name: str, part: str, data):
	report = _get(name)
	if report.status != "Submitted":
		frappe.throw(_("The site engineer has not sent this report yet."))
	if part not in approvals.editable_parts(report):
		frappe.throw(_("You cannot approve this."), frappe.PermissionError)
	if _data(data):
		_save_sent(report, _data(data))
	return report


def _approve_attendance(name: str, data, create_checkins) -> tuple:
	report = _for_approval(name, approvals.ATTENDANCE, data)
	missing = form_data.missing_times(report)
	if missing:
		frappe.throw(_("Please fill: {0}").format(", ".join(missing)))
	if report.attendance_status != approvals.APPROVED or _data(data):
		approvals.set_approved(report, approvals.ATTENDANCE)
	# Check-ins made before follow every correction, asked for or not
	made = checkins.sync(report) if cint(create_checkins) or checkins.made(report) else None
	return report, made


@frappe.whitelist(methods=["POST"])
def approve_attendance(name: str, data=None, create_checkins=0) -> dict:
	report, made = _approve_attendance(name, data, create_checkins)
	return {**_payload(report), "checkin_result": made}


def _only_attendance_approvers() -> None:
	if not approvals.can_approve(approvals.ATTENDANCE):
		frappe.throw(_("Only the attendance approvers can open this."), frappe.PermissionError)


@frappe.whitelist()
def attendance_overview(date: str | None = None) -> dict:
	"""Everybody on every site that day, project by project (page /site-attendance)."""
	_only_attendance_approvers()
	return checkins.day_overview(date or now_datetime())


@frappe.whitelist(methods=["POST"])
def approve_site_attendance(name: str, create_checkins=0) -> dict:
	"""Approve one project from /site-attendance."""
	_only_attendance_approvers()
	report, made = _approve_attendance(name, None, create_checkins)
	return {"site": checkins.site_row(report), "checkin_result": made}


@frappe.whitelist(methods=["POST"])
def approve_dpr(name: str, data=None, matches_checked=0) -> dict:
	"""Submit the DPRs. A line the ERP refuses keeps its draft and the reason; the others go through.

	``matches_checked``: the approver has looked at the BOQ items and materials the bot chose by itself.
	"""
	report = _for_approval(name, approvals.WORK, data)
	suggested = approvals.suggestions(report)
	if suggested and not cint(matches_checked):
		frappe.throw(
			_("Please check what the bot matched by itself: {0}").format("; ".join(escape(s) for s in suggested))
		)
	for row in [*report.work_items, *report.materials]:
		if cint(row.get("suggested")):
			row.db_set("suggested", 0, update_modified=False)
	missing = form_data.incomplete_lines(report)
	if missing:
		frappe.throw(_("Please fill: {0}").format(", ".join(missing)))
	approvals.sync_drafts(report)
	if not report.work_items or approvals.submit_drafts(report):
		approvals.set_approved(report, approvals.WORK)
	return _payload(report)


@frappe.whitelist(methods=["POST"])
def upload_site_photo(name: str) -> dict:
	report = _get(name, for_edit=True)
	upload = frappe.request.files.get("file") if getattr(frappe, "request", None) else None
	if not upload:
		frappe.throw(_("No photo received"))
	filename = upload.filename or "photo.jpg"
	extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
	if extension not in FILE_TYPES:
		frappe.throw(_("Only photos and PDF files can be attached."))
	content = upload.stream.read()
	if len(content) > MAX_PHOTO_BYTES:
		frappe.throw(_("The file is larger than 10 MB."))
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
		fields=["name", "project", "report_date", "status", "engineer_users", "attendance_status", "dpr_status"],
		order_by="report_date desc, project asc",
	)
	parts = [part for part in approvals.STATUS if approvals.can_approve(part, user)]
	if parts:
		# Everything still waiting for this approver, however old
		rows += frappe.get_all(
			REPORT,
			filters={"report_date": ["<", since], "status": "Submitted"},
			or_filters={approvals.STATUS[part]: approvals.WAITING for part in parts},
			fields=["name", "project", "report_date", "status", "engineer_users", "attendance_status", "dpr_status"],
			order_by="report_date desc, project asc",
		)
	manager = _is_manager(user) or user == "Administrator"
	result = []
	for row in rows:
		waiting = [part for part in parts if row.get(approvals.STATUS[part]) == approvals.WAITING]
		if manager or waiting or user in (row.engineer_users or "").splitlines() or user in _team_users(row.project):
			result.append(
				{
					"name": row.name,
					"project_label": engine._project_label(row.project),
					"report_date_label": formatdate(row.report_date),
					"status": row.status,
					"waiting": waiting,
				}
			)
	return sorted(result, key=lambda r: not r["waiting"])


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
		fields=["name", "label", "description", "unit", "balance_qty", "parent_bill.bill_no as bill"],
		order_by="label asc, name asc",
	)
	return {
		"boq_items": [
			{
				"boq_item": row.name,
				"label": _boq_label(row),
				"bill": row.get("bill") or "",
				"unit": row.unit or "",
				"balance_qty": flt(row.balance_qty),
				"qty": saved.get(row.name) or None,
			}
			for row in rows
		],
		"work_items": [
			{
				"boq_item": row.boq_item,
				"label": row.label,
				"qty": flt(row.qty),
				"unit": row.unit,
				"project_site": row.get("project_site"),
				"activity": form_data.activity(row),
				"workers": (row.get("workers") or "").splitlines(),
				"people_said": cint(row.get("people_said")),
				"subcontractors": cint(row.get("subcontractors")),
				"dpr": row.get("dpr"),
				"dpr_existing": cint(row.get("dpr_existing")),
				"dpr_note": row.get("dpr_note") or "",
				"said": row.get("said") or "",
				"suggested": cint(row.get("suggested")),
				"approved": bool(row.get("dpr") and frappe.db.get_value(approvals.DPR, row.dpr, "docstatus") == 1),
			}
			for row in (report.get("work_items") or [])
		],
	}


def _boq_label(row) -> str:
	label = (row.label or "").strip()
	if label:
		return label
	return frappe.utils.strip_html(row.description or "").strip() or row.name


def _apply_work_items(report, lines: list, draft: bool = False) -> None:
	had_lines = bool(report.get("work_items"))
	report.set("work_items", _clean_lines(report, lines, draft))
	if report.get("work_items"):
		report.work_done = _work_text(report)
	elif had_lines:
		report.work_done = ""


def _work_text(report) -> str:
	rows = report.get("work_items") or []
	sites = form_data.site_names(report.project) if any(row.get("project_site") for row in rows) else {}
	return "\n".join(
		f"{row.get('label')}: {flt(row.get('qty'))} {row.get('unit') or ''}".strip()
		+ (f" ({sites[row.get('project_site')]})" if row.get("project_site") in sites else "")
		for row in rows
		if flt(row.get("qty"))
	)


def _clean_lines(report, lines: list, draft: bool = False) -> list[dict]:
	"""``draft`` keeps lines whose quantity is not entered yet."""
	allowed = {
		row.name: row
		for row in frappe.get_all(
			"BOQ Item",
			filters={"project": report.project},
			fields=["name", "label", "description", "unit"],
		)
	}
	sites = form_data.site_names(report.project) if any(line.get("project_site") for line in lines) else {}
	present = {w.employee for w in form_data.labourers(report)}
	outside = cint(report.get("subcontractor_workers"))
	old = {row.dpr: row for row in report.get("work_items") or [] if row.get("dpr")}
	saved, seen, per_day = [], set(), Counter()
	for line in lines:
		boq_item = line.get("boq_item")
		qty = flt(line.get("qty"))
		item = allowed.get(boq_item)
		if not item or (qty <= 0 and not draft):
			continue
		site = line.get("project_site") if line.get("project_site") in sites else None
		label = _boq_label(item)
		number = form_data.activity(line)
		if (boq_item, site, number) in seen:
			frappe.throw(_("{0} is entered twice for the same site. Put it in one line.").format(label))
		seen.add((boq_item, site, number))
		per_day[(boq_item, site)] += 1
		if per_day[(boq_item, site)] > MAX_DPRS_PER_DAY:
			_too_many(label)
		draft_row = old.get(line.get("dpr"))
		if draft_row and draft_row.boq_item != boq_item:
			draft_row = None
		workers = [e for e in dict.fromkeys(line.get("workers") or []) if e in present]
		saved.append(
			{
				"boq_item": boq_item,
				"label": label[:140],
				"qty": max(qty, 0),
				"unit": item.unit or "",
				"project_site": site,
				"activity": number,
				"workers": "\n".join(workers),
				"worker_count": len(workers),
				# The site's own number, when it did not name the people
				"people_said": max(cint(line.get("people_said")), 0),
				# Everybody unless the line says how many
				"subcontractors": outside if line.get("subcontractors") is None else min(max(cint(line.get("subcontractors")), 0), outside),
				"dpr": draft_row.dpr if draft_row else None,
				"dpr_existing": draft_row.dpr_existing if draft_row else 0,
				"dpr_note": draft_row.dpr_note if draft_row else None,
				**_match(line, boq_item),
			}
		)
	return saved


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


@frappe.whitelist()
def search_workers(name: str, txt: str = "") -> list[dict]:
	"""Employees who are not on the roster, for those who may add them. Without ``txt``: all of them."""
	report = _get(name, for_edit=True)
	if not form_data.can_add_people():
		frappe.throw(
			_("Only HR or the project manager can add somebody who is not on the roster."), frappe.PermissionError
		)
	words = (txt or "").lower().split()
	return [
		p for p in form_data.extra_people(report) if all(w in f"{p['employee']} {p['employee_name']}".lower() for w in words)
	]


@frappe.whitelist(methods=["POST"])
def add_site(name: str, site_name: str) -> dict:
	"""A new Project Site, for a place that is not in the list yet (as in Bulk DPR Entry)."""
	from construction_management.construction_management.page.bulk_dpr_entry.bulk_dpr_entry import (
		create_quick_project_site,
	)

	from construction_management.dpr_bot.conversation import plain_place

	report = _get(name, for_edit=True)
	site_name = " ".join((site_name or "").split())[:140]
	if not plain_place(site_name):
		frappe.throw(_("Please write the villa number or the area name of the new site."))
	for site, label in form_data.site_names(report.project).items():  # "V-71" and "Villa no. 71" are one place
		if plain_place(label) == plain_place(site_name):
			return {"name": site, "label": label, "created": False}
	site = create_quick_project_site(report.project, site_name)
	return {"name": site["name"], "label": site["site_name"], "created": True}
