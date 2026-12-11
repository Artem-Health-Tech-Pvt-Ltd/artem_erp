# Copyright (c) 2026, Artem Healthtech and Contributors
# See license.txt

import unittest
from datetime import datetime, timedelta

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, nowdate

from artem_erp.scheduler_events.delayed_attendance import (
	calculate_attendance_for_logs,
	process_delayed_employee_checkins,
	resolve_unassigned_checkin_shifts,
)


class TestDelayedAttendance(IntegrationTestCase):
	"""
	Dynamic integration test suite for delayed employee checkin processing.
	Handles dynamic site environments and checkins with or without log_type
	(e.g. biometric devices that do not specify IN/OUT).
	"""

	@classmethod
	def setUpClass(cls):
		if not frappe.db.exists("DocType", "Employee"):
			raise unittest.SkipTest("HRMS DocType 'Employee' is not installed.")
		super().setUpClass()
		cls.class_records = []

		# Save original geolocation setting and disable during tests to allow flexible testing
		cls.orig_allow_geolocation = frappe.db.get_single_value("HR Settings", "allow_geolocation_tracking")
		frappe.db.set_single_value("HR Settings", "allow_geolocation_tracking", 0)

		# 1. Dynamically resolve or create Company
		cls.company = cls.get_or_create_test_company()

		# 2. Dynamically resolve or create Shift Type
		cls.shift_name = cls.get_or_create_test_shift_type()

		# 3. Dynamically resolve or create Employee
		cls.employee = cls.get_or_create_test_employee()

		# Set test dates (all weekdays Monday to Friday to avoid weekend/holiday interference)
		cls.test_date_1 = "2026-06-15"  # Mon
		cls.test_date_2 = "2026-06-16"  # Tue
		cls.test_date_3 = "2026-06-17"  # Wed
		cls.test_date_4 = "2026-06-18"  # Thu
		cls.test_date_5 = "2026-06-19"  # Fri
		cls.test_date_6 = "2026-06-22"  # Mon
		cls.test_date_7 = "2026-06-23"  # Tue
		cls.test_date_8 = "2026-06-24"  # Wed
		cls.test_date_9 = "2026-06-25"  # Thu

	@classmethod
	def get_or_create_test_company(cls) -> str:
		company = frappe.defaults.get_user_default("company") or frappe.db.get_value("Company", {}, "name")
		if company:
			return company

		test_comp_name = "_Test Dynamic Company"
		if frappe.db.exists("Company", test_comp_name):
			return test_comp_name

		comp = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": test_comp_name,
				"default_currency": "INR",
				"country": "India",
			}
		).insert(ignore_permissions=True)
		cls.class_records.append(("Company", comp.name))
		return comp.name

	@classmethod
	def get_or_create_test_shift_type(cls) -> str:
		shift_name = "_Test Delayed Shift"
		shift_values = {
			"enable_auto_attendance": 1,
			"mark_auto_attendance_on_holidays": 1,
			"determine_check_in_and_check_out": "Alternating entries as IN and OUT during the same shift",
			"working_hours_calculation_based_on": "First Check-in and Last Check-out",
			"working_hours_threshold_for_half_day": 6.0,
			"working_hours_threshold_for_absent": 4.0,
		}
		if frappe.db.exists("Shift Type", shift_name):
			frappe.db.set_value(
				"Shift Type",
				shift_name,
				shift_values,
				update_modified=False,
			)
			frappe.clear_document_cache("Shift Type", shift_name)
			return shift_name

		shift = frappe.get_doc(
			{
				"doctype": "Shift Type",
				"name": shift_name,
				"start_time": "09:00:00",
				"end_time": "18:00:00",
				**shift_values,
			}
		).insert(ignore_permissions=True)
		frappe.clear_document_cache("Shift Type", shift_name)
		cls.class_records.append(("Shift Type", shift.name))
		return shift.name

	@classmethod
	def get_or_create_test_employee(cls) -> str:
		emp_email = "test.delayed.dynamic@example.com"
		existing_emp = frappe.db.get_value("Employee", {"company_email": emp_email}, "name")
		if existing_emp:
			frappe.db.set_value("Employee", existing_emp, "status", "Active", update_modified=False)
			frappe.db.set_value(
				"Employee", existing_emp, "default_shift", cls.shift_name, update_modified=False
			)
			return existing_emp

		emp = frappe.get_doc(
			{
				"doctype": "Employee",
				"first_name": "_Test",
				"last_name": "Delayed Emp",
				"employee_name": "_Test Delayed Emp",
				"company_email": emp_email,
				"prefered_email": emp_email,
				"gender": "Female",
				"date_of_birth": "1995-01-01",
				"date_of_joining": "2020-01-01",
				"company": cls.company,
				"status": "Active",
				"default_shift": cls.shift_name,
				"holiday_list": "Fixed Holiday 2026"
				if frappe.db.exists("Holiday List", "Fixed Holiday 2026")
				else frappe.db.get_value("Holiday List", {}, "name"),
				"person_to_be_contacted": "Emergency Contact",
				"emergency_phone_number": "9999999999",
				"relation": "Other",
				"salary_mode": "Bank",
			}
		)
		emp.flags.ignore_mandatory = True
		emp.insert(ignore_permissions=True, ignore_mandatory=True)
		cls.class_records.append(("Employee", emp.name))

		# Assign Holiday List if Holiday List Assignment doctype is used in HRMS
		holiday_list = emp.holiday_list or frappe.db.get_value("Holiday List", {}, "name")
		if holiday_list and frappe.db.exists("DocType", "Holiday List Assignment"):
			if not frappe.db.exists("Holiday List Assignment", {"assigned_to": emp.name, "docstatus": 1}):
				hl_from_date = frappe.db.get_value("Holiday List", holiday_list, "from_date") or "2026-01-01"
				hla = frappe.get_doc(
					{
						"doctype": "Holiday List Assignment",
						"assigned_to": emp.name,
						"holiday_list": holiday_list,
						"from_date": hl_from_date,
						"docstatus": 1,
					}
				)
				hla.insert(ignore_permissions=True)
				cls.class_records.append(("Holiday List Assignment", hla.name))

		# Assign Holiday List if Holiday List Assignment doctype is used in HRMS
		holiday_list = emp.holiday_list or frappe.db.get_value("Holiday List", {}, "name")
		if holiday_list and frappe.db.exists("DocType", "Holiday List Assignment"):
			if not frappe.db.exists("Holiday List Assignment", {"assigned_to": emp.name, "docstatus": 1}):
				hl_from_date = frappe.db.get_value("Holiday List", holiday_list, "from_date") or "2026-01-01"
				hla = frappe.get_doc(
					{
						"doctype": "Holiday List Assignment",
						"assigned_to": emp.name,
						"holiday_list": holiday_list,
						"from_date": hl_from_date,
						"docstatus": 1,
					}
				)
				hla.insert(ignore_permissions=True)
				cls.class_records.append(("Holiday List Assignment", hla.name))

		return emp.name

	@classmethod
	def tearDownClass(cls):
		if hasattr(cls, "orig_allow_geolocation") and cls.orig_allow_geolocation is not None:
			frappe.db.set_single_value(
				"HR Settings", "allow_geolocation_tracking", cls.orig_allow_geolocation
			)
		for doctype, name in reversed(cls.class_records):
			try:
				if frappe.db.exists(doctype, name):
					frappe.db.delete(doctype, {"name": name})
			except Exception:
				pass
		frappe.db.commit()  # nosemgrep
		super().tearDownClass()

	def create_checkin(self, **kwargs):
		"""
		Helper to create Employee Checkin record with valid coordinates and device_id.
		"""
		checkin_dict = {
			"doctype": "Employee Checkin",
			"employee": self.employee,
			"latitude": 23.0225,
			"longitude": 72.5714,
			"device_id": "TEST_DEVICE",
		}
		checkin_dict.update(kwargs)
		doc = frappe.get_doc(checkin_dict)
		doc.insert(ignore_permissions=True)
		self.cleanup_records.append(("Employee Checkin", doc.name))
		return doc

	def setUp(self):
		super().setUp()
		self.cleanup_records = []
		self.clean_test_dates(
			[
				self.test_date_1,
				self.test_date_2,
				self.test_date_3,
				self.test_date_4,
				self.test_date_5,
				self.test_date_6,
				self.test_date_7,
				self.test_date_8,
				self.test_date_9,
			]
		)

	def tearDown(self):
		for doctype, name in reversed(self.cleanup_records):
			try:
				if frappe.db.exists(doctype, name):
					frappe.db.delete(doctype, {"name": name})
			except Exception:
				pass
		self.clean_test_dates(
			[
				self.test_date_1,
				self.test_date_2,
				self.test_date_3,
				self.test_date_4,
				self.test_date_5,
				self.test_date_6,
				self.test_date_7,
				self.test_date_8,
				self.test_date_9,
			]
		)
		frappe.db.commit()  # nosemgrep
		super().tearDown()

	def clean_test_dates(self, dates: list):
		"""Deletes any leftover test checkins and attendances for the given test dates."""
		for d in dates:
			frappe.db.delete("Attendance", {"employee": self.employee, "attendance_date": d})
			frappe.db.delete("Employee Checkin", {"employee": self.employee, "time": ["like", f"{d}%"]})
		frappe.db.commit()  # nosemgrep

	def test_delayed_checkin_without_log_type_updates_attendance(self):
		"""
		Scenario: Biometric devices often upload punch records WITHOUT log_type (None/empty).
		Existing Attendance is Absent. Delayed checkins have no log_type set.
		The scheduler should still process them using First Checkin & Last Checkout rules,
		update the Attendance to Present, and link both checkins.
		"""
		test_date = self.test_date_1

		# 1. Existing Attendance created as Absent
		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		# 2. Delayed biometric punches without log_type (log_type omitted / None)
		ck_first = self.create_checkin(
			time=f"{test_date} 09:05:00",
			shift=self.shift_name,
			shift_start=f"{test_date} 09:00:00",
			shift_end=f"{test_date} 18:00:00",
			skip_auto_attendance=1,
		)

		ck_last = self.create_checkin(
			time=f"{test_date} 18:05:00",
			shift=self.shift_name,
			shift_start=f"{test_date} 09:00:00",
			shift_end=f"{test_date} 18:00:00",
			skip_auto_attendance=1,
		)

		# 3. Run delayed attendance scheduler
		result = process_delayed_employee_checkins(from_date=test_date, up_to_date=test_date)
		self.assertTrue(result["success"])
		self.assertIn(att.name, result["updated_attendances"])

		# 4. Verify Attendance is updated to Present with correct working hours
		updated_att = frappe.get_doc("Attendance", att.name)
		self.assertEqual(updated_att.status, "Present")
		self.assertGreater(updated_att.working_hours, 8.0)

		# Ensure no duplicate Attendance records were created
		att_count = frappe.db.count(
			"Attendance",
			{"employee": self.employee, "attendance_date": test_date, "docstatus": ["<", 2]},
		)
		self.assertEqual(att_count, 1)

		# 5. Verify skip_auto_attendance was disabled and checkins were linked
		ck_first_reloaded = frappe.get_doc("Employee Checkin", ck_first.name)
		ck_last_reloaded = frappe.get_doc("Employee Checkin", ck_last.name)
		self.assertEqual(ck_first_reloaded.skip_auto_attendance, 0)
		self.assertEqual(ck_last_reloaded.skip_auto_attendance, 0)
		self.assertEqual(ck_first_reloaded.attendance, att.name)
		self.assertEqual(ck_last_reloaded.attendance, att.name)

	def test_delayed_checkin_updates_to_half_day_without_log_type(self):
		"""
		Scenario: Delayed punches without log_type: 09:00 to 14:00 (5 hours).
		The Attendance should update from Absent to Half Day without requiring log_type.
		"""
		test_date = self.test_date_2

		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		ck_first = self.create_checkin(
			time=f"{test_date} 09:00:00",
			shift=self.shift_name,
			shift_start=f"{test_date} 09:00:00",
			shift_end=f"{test_date} 18:00:00",
			skip_auto_attendance=1,
		)

		ck_last = self.create_checkin(
			time=f"{test_date} 14:00:00",
			shift=self.shift_name,
			shift_start=f"{test_date} 09:00:00",
			shift_end=f"{test_date} 18:00:00",
			skip_auto_attendance=1,
		)

		result = process_delayed_employee_checkins(from_date=test_date, up_to_date=test_date)
		self.assertTrue(result["success"])
		self.assertIn(att.name, result["updated_attendances"])

		updated_att = frappe.get_doc("Attendance", att.name)
		self.assertEqual(updated_att.status, "Half Day")
		self.assertEqual(updated_att.working_hours, 5.0)

		ck_first_reloaded = frappe.get_doc("Employee Checkin", ck_first.name)
		ck_last_reloaded = frappe.get_doc("Employee Checkin", ck_last.name)
		self.assertEqual(ck_first_reloaded.skip_auto_attendance, 0)
		self.assertEqual(ck_last_reloaded.skip_auto_attendance, 0)
		self.assertEqual(ck_first_reloaded.attendance, att.name)
		self.assertEqual(ck_last_reloaded.attendance, att.name)

	def test_existing_checkin_combined_with_delayed_checkout_mixed_log_type(self):
		"""
		Scenario: Employee punched in the morning with log_type = IN.
		Delayed checkout punch uploaded later has NO log_type (None).
		The scheduler should handle mixed log_type checkins smoothly.
		"""
		test_date = self.test_date_3

		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		# Morning punch has log_type = IN
		ck_in = self.create_checkin(
			time=f"{test_date} 09:00:00",
			log_type="IN",
			shift=self.shift_name,
			shift_start=f"{test_date} 09:00:00",
			shift_end=f"{test_date} 18:00:00",
			skip_auto_attendance=0,
		)
		# Link existing checkin to attendance in DB (avoid triggering validate_time_change on insert)
		frappe.db.set_value("Employee Checkin", ck_in.name, "attendance", att.name, update_modified=False)

		# Delayed evening punch has NO log_type
		ck_out = self.create_checkin(
			time=f"{test_date} 18:00:00",
			shift=self.shift_name,
			shift_start=f"{test_date} 09:00:00",
			shift_end=f"{test_date} 18:00:00",
			skip_auto_attendance=1,
		)

		result = process_delayed_employee_checkins(from_date=test_date, up_to_date=test_date)
		self.assertTrue(result["success"])
		self.assertIn(att.name, result["updated_attendances"])

		updated_att = frappe.get_doc("Attendance", att.name)
		self.assertEqual(updated_att.status, "Present")
		self.assertEqual(updated_att.working_hours, 9.0)

		ck_out_reloaded = frappe.get_doc("Employee Checkin", ck_out.name)
		self.assertEqual(ck_out_reloaded.attendance, att.name)
		self.assertEqual(ck_out_reloaded.skip_auto_attendance, 0)

	def test_resolve_unassigned_checkin_shifts_without_log_type(self):
		"""
		Scenario: Raw checkin without shift and without log_type.
		With active Shift Assignment, shift should be resolved automatically.
		"""
		test_date = self.test_date_4

		sa = frappe.get_doc(
			{
				"doctype": "Shift Assignment",
				"employee": self.employee,
				"shift_type": self.shift_name,
				"start_date": test_date,
				"status": "Active",
				"company": self.company,
			}
		).insert(ignore_permissions=True)
		sa.submit()
		self.cleanup_records.append(("Shift Assignment", sa.name))

		# Checkin without shift and without log_type
		ck = self.create_checkin(
			time=f"{test_date} 09:00:00",
			offshift=1,
		)

		# Ensure shift and shift_start are unassigned in DB so resolve_unassigned_checkin_shifts processes it
		frappe.db.set_value(
			"Employee Checkin",
			ck.name,
			{
				"shift": None,
				"shift_start": None,
				"shift_end": None,
				"shift_actual_start": None,
				"shift_actual_end": None,
				"offshift": 1,
			},
			update_modified=False,
		)

		resolve_unassigned_checkin_shifts(from_date=test_date, up_to_date=test_date)

		ck_reloaded = frappe.get_doc("Employee Checkin", ck.name)
		self.assertEqual(ck_reloaded.shift, self.shift_name)
		self.assertEqual(ck_reloaded.offshift, 0)
		self.assertIsNotNone(ck_reloaded.shift_start)

	def test_calculate_attendance_for_logs_helper_without_log_type(self):
		"""
		Verifies calculate_attendance_for_logs correctly processes logs when
		log_type is completely missing (None/empty).
		"""
		test_date = self.test_date_5
		logs = [
			frappe._dict(
				{
					"name": "CK-NO-LOG-1",
					"employee": self.employee,
					"time": f"{test_date} 09:00:00",
					"log_type": None,  # log_type not set
					"shift": self.shift_name,
					"shift_start": f"{test_date} 09:00:00",
					"shift_end": f"{test_date} 18:00:00",
				}
			),
			frappe._dict(
				{
					"name": "CK-NO-LOG-2",
					"employee": self.employee,
					"time": f"{test_date} 18:00:00",
					"log_type": None,  # log_type not set
					"shift": self.shift_name,
					"shift_start": f"{test_date} 09:00:00",
					"shift_end": f"{test_date} 18:00:00",
				}
			),
		]

		res = calculate_attendance_for_logs(self.employee, self.shift_name, test_date, logs)
		self.assertIsNotNone(res)
		self.assertEqual(res["status"], "Present")
		self.assertEqual(res["working_hours"], 9.0)
		self.assertEqual(res["late_entry"], 0)
		self.assertEqual(res["early_exit"], 0)

	def test_delayed_checkin_with_approved_attendance_request(self):
		"""
		Scenario: Employee has an approved Attendance Request (e.g. Work From Home).
		Attendance was initially Absent. Delayed checkin exists.
		The scheduler must give priority to the approved Attendance Request,
		set status to 'Work From Home', link attendance_request, and clear penalty.
		"""
		test_date = self.test_date_6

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

		# Create approved Attendance Request
		att_req = frappe.get_doc(
			{
				"doctype": "Attendance Request",
				"employee": self.employee,
				"from_date": test_date,
				"to_date": test_date,
				"reason": "Work From Home",
				"shift": self.shift_name,
				"company": self.company,
				"docstatus": 1,
			}
		)
		att_req.flags.ignore_validate = True
		att_req.flags.ignore_mandatory = True
		att_req.insert(ignore_permissions=True)
		self.cleanup_records.append(("Attendance Request", att_req.name))

		# Delayed checkin
		self.create_checkin(
			time=f"{test_date} 10:00:00",
			shift=self.shift_name,
			shift_start=f"{test_date} 09:00:00",
			shift_end=f"{test_date} 18:00:00",
			skip_auto_attendance=1,
		)

		result = process_delayed_employee_checkins(from_date=test_date, up_to_date=test_date)
		self.assertTrue(result["success"])
		self.assertIn(att.name, result["updated_attendances"])

		updated_att = frappe.get_doc("Attendance", att.name)
		self.assertEqual(updated_att.status, "Work From Home")
		self.assertEqual(updated_att.attendance_request, att_req.name)
		self.assertEqual(getattr(updated_att, "custom_penalty", 0), 0)

	def test_delayed_checkin_with_approved_full_day_leave(self):
		"""
		Scenario: Employee has an approved Full-Day Leave Application.
		Attendance was initially Absent. Delayed checkin exists.
		The scheduler must give highest priority to the approved Leave Application,
		set status to 'On Leave', link leave_application and leave_type, and clear penalty.
		"""
		test_date = self.test_date_7

		leave_type = frappe.db.get_value("Leave Type", {}, "name") or "Casual Leave"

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

		# Create approved Leave Application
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
		leave_app.insert(ignore_permissions=True)
		self.cleanup_records.append(("Leave Application", leave_app.name))

		# Delayed checkin
		self.create_checkin(
			time=f"{test_date} 09:30:00",
			shift=self.shift_name,
			shift_start=f"{test_date} 09:00:00",
			shift_end=f"{test_date} 18:00:00",
			skip_auto_attendance=1,
		)

		result = process_delayed_employee_checkins(from_date=test_date, up_to_date=test_date)
		self.assertTrue(result["success"])
		self.assertIn(att.name, result["updated_attendances"])

		updated_att = frappe.get_doc("Attendance", att.name)
		self.assertEqual(updated_att.status, "On Leave")
		self.assertEqual(updated_att.leave_application, leave_app.name)
		self.assertEqual(getattr(updated_att, "custom_penalty", 0), 0)

	def test_offshift_checkins_ignored(self):
		"""
		Scenario: Employee has check-in marked offshift = 1.
		Delayed attendance processing must ignore off-shift check-ins
		and NOT update the attendance with off-shift checkins.
		"""
		test_date = self.test_date_8

		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		# Checkin marked as offshift = 1
		self.create_checkin(
			time=f"{test_date} 22:00:00",
			shift=self.shift_name,
			offshift=1,
			skip_auto_attendance=1,
		)

		result = process_delayed_employee_checkins(from_date=test_date, up_to_date=test_date)
		self.assertTrue(result["success"])
		self.assertNotIn(att.name, result["updated_attendances"])

		# Attendance remains Absent and working hours 0
		att_reloaded = frappe.get_doc("Attendance", att.name)
		self.assertEqual(att_reloaded.status, "Absent")
		self.assertEqual(att_reloaded.working_hours, 0.0)

	def test_unassigned_shift_checkin_ignored(self):
		"""
		Scenario: Check-in has a shift that is NOT assigned to the employee
		via Shift Assignment (or default shift).
		The check-in must be ignored and not update the attendance.
		"""
		test_date = self.test_date_9

		# Create an alternate shift type not assigned to employee
		other_shift = frappe.get_doc(
			{
				"doctype": "Shift Type",
				"name": f"_Test Unassigned Shift {nowdate()}",
				"start_time": "14:00:00",
				"end_time": "22:00:00",
			}
		)
		other_shift.flags.ignore_mandatory = True
		other_shift.insert(ignore_permissions=True)
		self.cleanup_records.append(("Shift Type", other_shift.name))

		att = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": test_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
			}
		).insert(ignore_permissions=True)
		att.submit()
		self.cleanup_records.append(("Attendance", att.name))

		# Check-in belonging to the unassigned shift
		ck = self.create_checkin(
			time=f"{test_date} 14:00:00",
			shift=other_shift.name,
			shift_start=f"{test_date} 14:00:00",
			shift_end=f"{test_date} 22:00:00",
			offshift=0,
			skip_auto_attendance=1,
		)
		frappe.db.set_value(
			"Employee Checkin",
			ck.name,
			{
				"shift": other_shift.name,
				"shift_start": f"{test_date} 14:00:00",
				"shift_end": f"{test_date} 22:00:00",
				"offshift": 0,
			},
			update_modified=False,
		)

		result = process_delayed_employee_checkins(from_date=test_date, up_to_date=test_date)
		self.assertTrue(result["success"])
		self.assertNotIn(att.name, result["updated_attendances"])

		att_reloaded = frappe.get_doc("Attendance", att.name)
		self.assertEqual(att_reloaded.status, "Absent")

	def test_delayed_checkin_clears_stale_penalty(self):
		"""
		Scenario: Attendance was initially marked Absent with custom_penalty=1.
		When delayed IN and OUT punches complete the working day without late entry
		(and with no partial-day leave), custom_penalty must be cleared to 0.
		"""
		if not frappe.get_meta("Attendance").has_field("custom_penalty"):
			self.skipTest("Attendance does not have custom_penalty field.")

		test_date = self.test_date_1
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

		# Delayed punches completing full 9-hour shift on time
		self.create_checkin(
			time=f"{test_date} 09:00:00",
			shift=self.shift_name,
			skip_auto_attendance=1,
		)
		self.create_checkin(
			time=f"{test_date} 18:00:00",
			shift=self.shift_name,
			skip_auto_attendance=1,
		)

		result = process_delayed_employee_checkins(from_date=test_date, up_to_date=test_date)
		self.assertTrue(result["success"])
		self.assertIn(att.name, result["updated_attendances"])

		att_reloaded = frappe.get_doc("Attendance", att.name)
		self.assertEqual(att_reloaded.status, "Present")
		self.assertEqual(att_reloaded.late_entry, 0)
		self.assertEqual(att_reloaded.custom_penalty, 0)

	def test_last_30_days_filtering_scope(self):
		"""
		By default, process_delayed_employee_checkins processes delayed checkins
		within the last 30 days up to today and ignores records older than 30 days.
		"""
		today_date = getdate()
		recent_date = str(add_days(today_date, -10))
		old_date = str(add_days(today_date, -35))
		self.clean_test_dates([recent_date, old_date])

		att_recent = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": recent_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
				"custom_penalty": 1,
			}
		).insert(ignore_permissions=True)
		att_recent.submit()
		self.cleanup_records.append(("Attendance", att_recent.name))

		att_old = frappe.get_doc(
			{
				"doctype": "Attendance",
				"employee": self.employee,
				"attendance_date": old_date,
				"status": "Absent",
				"shift": self.shift_name,
				"working_hours": 0.0,
				"custom_penalty": 1,
			}
		).insert(ignore_permissions=True)
		att_old.submit()
		self.cleanup_records.append(("Attendance", att_old.name))

		for dt in (recent_date, old_date):
			self.create_checkin(time=f"{dt} 09:00:00", shift=self.shift_name, skip_auto_attendance=1)
			self.create_checkin(time=f"{dt} 18:00:00", shift=self.shift_name, skip_auto_attendance=1)

		result = process_delayed_employee_checkins()
		self.assertTrue(result["success"])
		self.assertIn(att_recent.name, result["updated_attendances"])
		self.assertNotIn(att_old.name, result["updated_attendances"])

		recent_reloaded = frappe.get_doc("Attendance", att_recent.name)
		self.assertEqual(recent_reloaded.status, "Present")
		if hasattr(recent_reloaded, "custom_penalty"):
			self.assertEqual(recent_reloaded.custom_penalty, 0)

		old_reloaded = frappe.get_doc("Attendance", att_old.name)
		self.assertEqual(old_reloaded.status, "Absent")

	def test_delayed_checkin_incomplete_hours_adds_penalty_reason_comment(self):
		"""
		When delayed checkins still result in incomplete working hours, penalty stays applied
		and a comment explaining the exact incomplete-hours reason is added.
		"""
		if not frappe.get_meta("Attendance").has_field("custom_penalty") or not frappe.db.exists(
			"DocType", "Artem Setting"
		):
			self.skipTest("Attendance custom_penalty or Artem Setting not available.")

		settings = frappe.get_doc("Artem Setting")
		orig_rows = [
			{
				"company": row.company,
				"apply_attendance_penalty": row.apply_attendance_penalty,
				"apply_late_entry_penalty": row.apply_late_entry_penalty,
				"allowed_late_entries_per_month": row.allowed_late_entries_per_month,
			}
			for row in (settings.get("company_wise_penalty_configuration") or [])
		]
		emp_company = frappe.db.get_value("Employee", self.employee, "company")
		settings.set(
			"company_wise_penalty_configuration",
			[
				{
					"company": emp_company,
					"apply_attendance_penalty": 1,
					"apply_late_entry_penalty": 0,
					"allowed_late_entries_per_month": 0,
				}
			],
		)
		settings.save(ignore_permissions=True)
		frappe.clear_document_cache("Artem Setting")
		try:
			test_date = self.test_date_1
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

			# 5.0 hours (< 6.0 half-day threshold)
			self.create_checkin(time=f"{test_date} 09:00:00", shift=self.shift_name, skip_auto_attendance=1)
			self.create_checkin(time=f"{test_date} 14:00:00", shift=self.shift_name, skip_auto_attendance=1)

			result = process_delayed_employee_checkins(from_date=test_date, up_to_date=test_date)
			self.assertTrue(result["success"])
			self.assertIn(att.name, result["updated_attendances"])

			att_reloaded = frappe.get_doc("Attendance", att.name)
			self.assertEqual(att_reloaded.status, "Half Day")
			self.assertEqual(att_reloaded.custom_penalty, 1)

			comments = frappe.get_all(
				"Comment",
				filters={"reference_doctype": "Attendance", "reference_name": att.name},
				pluck="content",
			)
			self.assertTrue(
				any("Minimum required working hours not completed" in c for c in comments),
				f"Expected incomplete hours comment in {comments}",
			)
		finally:
			settings = frappe.get_doc("Artem Setting")
			settings.set("company_wise_penalty_configuration", orig_rows)
			settings.save(ignore_permissions=True)
			frappe.clear_document_cache("Artem Setting")

	def test_delayed_checkin_late_entry_exceeding_limit_retains_penalty_with_comment(self):
		"""
		When working hours are completed via delayed checkins, if late_entry exceeds the
		monthly allowed limit, penalty remains applied with an explanatory comment; if within
		the monthly limit, penalty is removed with a removal comment.
		"""
		if not frappe.get_meta("Attendance").has_field("custom_penalty") or not frappe.db.exists(
			"DocType", "Artem Setting"
		):
			self.skipTest("Attendance custom_penalty or Artem Setting not available.")

		settings = frappe.get_doc("Artem Setting")
		orig_rows = [
			{
				"company": row.company,
				"apply_attendance_penalty": row.apply_attendance_penalty,
				"apply_late_entry_penalty": row.apply_late_entry_penalty,
				"allowed_late_entries_per_month": row.allowed_late_entries_per_month,
			}
			for row in (settings.get("company_wise_penalty_configuration") or [])
		]
		orig_shift = frappe.db.get_value(
			"Shift Type",
			self.shift_name,
			["enable_late_entry_marking", "late_entry_grace_period"],
			as_dict=True,
		)
		emp_company = frappe.db.get_value("Employee", self.employee, "company")
		settings.set(
			"company_wise_penalty_configuration",
			[
				{
					"company": emp_company,
					"apply_attendance_penalty": 1,
					"apply_late_entry_penalty": 1,
					"allowed_late_entries_per_month": 1,
				}
			],
		)
		settings.save(ignore_permissions=True)
		frappe.clear_document_cache("Artem Setting")
		frappe.db.set_value(
			"Shift Type",
			self.shift_name,
			{"enable_late_entry_marking": 1, "late_entry_grace_period": 0},
			update_modified=False,
		)
		frappe.clear_document_cache("Shift Type", self.shift_name)

		try:
			# Case 1: 1st late entry in month (within limit of 1) -> penalty removed
			d1 = self.test_date_1
			att1 = frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": self.employee,
					"attendance_date": d1,
					"status": "Absent",
					"shift": self.shift_name,
					"working_hours": 0.0,
					"custom_penalty": 1,
				}
			).insert(ignore_permissions=True)
			att1.submit()
			self.cleanup_records.append(("Attendance", att1.name))

			self.create_checkin(time=f"{d1} 09:30:00", shift=self.shift_name, skip_auto_attendance=1)
			self.create_checkin(time=f"{d1} 19:00:00", shift=self.shift_name, skip_auto_attendance=1)

			process_delayed_employee_checkins(from_date=d1, up_to_date=d1)

			att1_reloaded = frappe.get_doc("Attendance", att1.name)
			self.assertEqual(att1_reloaded.status, "Present")
			self.assertEqual(att1_reloaded.late_entry, 1)
			self.assertEqual(att1_reloaded.custom_penalty, 0)

			comments1 = frappe.get_all(
				"Comment",
				filters={"reference_doctype": "Attendance", "reference_name": att1.name},
				pluck="content",
			)
			self.assertTrue(
				any("Attendance penalty removed" in c for c in comments1),
				f"Expected penalty removal comment in {comments1}",
			)

			# Case 2: 2nd late entry in month (exceeds limit of 1) -> penalty stays with reason comment
			d2 = self.test_date_2
			att2 = frappe.get_doc(
				{
					"doctype": "Attendance",
					"employee": self.employee,
					"attendance_date": d2,
					"status": "Absent",
					"shift": self.shift_name,
					"working_hours": 0.0,
					"custom_penalty": 1,
				}
			).insert(ignore_permissions=True)
			att2.submit()
			self.cleanup_records.append(("Attendance", att2.name))

			self.create_checkin(time=f"{d2} 09:30:00", shift=self.shift_name, skip_auto_attendance=1)
			self.create_checkin(time=f"{d2} 19:00:00", shift=self.shift_name, skip_auto_attendance=1)

			process_delayed_employee_checkins(from_date=d2, up_to_date=d2)

			att2_reloaded = frappe.get_doc("Attendance", att2.name)
			self.assertEqual(att2_reloaded.status, "Half Day")
			self.assertEqual(att2_reloaded.late_entry, 1)
			self.assertEqual(att2_reloaded.custom_penalty, 1)

			comments2 = frappe.get_all(
				"Comment",
				filters={"reference_doctype": "Attendance", "reference_name": att2.name},
				pluck="content",
			)
			self.assertTrue(
				any(
					"Late entry exceeded monthly allowed limit" in c and "marked as Half Day" in c
					for c in comments2
				),
				f"Expected late-entry limit exceeded Half Day comment in {comments2}",
			)
		finally:
			settings = frappe.get_doc("Artem Setting")
			settings.set("company_wise_penalty_configuration", orig_rows)
			settings.save(ignore_permissions=True)
			frappe.clear_document_cache("Artem Setting")
			if orig_shift:
				frappe.db.set_value("Shift Type", self.shift_name, orig_shift, update_modified=False)
				frappe.clear_document_cache("Shift Type", self.shift_name)
