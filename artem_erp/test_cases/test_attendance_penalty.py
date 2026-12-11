# Copyright (c) 2026, Artem Healthtech and Contributors
# See license.txt

import unittest
from datetime import datetime, timedelta

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_first_day, getdate, nowdate

from artem_erp.scheduler_events.attendance_penalty import (
	classify_attendance_leave_coverage,
	get_attendance_shift,
	get_eligible_attendance_records,
	get_prior_allowed_late_entries_in_month,
	has_leave_or_attendance_request,
	is_early_exit_covered,
	is_late_arrival_covered,
	is_working_hours_completed,
	process_attendance_penalties,
)


class TestAttendancePenalty(IntegrationTestCase):
	"""
	Integration test suite for Attendance Penalty processing:
	- Current-month scope enforcement
	- Automatic penalty removal when check-in arrives or conditions normalize
	- Priority ordering: Full-Day Leave & Attendance Request > Partial Day > Half-Day > Normal check-in
	- Late arrival thresholds and grace count (up to 2 without penalty)
	- Short working hours penalty
	- Early exit without approved permission penalty
	- Check-in exclusion for offshift = 1 and unassigned shifts
	"""

	@classmethod
	def setUpClass(cls):
		if not frappe.db.exists("DocType", "Employee"):
			raise unittest.SkipTest("HRMS DocType 'Employee' is not installed.")
		super().setUpClass()
		cls.class_records = []

		# Resolve or create test company
		cls.company = frappe.defaults.get_user_default("company") or frappe.db.get_value(
			"Company", {}, "name"
		)
		if not cls.company:
			comp = frappe.get_doc(
				{
					"doctype": "Company",
					"company_name": "_Test Penalty Company",
					"default_currency": "INR",
					"country": "India",
				}
			)
			comp.insert(ignore_permissions=True)
			cls.company = comp.name
			cls.class_records.append(("Company", comp.name))

		# Resolve or create test Shift Type
		shift_name = "_Test Penalty Shift"
		if not frappe.db.exists("Shift Type", shift_name):
			shift = frappe.get_doc(
				{
					"doctype": "Shift Type",
					"name": shift_name,
					"start_time": "09:00:00",
					"end_time": "18:00:00",
					"working_hours_threshold_for_half_day": 4.5,
					"working_hours_threshold_for_absent": 2.0,
					"enable_auto_attendance": 1,
				}
			)
			shift.flags.ignore_mandatory = True
			shift.insert(ignore_permissions=True)
			cls.class_records.append(("Shift Type", shift_name))
		cls.shift_name = shift_name

		# Create a dedicated test-owned employee with an isolated naming series
		emp = frappe.get_doc(
			{
				"doctype": "Employee",
				"naming_series": "TEST-PEN-EMP-.####",
				"first_name": "_Test Penalty",
				"last_name": "Employee",
				"gender": "Female",
				"date_of_birth": "1995-01-01",
				"date_of_joining": "2020-01-01",
				"company": cls.company,
				"status": "Active",
				"holiday_list": "Fixed Holiday 2026"
				if frappe.db.exists("Holiday List", "Fixed Holiday 2026")
				else None,
				"person_to_be_contacted": "Emergency Contact",
				"emergency_phone_number": "1234567890",
				"relation": "Parent",
			}
		)
		emp.flags.ignore_mandatory = True
		emp.insert(ignore_permissions=True)
		cls.employee = emp.name
		cls.class_records.append(("Employee", emp.name))

		# Backup original Artem Setting values
		cls.orig_company_penalty_config = []
		if frappe.db.exists("DocType", "Artem Setting"):
			settings = frappe.get_doc("Artem Setting")
			cls.orig_company_penalty_config = [
				{
					"company": row.company,
					"apply_attendance_penalty": row.apply_attendance_penalty,
					"apply_late_entry_penalty": row.apply_late_entry_penalty,
					"allowed_late_entries_per_month": row.allowed_late_entries_per_month,
				}
				for row in (settings.get("company_wise_penalty_configuration") or [])
			]
			settings.set(
				"company_wise_penalty_configuration",
				[
					{
						"company": cls.company,
						"apply_attendance_penalty": 1,
						"apply_late_entry_penalty": 1,
						"allowed_late_entries_per_month": 2,
					}
				],
			)
			settings.save(ignore_permissions=True)
			frappe.clear_document_cache("Artem Setting")
			frappe.db.commit()  # nosemgrep

	@classmethod
	def tearDownClass(cls):
		# Restore original Artem Setting values
		if frappe.db.exists("DocType", "Artem Setting"):
			settings = frappe.get_doc("Artem Setting")
			settings.set("company_wise_penalty_configuration", cls.orig_company_penalty_config)
			settings.save(ignore_permissions=True)
			frappe.clear_document_cache("Artem Setting")
			frappe.db.commit()  # nosemgrep

		# Cleanup class level records
		for doctype, name in reversed(cls.class_records):
			try:
				if frappe.db.exists(doctype, name):
					frappe.delete_doc(doctype, name, force=1, ignore_permissions=True)
			except Exception:
				pass
		frappe.db.commit()  # nosemgrep
		super().tearDownClass()

	def setUp(self):
		self.cleanup_records = []
		# Delete any existing attendance, leave application or attendance request for test employee on test dates
		frappe.db.delete("Attendance", {"employee": self.employee})
		frappe.db.delete("Leave Application", {"employee": self.employee})
		frappe.db.delete("Attendance Request", {"employee": self.employee})
		frappe.db.commit()  # nosemgrep

	def tearDown(self):
		for doctype, name in reversed(self.cleanup_records):
			try:
				if frappe.db.exists(doctype, name):
					doc = frappe.get_doc(doctype, name)
					if doc.docstatus == 1:
						doc.cancel()
					doc.delete(ignore_permissions=True)
			except Exception:
				pass
		frappe.db.delete("Attendance", {"employee": self.employee})
		frappe.db.delete("Leave Application", {"employee": self.employee})
		frappe.db.delete("Attendance Request", {"employee": self.employee})
		frappe.db.commit()  # nosemgrep

	def test_last_30_days_filtering_scope(self):
		"""
		Eligible attendance records must include records within the last 30 days
		up to today/cutoff_date (even if crossing into the previous calendar month).
		Records older than 30 days must be ignored.
		"""
		today_date = getdate()
		within_window_date = today_date - timedelta(days=10)
		boundary_date = today_date - timedelta(days=30)
		older_date = today_date - timedelta(days=35)

		def _make_att(att_date, status="Absent", working_hours=0.0):
			att = frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": self.employee,
					"attendance_date": att_date,
					"status": status,
					"shift": self.shift_name,
					"working_hours": working_hours,
					"custom_penalty": 1,
				}
			).insert(ignore_permissions=True)
			att.submit()
			self.cleanup_records.append(("Attendance", att.name))
			return att

		att_curr = _make_att(today_date)
		att_within = _make_att(within_window_date, status="Present", working_hours=9.0)
		att_boundary = _make_att(boundary_date)
		att_older = _make_att(older_date, status="Present", working_hours=9.0)

		eligible = get_eligible_attendance_records(up_to_date=today_date)
		eligible_names = [e.name for e in eligible]

		self.assertIn(att_curr.name, eligible_names)
		self.assertIn(att_within.name, eligible_names)
		self.assertIn(att_boundary.name, eligible_names)
		self.assertNotIn(att_older.name, eligible_names)

		# Default process_attendance_penalties clears penalty within last 30 days, ignores > 30 days
		process_attendance_penalties(up_to_date=today_date)
		self.assertEqual(frappe.db.get_value("Attendance", att_within.name, "custom_penalty"), 0)
		self.assertEqual(frappe.db.get_value("Attendance", att_older.name, "custom_penalty"), 1)

	def test_penalty_removal_when_checkin_completes_working_hours(self):
		"""
		If an Attendance record previously had custom_penalty = 1 (e.g. was Absent),
		and is now updated to Present with standard working hours and no late entry,
		process_attendance_penalties should evaluate and remove custom_penalty (set to 0).
		"""
		test_date = getdate()
		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Present",
				"shift": self.shift_name,
				"working_hours": 9.0,
				"late_entry": 0,
				"early_exit": 0,
				"in_time": f"{test_date} 09:00:00",
				"out_time": f"{test_date} 18:00:00",
				"custom_penalty": 1,  # Stale penalty before checkin arrived
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		result = process_attendance_penalties(up_to_date=test_date, from_date=test_date)
		self.assertIn(att.name, result)

		att_reloaded = frappe.get_doc("Attendance", att.name)
		self.assertEqual(att_reloaded.custom_penalty, 0)

	def test_priority_approved_attendance_request_clears_penalty(self):
		"""
		Approved Attendance Request (docstatus = 1) must have highest priority:
		penalty must be cleared (custom_penalty = 0) and status synced.
		"""
		test_date = getdate()

		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
				"custom_penalty": 1,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		att_req = frappe.get_doc(
			{
				"doctype": "Attendance Request",
				"employee": self.employee,
				"from_date": test_date,
				"to_date": test_date,
				"reason": "Work From Home",
				"total_leave_days": 1,
				"company": self.company,
				"docstatus": 1,
			}
		)
		att_req.flags.ignore_validate = True
		att_req.flags.ignore_mandatory = True
		frappe.db.sql(
			"""INSERT INTO `tabAttendance Request` (name, employee, from_date, to_date, reason, company, docstatus)
			VALUES (%s, %s, %s, %s, %s, %s, 1)""",
			("HR-ARQ-TEST-001", self.employee, test_date, test_date, "Work From Home", self.company),
		)
		self.cleanup_records.append(("Attendance Request", "HR-ARQ-TEST-001"))

		result = process_attendance_penalties(up_to_date=test_date, from_date=test_date)
		self.assertIn(att.name, result)

		att_reloaded = frappe.get_doc("Attendance", att.name)
		self.assertEqual(att_reloaded.custom_penalty, 0)
		self.assertEqual(att_reloaded.status, "Work From Home")
		self.assertEqual(att_reloaded.attendance_request, "HR-ARQ-TEST-001")

	def test_priority_approved_leave_application_clears_penalty(self):
		"""
		Approved Leave Application (docstatus = 1) must have highest priority:
		penalty must be cleared and status synced to 'On Leave'.
		"""
		test_date = getdate()
		leave_type = "Casual Leave"

		# Clean up any test records left in DB before running this test
		frappe.db.delete("Attendance", {"employee": self.employee})
		frappe.db.delete("Leave Application", {"employee": self.employee})
		frappe.db.delete("Attendance Request", {"employee": self.employee})
		frappe.db.commit()  # nosemgrep

		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
				"custom_penalty": 1,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		# Create Leave Application without triggering on_submit hook directly, so scheduler re-evaluates it
		leave_app = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": leave_type,
				"from_date": test_date,
				"to_date": test_date,
				"status": "Approved",
				"docstatus": 1,
				"half_day": 0,
				"total_leave_days": 1,
				"company": self.company,
			}
		)
		leave_app.flags.ignore_validate = True
		leave_app.flags.ignore_mandatory = True
		frappe.db.sql(
			"""INSERT INTO `tabLeave Application` (name, employee, leave_type, from_date, to_date, status, docstatus, half_day, total_leave_days, company)
			VALUES (%s, %s, %s, %s, %s, %s, 1, 0, 1, %s)""",
			("HR-LAP-TEST-001", self.employee, leave_type, test_date, test_date, "Approved", self.company),
		)
		self.cleanup_records.append(("Leave Application", "HR-LAP-TEST-001"))

		result = process_attendance_penalties(up_to_date=test_date, from_date=test_date)
		self.assertIn(att.name, result)

		att_reloaded = frappe.get_doc("Attendance", att.name)
		self.assertEqual(att_reloaded.custom_penalty, 0)
		self.assertEqual(att_reloaded.status, "On Leave")
		self.assertEqual(att_reloaded.leave_application, "HR-LAP-TEST-001")

	def test_short_working_hours_triggers_penalty(self):
		"""
		If an employee works less than the required minimum daily working hours,
		penalty should be applied (custom_penalty = 1).
		"""
		test_date = getdate()
		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Present",
				"shift": self.shift_name,
				"working_hours": 3.0,  # Below minimum threshold (e.g. 4.5/8 hrs)
				"in_time": f"{test_date} 09:00:00",
				"out_time": f"{test_date} 12:00:00",
				"late_entry": 0,
				"early_exit": 1,
				"custom_penalty": 0,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		result = process_attendance_penalties(up_to_date=test_date, from_date=test_date)
		self.assertIn(att.name, result)

		att_reloaded = frappe.get_doc("Attendance", att.name)
		self.assertEqual(att_reloaded.custom_penalty, 1)

	def test_late_entry_grace_count_allows_two_without_penalty(self):
		"""
		Up to 2 late entries in the same calendar month with full working hours completed
		are allowed without penalty. The 3rd late entry incurs a penalty.
		"""
		start_of_month = get_first_day(getdate())

		# Helper to create attendance
		att_dates = [
			start_of_month + timedelta(days=1),
			start_of_month + timedelta(days=2),
			start_of_month + timedelta(days=3),
		]

		created_atts = []
		for dt in att_dates:
			att = frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": self.employee,
					"attendance_date": dt,
					"status": "Present",
					"shift": self.shift_name,
					"working_hours": 9.0,
					"late_entry": 1,
					"in_time": f"{dt} 09:35:00",
					"out_time": f"{dt} 18:35:00",
					"custom_penalty": 0,
				}
			).insert(ignore_permissions=True)
			att.submit()
			self.cleanup_records.append(("Attendance", att.name))
			created_atts.append(att)

		process_attendance_penalties(up_to_date=att_dates[2], from_date=start_of_month)

		reloaded = [frappe.get_doc("Attendance", a.name) for a in created_atts]
		# First 2 allowed without penalty
		self.assertEqual(reloaded[0].custom_penalty, 0)
		self.assertEqual(reloaded[1].custom_penalty, 0)
		# 3rd late entry gets penalty
		self.assertEqual(reloaded[2].custom_penalty, 1)

	def test_cancelled_attendance_removes_custom_penalty(self):
		"""
		PEN-023: Cancelling a penalized Attendance record (docstatus = 2) automatically
		removes its penalty (custom_penalty = 0), both on doc cancellation and via scheduler sync.
		"""
		test_date = getdate()
		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
				"custom_penalty": 1,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		# Cancel the attendance
		att.cancel()
		self.assertEqual(att.docstatus, 2)
		self.assertEqual(frappe.db.get_value("Attendance", att.name, "custom_penalty"), 0)

		# Also verify scheduler sync cleans up any cancelled penalized attendance
		frappe.db.set_value("Attendance", att.name, "custom_penalty", 1, update_modified=False)
		self.assertEqual(frappe.db.get_value("Attendance", att.name, "custom_penalty"), 1)

		processed = process_attendance_penalties(up_to_date=test_date, from_date=test_date)
		self.assertIn(att.name, processed)
		self.assertEqual(frappe.db.get_value("Attendance", att.name, "custom_penalty"), 0)

	def test_cancelled_partial_day_leave_clears_partial_day_tag(self):
		"""
		When a Partial Day Leave Application is cancelled:
		The Partial Day tag/metadata (custom_is_partial_day) must be cleared from the Attendance record.
		"""
		test_date = getdate()
		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Half Day",
				"shift": self.shift_name,
				"working_hours": 6.5,
				"custom_is_partial_day": 1,
				"custom_partial_day_type": "Early Exit",
				"custom_partial_day_duration": 90,
				"custom_adjusted_required_hours": 7.5,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		leave_app = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": "Partial Day",
				"from_date": test_date,
				"to_date": test_date,
				"status": "Approved",
				"docstatus": 1,
				"custom_is_partial_day_leave": 1,
				"custom_partial_day_type": "Early Exit",
				"custom_partial_day_duration": 90,
				"total_leave_days": 1,
				"company": self.company,
			}
		)
		leave_app.flags.ignore_validate = True
		leave_app.flags.ignore_mandatory = True
		leave_app.insert(ignore_permissions=True)
		self.cleanup_records.append(("Leave Application", leave_app.name))

		# Cancel leave application
		from artem_erp.doc_events.attendance import clear_partial_day_attendance_for_leave

		clear_partial_day_attendance_for_leave(leave_app)

		reloaded = frappe.get_doc("Attendance", att.name)
		self.assertEqual(reloaded.custom_is_partial_day, 0)
		self.assertEqual(reloaded.custom_partial_day_duration, 0)

	def test_approving_partial_day_leave_does_not_remove_penalty_if_hours_still_short(self):
		"""
		When an employee applies for Partial Day Leave but working hours still fall short
		of the adjusted threshold, approving the Partial Day Leave must NOT remove the penalty.
		"""
		test_date = getdate()
		# Shift has 9.0 hrs normal; 90 min partial day gives 7.5 adjusted required hours.
		# Employee only worked 6.0 hrs (< 7.5 hrs), so penalty should remain.
		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Half Day",
				"shift": self.shift_name,
				"working_hours": 6.0,
				"custom_penalty": 1,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		leave_app = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": "Partial Day",
				"from_date": test_date,
				"to_date": test_date,
				"status": "Approved",
				"docstatus": 1,
				"custom_is_partial_day_leave": 1,
				"custom_partial_day_type": "Late Arrival",
				"custom_partial_day_duration": 90,
				"total_leave_days": 1,
				"company": self.company,
			}
		)
		leave_app.flags.ignore_validate = True
		leave_app.flags.ignore_mandatory = True
		leave_app.insert(ignore_permissions=True)
		self.cleanup_records.append(("Leave Application", leave_app.name))

		from artem_erp.doc_events.leave_application import on_submit as on_submit_leave

		on_submit_leave(leave_app)

		reloaded = frappe.get_doc("Attendance", att.name)
		# Penalty must NOT be cleared because 6.0 hrs < 7.5 hrs required!
		self.assertEqual(reloaded.custom_penalty, 1)

	def test_cancelled_partial_day_leave_re_evaluates_status_and_penalty_by_shift(self):
		"""
		When a Partial Day Leave Application is cancelled:
		The Attendance record must re-evaluate status and penalty based on unadjusted shift hours.
		If working hours < shift full-day threshold, status reverts to Half Day/Absent and penalty is applied.
		"""
		test_date = getdate()
		# Shift has 9.0 hrs full-day, 4.5 hrs half-day threshold.
		# Employee worked 8.0 hrs (< 9.0 hrs). With 90 min partial day, it was Present (0 penalty).
		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Present",
				"shift": self.shift_name,
				"working_hours": 8.0,
				"custom_penalty": 0,
				"custom_is_partial_day": 1,
				"custom_partial_day_type": "Early Exit",
				"custom_partial_day_duration": 90,
				"custom_adjusted_required_hours": 7.5,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		leave_app = frappe.get_doc(
			{
				"doctype": "Leave Application",
				"employee": self.employee,
				"leave_type": "Partial Day",
				"from_date": test_date,
				"to_date": test_date,
				"status": "Approved",
				"docstatus": 1,
				"custom_is_partial_day_leave": 1,
				"custom_partial_day_type": "Early Exit",
				"custom_partial_day_duration": 90,
				"total_leave_days": 1,
				"company": self.company,
			}
		)
		leave_app.flags.ignore_validate = True
		leave_app.flags.ignore_mandatory = True
		leave_app.insert(ignore_permissions=True)
		self.cleanup_records.append(("Leave Application", leave_app.name))

		# Cancel the Partial Day Leave Application
		from artem_erp.doc_events.attendance import clear_partial_day_attendance_for_leave

		clear_partial_day_attendance_for_leave(leave_app)

		reloaded = frappe.get_doc("Attendance", att.name)
		# After cancelling Partial Day Leave, 8.0 hrs < 9.0 hrs normal full-day threshold:
		# Status must revert to Half Day, penalty flag set to 1, and partial day metadata cleared.
		self.assertEqual(reloaded.custom_is_partial_day, 0)
		self.assertEqual(reloaded.status, "Half Day")
		self.assertEqual(reloaded.custom_penalty, 1)

	def _create_company_and_employee(self, company_name, abbr):
		if not frappe.db.exists("Company", company_name):
			company_doc = frappe.get_doc(
				{
					"doctype": "Company",
					"company_name": company_name,
					"abbr": abbr,
					"default_currency": "INR",
					"country": "India",
				}
			).insert(ignore_permissions=True)
			self.cleanup_records.append(("Company", company_doc.name))

		emp = frappe.get_doc(
			{
				"doctype": "Employee",
				"naming_series": "TEST-PEN-CMP-.####",
				"first_name": f"_Test {abbr}",
				"last_name": "Employee",
				"gender": "Female",
				"date_of_birth": "1995-01-01",
				"date_of_joining": "2020-01-01",
				"company": company_name,
				"status": "Active",
				"person_to_be_contacted": "Emergency Contact",
				"emergency_phone_number": "1234567890",
				"relation": "Parent",
			}
		)
		emp.flags.ignore_mandatory = True
		emp.insert(ignore_permissions=True)
		self.cleanup_records.append(("Employee", emp.name))
		return emp.name

	def test_company_wise_penalty_configuration_independent_execution(self):
		"""
		Company-wise penalty configuration should apply Attendance Penalty and
		Late Entry Penalty independently per employee's assigned Company.
		"""
		comp_perl = "_Test Perl Group"
		emp_perl = self._create_company_and_employee(comp_perl, "TPG")

		comp_late_only = "_Test Late Only Co"
		emp_late_only = self._create_company_and_employee(comp_late_only, "TLO")

		settings = frappe.get_doc("Artem Setting")
		prev_rows = [
			{
				"company": row.company,
				"apply_attendance_penalty": row.apply_attendance_penalty,
				"apply_late_entry_penalty": row.apply_late_entry_penalty,
				"allowed_late_entries_per_month": row.allowed_late_entries_per_month,
			}
			for row in (settings.get("company_wise_penalty_configuration") or [])
		]
		settings.set(
			"company_wise_penalty_configuration",
			[
				{
					"company": self.company,
					"apply_attendance_penalty": 1,
					"apply_late_entry_penalty": 1,
					"allowed_late_entries_per_month": 2,
				},
				{
					"company": comp_perl,
					"apply_attendance_penalty": 1,
					"apply_late_entry_penalty": 0,
					"allowed_late_entries_per_month": 0,
				},
				{
					"company": comp_late_only,
					"apply_attendance_penalty": 0,
					"apply_late_entry_penalty": 1,
					"allowed_late_entries_per_month": 1,
				},
			],
		)
		settings.save(ignore_permissions=True)
		frappe.clear_document_cache("Artem Setting")

		try:
			d1 = add_days(get_first_day(getdate()), -5)
			d2 = add_days(d1, 1)
			d3 = add_days(d1, 2)

			# Perl Group: 3 late entries with full working hours -> late penalty bypassed
			perl_late_atts = []
			for d in (d1, d2, d3):
				att = frappe.get_doc(
					{
						"doctype": "Attendance",
						"employee": emp_perl,
						"company": comp_perl,
						"attendance_date": d,
						"status": "Present",
						"shift": self.shift_name,
						"working_hours": 9.0,
						"late_entry": 1,
					}
				).insert(ignore_permissions=True)
				att.submit()
				self.cleanup_records.append(("Attendance", att.name))
				perl_late_atts.append(att.name)

			# Perl Group: incomplete working hours -> attendance penalty still applies
			d4 = add_days(getdate(), -2)
			perl_wh_att = frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": emp_perl,
					"company": comp_perl,
					"attendance_date": d4,
					"status": "Half Day",
					"shift": self.shift_name,
					"working_hours": 3.0,
				}
			).insert(ignore_permissions=True)
			perl_wh_att.submit()
			self.cleanup_records.append(("Attendance", perl_wh_att.name))

			# Late Only Co: incomplete working hours -> attendance penalty skipped
			late_only_wh_att = frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": emp_late_only,
					"company": comp_late_only,
					"attendance_date": d1,
					"status": "Half Day",
					"shift": self.shift_name,
					"working_hours": 3.0,
				}
			).insert(ignore_permissions=True)
			late_only_wh_att.submit()
			self.cleanup_records.append(("Attendance", late_only_wh_att.name))

			# Late Only Co: 2nd late entry exceeds limit of 1 -> penalized
			late_only_l1 = frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": emp_late_only,
					"company": comp_late_only,
					"attendance_date": d2,
					"status": "Present",
					"shift": self.shift_name,
					"working_hours": 9.0,
					"late_entry": 1,
				}
			).insert(ignore_permissions=True)
			late_only_l1.submit()
			self.cleanup_records.append(("Attendance", late_only_l1.name))

			late_only_l2 = frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": emp_late_only,
					"company": comp_late_only,
					"attendance_date": d3,
					"status": "Present",
					"shift": self.shift_name,
					"working_hours": 9.0,
					"late_entry": 1,
				}
			).insert(ignore_permissions=True)
			late_only_l2.submit()
			self.cleanup_records.append(("Attendance", late_only_l2.name))

			process_attendance_penalties(from_date=d1, up_to_date=d4)

			for name in perl_late_atts:
				self.assertEqual(frappe.db.get_value("Attendance", name, "custom_penalty"), 0)
			self.assertEqual(frappe.db.get_value("Attendance", perl_wh_att.name, "custom_penalty"), 1)
			self.assertEqual(frappe.db.get_value("Attendance", late_only_wh_att.name, "custom_penalty"), 0)
			self.assertEqual(frappe.db.get_value("Attendance", late_only_l1.name, "custom_penalty"), 0)
			self.assertEqual(frappe.db.get_value("Attendance", late_only_l2.name, "custom_penalty"), 1)
		finally:
			settings = frappe.get_doc("Artem Setting")
			settings.set("company_wise_penalty_configuration", prev_rows)
			settings.save(ignore_permissions=True)
			frappe.clear_document_cache("Artem Setting")
