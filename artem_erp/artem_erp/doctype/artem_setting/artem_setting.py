# Copyright (c) 2026, Artem Healthtech and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint


class ArtemSetting(Document):
	def validate(self):
		self.validate_attendance_lock_reminder_day()
		self.validate_company_wise_penalty_configuration()

	def validate_attendance_lock_reminder_day(self):
		if self.attendance_lock_reminder_day is not None and self.attendance_lock_reminder_day != "":
			day = cint(self.attendance_lock_reminder_day)
			if day < 1 or day > 31:
				frappe.throw(_("Attendance Lock Reminder Day must be between 1 and 31."))

	def validate_company_wise_penalty_configuration(self):
		seen_companies = set()
		for row in self.get("company_wise_penalty_configuration") or []:
			if row.company:
				if row.company in seen_companies:
					frappe.throw(
						_("Duplicate Company {0} in Company-wise Penalty Configuration.").format(row.company)
					)
				seen_companies.add(row.company)
			if cint(row.allowed_late_entries_per_month) < 0:
				frappe.throw(_("Allowed Late Entries Per Month cannot be negative."))
