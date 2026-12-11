# Copyright (c) 2026, Artem Healthtech and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import (
	add_days,
	cint,
	flt,
	get_first_day,
	getdate,
)

from artem_erp.auto_email.attendance_penalty_email import send_attendance_penalty_email
from artem_erp.doc_events.attendance import (
	is_within_early_exit_window,
	is_within_late_arrival_window,
)


def classify_attendance_leave_coverage(att):
	"""
	Classify leave or attendance request coverage for the attendance record in priority order:
	1. Full-Day Leave (Approved, docstatus = 1)
	2. Attendance Request (Approved, docstatus = 1)
	3. Partial Day Leave (Approved, docstatus = 1)
	4. Half-Day Leave (Approved, docstatus = 1)
	5. No Leave

	Returns dict:
	{
	    "type": "Full-Day Leave" | "Attendance Request" | "Partial Day Leave" | "Half-Day Leave" | "No Leave",
	    "partial_day_type": "Late Arrival" | "Early Exit" | None,
	    "partial_day_duration": int,
	    "leave_application": str | None,
	    "leave_type": str | None,
	    "attendance_request": str | None,
	    "reason": str | None,
	    "half_day": int | bool,
	    "half_day_date": str | None,
	}
	"""
	# Check Leave Application covering attendance_date (docstatus = 1, status = Approved)
	leave_filters = {
		"employee": att.employee,
		"docstatus": 1,
		"status": "Approved",
		"from_date": ["<=", att.attendance_date],
		"to_date": [">=", att.attendance_date],
	}
	leave_apps = frappe.get_all(
		"Leave Application",
		filters=leave_filters,
		fields=[
			"name",
			"leave_type",
			"docstatus",
			"status",
			"half_day",
			"half_day_date",
			"total_leave_days",
			"custom_is_partial_day_leave",
			"custom_partial_day_type",
			"custom_partial_day_duration",
		],
		order_by="creation desc",
	)

	# Priority 1: Check Full-Day Leave
	for la in leave_apps:
		if cint(la.custom_is_partial_day_leave):
			continue
		if (
			cint(la.half_day)
			or flt(la.total_leave_days) == 0.5
			or (la.half_day_date and getdate(la.half_day_date) == getdate(att.attendance_date))
		):
			continue
		return {
			"type": "Full-Day Leave",
			"partial_day_type": None,
			"partial_day_duration": 0,
			"leave_application": la.name,
			"leave_type": la.leave_type,
		}

	if att.get("status") == "On Leave":
		return {
			"type": "Full-Day Leave",
			"partial_day_type": None,
			"partial_day_duration": 0,
			"leave_application": att.get("leave_application"),
			"leave_type": att.get("leave_type"),
		}

	# Priority 2: Check Approved Attendance Request (docstatus = 1)
	att_req = None
	if att.get("attendance_request"):
		att_req = frappe.db.get_value(
			"Attendance Request",
			{"name": att.get("attendance_request"), "docstatus": 1},
			["name", "reason", "half_day", "half_day_date"],
			as_dict=True,
		)
	if not att_req:
		att_req = frappe.db.get_value(
			"Attendance Request",
			{
				"employee": att.employee,
				"docstatus": 1,
				"from_date": ["<=", att.attendance_date],
				"to_date": [">=", att.attendance_date],
			},
			["name", "reason", "half_day", "half_day_date"],
			as_dict=True,
		)

	if att_req:
		return {
			"type": "Attendance Request",
			"partial_day_type": None,
			"partial_day_duration": 0,
			"leave_application": None,
			"attendance_request": att_req.name,
			"reason": att_req.reason,
			"half_day": att_req.half_day,
			"half_day_date": att_req.half_day_date,
		}

	# Priority 3: Check Approved Partial Day Leave
	if att.get("custom_is_partial_day") and att.get("custom_partial_day_duration"):
		return {
			"type": "Partial Day Leave",
			"partial_day_type": att.get("custom_partial_day_type"),
			"partial_day_duration": cint(att.get("custom_partial_day_duration")),
			"leave_application": att.get("leave_application"),
			"leave_type": att.get("leave_type"),
		}

	for la in leave_apps:
		if cint(la.custom_is_partial_day_leave):
			return {
				"type": "Partial Day Leave",
				"partial_day_type": la.custom_partial_day_type,
				"partial_day_duration": cint(la.custom_partial_day_duration),
				"leave_application": la.name,
				"leave_type": la.leave_type,
			}

	# Priority 4: Check Approved Half-Day Leave
	for la in leave_apps:
		if (
			cint(la.half_day)
			or flt(la.total_leave_days) == 0.5
			or (la.half_day_date and getdate(la.half_day_date) == getdate(att.attendance_date))
		):
			return {
				"type": "Half-Day Leave",
				"partial_day_type": None,
				"partial_day_duration": 0,
				"leave_application": la.name,
				"leave_type": la.leave_type,
			}

	return {
		"type": "No Leave",
		"partial_day_type": None,
		"partial_day_duration": 0,
		"leave_application": None,
	}


def has_leave_or_attendance_request(att):
	"""
	Backward-compatible helper.
	Returns True for Full-Day Leave and Attendance Request where penalties are skipped entirely.
	"""
	classification = classify_attendance_leave_coverage(att)
	return classification["type"] in ("Full-Day Leave", "Attendance Request")


def get_attendance_shift(att):
	"""
	Get the shift name for the attendance record, checking in order:
	1. Attendance.shift field
	2. Active Shift Assignment for the employee on that date
	3. Employee.default_shift
	"""
	shift_name = att.get("shift")
	if shift_name:
		return shift_name

	emp_id = att.get("employee")
	if not emp_id:
		return None

	att_date = att.get("attendance_date")
	if att_date:
		assignments = frappe.get_all(
			"Shift Assignment",
			filters={
				"employee": emp_id,
				"start_date": ["<=", getdate(att_date)],
				"docstatus": 1,
				"status": "Active",
			},
			fields=["shift_type", "end_date"],
			order_by="start_date desc",
		)
		for sa in assignments:
			if sa.end_date and getdate(sa.end_date) < getdate(att_date):
				continue
			return sa.shift_type

	if not att_date:
		shift_type = frappe.db.get_value(
			"Shift Assignment",
			{"employee": emp_id, "status": "Active", "docstatus": 1},
			"shift_type",
		)
		if shift_type:
			return shift_type

	return frappe.db.get_value("Employee", emp_id, "default_shift")


def is_working_hours_completed(att, partial_day_duration=0):
	"""
	Check if employee completed the required minimum daily working hours.
	If partial_day_duration > 0, working hours thresholds are reduced by the approved allowance.
	"""
	working_hours = flt(att.working_hours)
	if working_hours <= 0:
		return False

	allowance_hours = flt(partial_day_duration) / 60.0

	# If shift has thresholds, check actual working_hours against adjusted thresholds
	shift_name = get_attendance_shift(att)
	if shift_name and frappe.db.exists("Shift Type", shift_name):
		shift_doc = frappe.get_cached_doc("Shift Type", shift_name)
		threshold_half_day = flt(shift_doc.working_hours_threshold_for_half_day)
		threshold_absent = flt(shift_doc.working_hours_threshold_for_absent)

		if threshold_absent:
			threshold_absent = max(0.0, threshold_absent - allowance_hours)
		if threshold_half_day:
			threshold_half_day = max(0.0, threshold_half_day - allowance_hours)

		if threshold_absent and working_hours < threshold_absent:
			return False
		if threshold_half_day and working_hours < threshold_half_day:
			return False

		# If shift thresholds are defined and met
		if threshold_half_day > 0 or threshold_absent > 0:
			return True

	# If attendance record has custom adjusted required hours
	if partial_day_duration and att.get("custom_adjusted_required_hours"):
		adj_required = flt(att.get("custom_adjusted_required_hours"))
		if adj_required > 0 and working_hours < adj_required:
			return False

	if att.status == "Present":
		return True

	# If status is Half Day or Absent without partial day and without custom_penalty
	if (
		att.status in ("Half Day", "Absent")
		and not partial_day_duration
		and not cint(att.get("custom_penalty"))
	):
		return False

	return working_hours > 0


def determine_penalty_status(att, partial_day_duration=0):
	"""
	Determine whether attendance should be marked as Half Day or Absent based on actual working hours.
	Applies partial day allowance to thresholds if provided.
	"""
	if isinstance(att, str):
		att = frappe.get_doc("Attendance", att)

	working_hours = flt(att.working_hours)
	allowance_hours = flt(partial_day_duration) / 60.0

	shift_name = get_attendance_shift(att)
	if shift_name and frappe.db.exists("Shift Type", shift_name):
		shift_doc = frappe.get_cached_doc("Shift Type", shift_name)
		threshold_absent = flt(shift_doc.working_hours_threshold_for_absent)
		threshold_half_day = flt(shift_doc.working_hours_threshold_for_half_day)

		if threshold_absent:
			threshold_absent = max(0.0, threshold_absent - allowance_hours)
		if threshold_half_day:
			threshold_half_day = max(0.0, threshold_half_day - allowance_hours)

		if threshold_absent and working_hours < threshold_absent:
			return "Absent"
		if not threshold_absent and threshold_half_day and working_hours < (threshold_half_day / 2.0):
			return "Absent"
		return "Half Day"

	standard_hours = flt(getattr(att, "standard_working_hours", 0) or 0)
	if standard_hours:
		adjusted_standard = max(0.0, standard_hours - allowance_hours)
		if working_hours < (adjusted_standard / 2.0):
			return "Absent"
		return "Half Day"

	if working_hours > 0:
		return "Half Day"
	return "Absent"


def is_half_day_leave_hours_completed(att):
	"""
	Requirement 18: If an employee takes Half Day Leave, check whether they completed
	the minimum required working hours for the working portion of the day.
	Check working_hours_threshold_for_absent in shift (e.g. 5.0 hours).
	If actual working hours are less than working_hours_threshold_for_absent, return False
	(so that attendance penalty is applied and marked as Absent).
	Returns True if completed, False if incomplete.
	"""
	working_hours = flt(att.working_hours)
	if working_hours <= 0:
		return False

	shift_name = get_attendance_shift(att)
	if shift_name and frappe.db.exists("Shift Type", shift_name):
		shift_doc = frappe.get_cached_doc("Shift Type", shift_name)
		threshold_absent = flt(shift_doc.working_hours_threshold_for_absent)
		if threshold_absent > 0:
			# Employee on half day leave must complete at least working_hours_threshold_for_absent
			return working_hours >= threshold_absent

	standard_hours = flt(getattr(att, "standard_working_hours", 0) or 0)
	if standard_hours > 0:
		return working_hours >= (standard_hours / 2.0)

	return working_hours >= 5.0


def is_late_arrival_covered(att, partial_day_type, partial_day_duration):
	"""
	Check if late entry is covered by an approved Late Arrival Partial Day allowance.
	"""
	if partial_day_type != "Late Arrival" or partial_day_duration <= 0:
		return False

	shift_name = get_attendance_shift(att)
	if not shift_name:
		return True

	try:
		shift_doc = frappe.get_cached_doc("Shift Type", shift_name)
		shift_start = shift_doc.start_time
		late_threshold = cint(getattr(shift_doc, "late_entry_grace_period", 0))
		return is_within_late_arrival_window(
			att.get("in_time"), shift_start, partial_day_duration, late_threshold
		)
	except Exception:
		return True


def is_early_exit_covered(att, partial_day_type, partial_day_duration):
	"""
	Check if early exit is covered by an approved Early Exit Partial Day allowance.
	"""
	if partial_day_type != "Early Exit" or partial_day_duration <= 0:
		return False

	shift_name = get_attendance_shift(att)
	if not shift_name:
		return True

	try:
		shift_doc = frappe.get_cached_doc("Shift Type", shift_name)
		shift_end = shift_doc.end_time
		return is_within_early_exit_window(att.get("out_time"), shift_end, partial_day_duration, 0)
	except Exception:
		return True


def get_prior_allowed_late_entries_in_month(employee, start_of_month, up_to_date=None, exclude_names=None):
	"""
	Count allowed late entries without penalty in the same calendar month for this employee.
	Only counts late entries where the employee completed minimum required working hours.
	Excludes late entries that were covered by an approved Partial Day Late Arrival.
	"""
	filters = {
		"employee": employee,
		"docstatus": ["<", 2],
		"late_entry": 1,
		"custom_penalty": 0,
		"attendance_date": [">=", start_of_month],
	}
	if up_to_date:
		filters["attendance_date"] = ["between", [start_of_month, up_to_date]]

	records = frappe.get_all(
		"Attendance",
		filters=filters,
		fields=[
			"name",
			"employee",
			"company",
			"attendance_date",
			"status",
			"working_hours",
			"shift",
			"late_entry",
			"in_time",
			"out_time",
			"leave_type",
			"leave_application",
			"attendance_request",
			"custom_is_partial_day",
			"custom_partial_day_type",
			"custom_partial_day_duration",
		],
	)

	exclude_set = set(exclude_names or [])
	count = 0
	for r in records:
		if r.name in exclude_set:
			continue

		coverage = classify_attendance_leave_coverage(r)
		if coverage["type"] in ("Full-Day Leave", "Attendance Request"):
			continue

		# If late entry was covered by approved Partial Day Late Arrival, do not count
		if coverage["type"] == "Partial Day Leave":
			if is_late_arrival_covered(r, coverage["partial_day_type"], coverage["partial_day_duration"]):
				continue

		if is_working_hours_completed(r, partial_day_duration=coverage["partial_day_duration"]):
			count += 1

	return count


def _resolve_date_window(from_date=None, up_to_date=None, lookback_days=30):
	"""
	Resolve (start_date, cutoff_date) for attendance penalty processing.
	Defaults to the last `lookback_days` days up to today (or `up_to_date`).
	"""
	cutoff_date = getdate(up_to_date) if up_to_date else getdate()
	start_date = getdate(from_date) if from_date else add_days(cutoff_date, -lookback_days)
	return start_date, cutoff_date


def get_eligible_attendance_records(up_to_date=None, from_date=None, **kwargs):
	"""
	Fetch Attendance records eligible for penalty processing:
	- Attendance records in the last 30 days up to today/cutoff_date (defaults to 30 days before cutoff_date through cutoff_date)
	- Docstatus is active (docstatus < 2)
	- Candidate for penalty or re-evaluation: status is Half Day/Absent, late_entry is enabled,
	  custom_is_partial_day is enabled, or custom_penalty is already enabled (to remove if ineligible).
	"""
	if not frappe.get_meta("Attendance").has_field("custom_penalty"):
		return []

	start_date, cutoff_date = _resolve_date_window(from_date=from_date, up_to_date=up_to_date)

	filters = {
		"docstatus": ["<", 2],
		"attendance_date": ["between", [start_date, cutoff_date]],
	}

	or_filters = [
		{"status": ["in", ["Half Day", "Absent"]]},
		{"late_entry": 1},
		{"early_exit": 1},
		{"custom_penalty": 1},
	]

	if frappe.get_meta("Attendance").has_field("custom_is_partial_day"):
		or_filters.append({"custom_is_partial_day": 1})

	return frappe.get_all(
		"Attendance",
		filters=filters,
		or_filters=or_filters,
		fields=[
			"name",
			"employee",
			"company",
			"attendance_date",
			"status",
			"working_hours",
			"shift",
			"late_entry",
			"early_exit",
			"in_time",
			"out_time",
			"leave_type",
			"leave_application",
			"attendance_request",
			"custom_is_partial_day",
			"custom_partial_day_type",
			"custom_partial_day_duration",
			"custom_adjusted_required_hours",
			"custom_penalty",
			"creation",
		],
		order_by="attendance_date asc, creation asc",
	)


def get_company_penalty_config_map(settings=None) -> dict[str, dict[str, int]]:
	"""Return a mapping of company -> penalty configuration from Artem Setting."""
	if settings is None:
		if not frappe.db.exists("DocType", "Artem Setting"):
			return {}
		settings = frappe.get_cached_doc("Artem Setting")

	config_map = {}
	for row in settings.get("company_wise_penalty_configuration") or []:
		company = row.get("company") if isinstance(row, dict) else getattr(row, "company", None)
		if not company:
			continue
		apply_att = (
			row.get("apply_attendance_penalty")
			if isinstance(row, dict)
			else getattr(row, "apply_attendance_penalty", 0)
		)
		apply_late = (
			row.get("apply_late_entry_penalty")
			if isinstance(row, dict)
			else getattr(row, "apply_late_entry_penalty", 0)
		)
		allowed_late = (
			row.get("allowed_late_entries_per_month")
			if isinstance(row, dict)
			else getattr(row, "allowed_late_entries_per_month", 0)
		)
		config_map[company] = {
			"apply_attendance_penalty": cint(apply_att),
			"apply_late_entry_penalty": cint(apply_late),
			"allowed_late_entries_per_month": max(0, cint(allowed_late)),
		}
	return config_map


def get_company_penalty_config_for_employee(
	employee: str | None, company: str | None = None, config_map: dict | None = None
) -> dict[str, int]:
	"""Return penalty configuration for the employee's assigned Company."""
	default_cfg = {
		"apply_attendance_penalty": 0,
		"apply_late_entry_penalty": 0,
		"allowed_late_entries_per_month": 0,
	}
	emp_company = frappe.db.get_value("Employee", employee, "company") if employee else None
	emp_company = emp_company or company
	if not emp_company:
		return default_cfg

	if config_map is None:
		config_map = get_company_penalty_config_map()

	return config_map.get(emp_company, default_cfg)


def add_attendance_penalty_comment(attendance_name: str, reason: str):
	"""Add a comment explaining why the attendance penalty was applied."""
	frappe.get_doc(
		{
			"doctype": "Comment",
			"comment_type": "Comment",
			"reference_doctype": "Attendance",
			"reference_name": attendance_name,
			"content": reason,
		}
	).insert(ignore_permissions=True)


def process_attendance_penalties(up_to_date=None, from_date=None, **kwargs):
	"""
	Daily scheduler job to process attendance penalties according to Priority Order:
	1. Full-Day Leave: Skip normal penalty processing.
	2. Attendance Request: Follow existing Attendance Request rules (skip).
	3. Partial Day Leave: Apply Partial Day allowance, adjust working hours, exempt covered Late/Early,
	   and penalize if adjusted working hours not completed.
	4. Half-Day Leave: Check working hours for working portion; if incomplete -> Absent + Penalty.
	5. No Leave: Standard penalty processing (working hours check + late entry allowance).
	"""
	if not frappe.get_meta("Attendance").has_field("custom_penalty"):
		frappe.log_error(
			"Attendance penalty processing skipped: custom_penalty field not found on Attendance DocType."
		)
		return []

	config_map = get_company_penalty_config_map()

	# If neither penalty is enabled for any configured company, exit early
	if not any(
		cfg["apply_attendance_penalty"] or cfg["apply_late_entry_penalty"] for cfg in config_map.values()
	):
		return []

	processed_records = []

	# Clean up any cancelled Attendance records (docstatus = 2) that still have custom_penalty = 1
	start_date, cutoff_date = _resolve_date_window(from_date=from_date, up_to_date=up_to_date)
	cancelled_penalized = frappe.get_all(
		"Attendance",
		filters={
			"docstatus": 2,
			"custom_penalty": 1,
			"attendance_date": ["between", [start_date, cutoff_date]],
		},
		pluck="name",
	)
	if cancelled_penalized:
		Attendance = frappe.qb.DocType("Attendance")
		(
			frappe.qb.update(Attendance)
			.set(Attendance.custom_penalty, 0)
			.where(Attendance.name.isin(cancelled_penalized))
		).run()
		processed_records.extend(cancelled_penalized)

	eligible_records = get_eligible_attendance_records(up_to_date=up_to_date, from_date=from_date)
	if not eligible_records:
		if processed_records:
			frappe.db.commit()  # nosemgrep
		return processed_records

	# Sort records by employee, attendance_date, creation to process chronologically per employee
	eligible_records.sort(key=lambda r: (r.employee, getdate(r.attendance_date), r.creation))

	employees = list({r.employee for r in eligible_records if r.employee})
	employee_company_map = {}
	if employees:
		employee_company_map = dict(
			frappe.get_all(
				"Employee",
				filters={"name": ["in", employees]},
				fields=["name", "company"],
				as_list=True,
			)
		)

	batch_names = [r.name for r in eligible_records]
	month_allowed_late_counts = {}

	for att in eligible_records:
		emp_company = employee_company_map.get(att.employee) or att.get("company")
		company_cfg = config_map.get(emp_company) or {}
		apply_attendance_penalty = cint(company_cfg.get("apply_attendance_penalty"))
		apply_late_entry_penalty = cint(company_cfg.get("apply_late_entry_penalty"))
		allowed_late_entries_per_month = max(0, cint(company_cfg.get("allowed_late_entries_per_month")))

		current_penalty = cint(getattr(att, "custom_penalty", 0))
		coverage = classify_attendance_leave_coverage(att)
		cov_type = coverage["type"]

		# ---------------------------------------------------------
		# Priority 1: Full-Day Leave
		# ---------------------------------------------------------
		if cov_type == "Full-Day Leave":
			update_values = {}
			if current_penalty:
				update_values["custom_penalty"] = 0
			if att.status != "On Leave":
				update_values["status"] = "On Leave"
			if (
				coverage.get("leave_application")
				and att.get("leave_application") != coverage["leave_application"]
			):
				update_values["leave_application"] = coverage["leave_application"]
			if coverage.get("leave_type") and att.get("leave_type") != coverage["leave_type"]:
				update_values["leave_type"] = coverage["leave_type"]
			if cint(att.get("late_entry")):
				update_values["late_entry"] = 0
			if cint(att.get("early_exit")):
				update_values["early_exit"] = 0

			if update_values:
				frappe.db.set_value("Attendance", att.name, update_values)
				add_attendance_penalty_comment(
					att.name,
					_("Attendance updated: Covered by approved Full-Day Leave ({0}).").format(
						coverage.get("leave_type") or ""
					),
				)
				processed_records.append(att.name)
			continue

		# ---------------------------------------------------------
		# Priority 2: Attendance Request
		# ---------------------------------------------------------
		if cov_type == "Attendance Request":
			req_status = "Present"
			if coverage.get("half_day") and (
				not coverage.get("half_day_date")
				or getdate(coverage["half_day_date"]) == getdate(att.attendance_date)
			):
				req_status = "Half Day"
			elif coverage.get("reason") == "Work From Home":
				req_status = "Work From Home"

			update_values = {}
			if current_penalty:
				update_values["custom_penalty"] = 0
			if att.status != req_status:
				update_values["status"] = req_status
			if (
				coverage.get("attendance_request")
				and att.get("attendance_request") != coverage["attendance_request"]
			):
				update_values["attendance_request"] = coverage["attendance_request"]
			if req_status in ("Work From Home", "Present"):
				if cint(att.get("late_entry")):
					update_values["late_entry"] = 0
				if cint(att.get("early_exit")):
					update_values["early_exit"] = 0

			if update_values:
				frappe.db.set_value("Attendance", att.name, update_values)
				add_attendance_penalty_comment(
					att.name,
					_("Attendance updated: Covered by approved Attendance Request ({0}).").format(
						coverage.get("reason") or req_status
					),
				)
				processed_records.append(att.name)
			continue

		# ---------------------------------------------------------
		# Priority 4: Half-Day Leave
		# Requirement 18: If Half Day Leave exists but employee did NOT
		# complete minimum required working hours: Attendance -> Absent + Penalty
		# ---------------------------------------------------------
		if cov_type == "Half-Day Leave":
			update_leave = {}
			if (
				coverage.get("leave_application")
				and att.get("leave_application") != coverage["leave_application"]
			):
				update_leave["leave_application"] = coverage["leave_application"]
			if coverage.get("leave_type") and att.get("leave_type") != coverage["leave_type"]:
				update_leave["leave_type"] = coverage["leave_type"]
			if update_leave:
				frappe.db.set_value("Attendance", att.name, update_leave)

			if not is_half_day_leave_hours_completed(att):
				if apply_attendance_penalty and not current_penalty:
					penalty_status = "Absent"
					frappe.db.set_value(
						"Attendance",
						att.name,
						{"custom_penalty": 1, "status": penalty_status},
					)
					comment_text = _(
						"Attendance penalty applied: Working hours not completed for Half Day Leave; marked as Absent."
					)
					add_attendance_penalty_comment(
						att.name,
						comment_text,
					)
					try:
						send_attendance_penalty_email(att, reason=comment_text, penalty_status=penalty_status)
					except Exception:
						pass
					processed_records.append(att.name)
			else:
				if current_penalty:
					update_values = {"custom_penalty": 0}
					if att.status == "Absent":
						update_values["status"] = "Half Day"
					frappe.db.set_value("Attendance", att.name, update_values)
					add_attendance_penalty_comment(
						att.name,
						_("Attendance penalty removed: Working hours completed for Half Day Leave."),
					)
					processed_records.append(att.name)
			continue

		# ---------------------------------------------------------
		# Priority 3: Partial Day Leave
		# ---------------------------------------------------------
		if cov_type == "Partial Day Leave":
			partial_duration = coverage["partial_day_duration"]
			partial_type = coverage["partial_day_type"]

			wh_completed = is_working_hours_completed(att, partial_day_duration=partial_duration)

			if not wh_completed:
				if apply_attendance_penalty and not current_penalty:
					penalty_status = determine_penalty_status(att, partial_day_duration=partial_duration)
					penalty_values = {"custom_penalty": 1, "status": penalty_status}
					if penalty_status == "Half Day":
						penalty_values["half_day_status"] = "Absent"
					frappe.db.set_value(
						"Attendance",
						att.name,
						penalty_values,
					)
					comment_text = _(
						"Attendance penalty applied: Adjusted working hours not completed after Partial Day Leave ({0} mins); marked as {1}."
					).format(partial_duration, penalty_status)
					add_attendance_penalty_comment(
						att.name,
						comment_text,
					)
					try:
						send_attendance_penalty_email(att, reason=comment_text, penalty_status=penalty_status)
					except Exception:
						pass
					processed_records.append(att.name)
			else:
				# Working hours met with Partial Day adjustment
				is_penalized_for_late = False
				if cint(att.late_entry) and apply_late_entry_penalty:
					# Check if Late Arrival is covered by Partial Day
					if is_late_arrival_covered(att, partial_type, partial_duration):
						# Covered: do not penalize
						pass
					else:
						# Excess delay beyond Partial Day allowance: apply normal late entry rules
						month_start = get_first_day(att.attendance_date)
						month_key = (att.employee, month_start)

						if month_key not in month_allowed_late_counts:
							month_allowed_late_counts[month_key] = get_prior_allowed_late_entries_in_month(
								att.employee,
								month_start,
								up_to_date=att.attendance_date,
								exclude_names=batch_names,
							)

						if month_allowed_late_counts[month_key] < allowed_late_entries_per_month:
							month_allowed_late_counts[month_key] += 1
						else:
							is_penalized_for_late = True
							if not current_penalty:
								penalty_status = determine_penalty_status(
									att, partial_day_duration=partial_duration
								)
								penalty_values = {"custom_penalty": 1, "status": penalty_status}
								if penalty_status == "Half Day":
									penalty_values["half_day_status"] = "Absent"
								frappe.db.set_value(
									"Attendance",
									att.name,
									penalty_values,
								)
								comment_text = _(
									"Attendance penalty applied: Late entry exceeded Partial Day allowance and monthly allowed limit of {0}; marked as {1}."
								).format(allowed_late_entries_per_month, penalty_status)
								add_attendance_penalty_comment(
									att.name,
									comment_text,
								)
								try:
									send_attendance_penalty_email(
										att, reason=comment_text, penalty_status=penalty_status
									)
								except Exception:
									pass
								processed_records.append(att.name)

				if not is_penalized_for_late and current_penalty:
					update_values = {"custom_penalty": 0}
					if att.status in ("Absent", "Half Day") and not coverage.get("leave_application"):
						update_values["status"] = "Present"
						update_values["half_day_status"] = None
					frappe.db.set_value("Attendance", att.name, update_values)
					add_attendance_penalty_comment(
						att.name,
						_("Attendance penalty removed: Working hours completed after Partial Day Leave."),
					)
					processed_records.append(att.name)
			continue

		# ---------------------------------------------------------
		# Priority 5: No Leave (Standard Attendance Penalty Rules)
		# ---------------------------------------------------------
		wh_completed = is_working_hours_completed(att)

		if not wh_completed:
			if apply_attendance_penalty and not current_penalty:
				penalty_status = (
					att.status if att.status in ("Half Day", "Absent") else determine_penalty_status(att)
				)
				penalty_values = {"custom_penalty": 1, "status": penalty_status}
				if penalty_status == "Half Day":
					penalty_values["half_day_status"] = "Absent"
				frappe.db.set_value(
					"Attendance",
					att.name,
					penalty_values,
				)
				if flt(att.working_hours) <= 0:
					comment_text = _(
						"Attendance penalty applied: No Punch records or missing punch-in/ punch-out; 0 working hours; marked as {0}."
					).format(penalty_status)
				else:
					comment_text = _(
						"Attendance penalty applied: Minimum required working hours not completed (you have worked {0} hrs); marked as {1}."
					).format(flt(att.working_hours), penalty_status)
				add_attendance_penalty_comment(att.name, comment_text)
				try:
					send_attendance_penalty_email(att, reason=comment_text, penalty_status=penalty_status)
				except Exception:
					pass
				processed_records.append(att.name)
		else:
			is_penalized_for_late = False
			if cint(att.late_entry) and apply_late_entry_penalty:
				month_start = get_first_day(att.attendance_date)
				month_key = (att.employee, month_start)

				if month_key not in month_allowed_late_counts:
					month_allowed_late_counts[month_key] = get_prior_allowed_late_entries_in_month(
						att.employee,
						month_start,
						up_to_date=att.attendance_date,
						exclude_names=batch_names,
					)

				if month_allowed_late_counts[month_key] < allowed_late_entries_per_month:
					month_allowed_late_counts[month_key] += 1
				else:
					is_penalized_for_late = True
					if not current_penalty:
						penalty_status = determine_penalty_status(att)
						penalty_values = {"custom_penalty": 1, "status": penalty_status}
						if penalty_status == "Half Day":
							penalty_values["half_day_status"] = "Absent"
						frappe.db.set_value(
							"Attendance",
							att.name,
							penalty_values,
						)
						comment_text = _(
							"Attendance penalty applied: Late entry exceeded monthly allowed limit of {0}; marked as {1}."
						).format(allowed_late_entries_per_month, penalty_status)
						add_attendance_penalty_comment(
							att.name,
							comment_text,
						)
						try:
							send_attendance_penalty_email(
								att, reason=comment_text, penalty_status=penalty_status
							)
						except Exception:
							pass
						processed_records.append(att.name)

			if not is_penalized_for_late and current_penalty:
				update_values = {"custom_penalty": 0}
				if att.status in ("Absent", "Half Day"):
					update_values["status"] = "Present"
					update_values["half_day_status"] = None
				frappe.db.set_value("Attendance", att.name, update_values)
				add_attendance_penalty_comment(
					att.name,
					_("Attendance penalty removed: Working hours completed and within late entry limit."),
				)
				processed_records.append(att.name)

	if processed_records:
		frappe.db.commit()  # nosemgrep

	return processed_records
