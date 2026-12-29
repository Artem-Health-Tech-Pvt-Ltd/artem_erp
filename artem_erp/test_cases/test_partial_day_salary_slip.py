# Copyright (c) 2026, Artem Healthtech and Contributors
# See license.txt

from datetime import date
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from artem_erp.override.salary_slip import CustomSalarySlip


class TestPartialDaySalarySlip(IntegrationTestCase):
	"""Tests for Salary Slip attendance calculation when Absent rows carry Partial day leave_type."""

	def _make_slip(self):
		slip = frappe.new_doc("Salary Slip")
		slip.employee = "TEST-EMP-0001"
		slip.start_date = "2026-10-01"
		slip.actual_end_date = "2026-10-31"
		return slip

	def test_absent_with_partial_day_leave_type_counts_as_absent_without_key_error(self):
		slip = self._make_slip()
		self.assertIsInstance(slip, CustomSalarySlip)

		leave_type_map = {
			"Leave Without Pay": {
				"name": "Leave Without Pay",
				"is_lwp": 1,
				"is_ppl": 0,
				"fraction_of_daily_salary_per_leave": 0.0,
				"include_holiday": 0,
			}
		}
		attendance_details = [
			frappe._dict(
				{
					"attendance_date": date(2026, 10, 13),
					"status": "Absent",
					"leave_type": "Partial day",
					"half_day_status": None,
				}
			),
			frappe._dict(
				{
					"attendance_date": date(2026, 10, 14),
					"status": "Absent",
					"leave_type": None,
					"half_day_status": None,
				}
			),
			frappe._dict(
				{
					"attendance_date": date(2026, 10, 15),
					"status": "On Leave",
					"leave_type": "Leave Without Pay",
					"half_day_status": None,
				}
			),
			frappe._dict(
				{
					"attendance_date": date(2026, 10, 16),
					"status": "Half Day",
					"leave_type": "Partial day",
					"half_day_status": None,
				}
			),
		]

		with (
			patch.object(slip, "get_leave_type_map", return_value=leave_type_map),
			patch.object(slip, "get_employee_attendance", return_value=attendance_details),
		):
			lwp, absent = slip.calculate_lwp_ppl_and_absent_days_based_on_attendance(
				holidays=[],
				daily_wages_fraction_for_half_day=0.5,
				consider_marked_attendance_on_holidays=0,
			)

		self.assertEqual(absent, 2)
		self.assertEqual(lwp, 1)

	def test_absent_with_partial_day_leave_type_on_holiday_is_skipped(self):
		slip = self._make_slip()
		leave_type_map = {}
		attendance_details = [
			frappe._dict(
				{
					"attendance_date": date(2026, 10, 11),
					"status": "Absent",
					"leave_type": "Partial day",
					"half_day_status": None,
				}
			)
		]

		with (
			patch.object(slip, "get_leave_type_map", return_value=leave_type_map),
			patch.object(slip, "get_employee_attendance", return_value=attendance_details),
		):
			lwp, absent = slip.calculate_lwp_ppl_and_absent_days_based_on_attendance(
				holidays=[date(2026, 10, 11)],
				daily_wages_fraction_for_half_day=0.5,
				consider_marked_attendance_on_holidays=0,
			)

		self.assertEqual(absent, 0)
		self.assertEqual(lwp, 0)
