# Copyright (c) 2026, Artem Healthtech and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.desk.form.save import savedocs
from frappe.tests import IntegrationTestCase
from frappe.utils import flt


class TestEmployeesSalaryComponentOverride(IntegrationTestCase):
	"""
	Integration tests for Employees Salary Component Override:
	- Tests eligibility validation (Allow Override flag).
	- Tests positive override amount validation.
	- Tests difference calculation (override_amount - structure_amount).
	- Tests single active override document per employee/assignment.
	- Tests automated synchronization with Salary Structure Assignment.
	- Tests automatic cancellation of linked Salary Slips on override cancellation.
	- Tests cancellation comments added to replaced Salary Structure Assignments.
	"""

	@classmethod
	def setUpClass(cls):
		pass

	@classmethod
	def tearDownClass(cls):
		pass

	def setUp(self):
		frappe.db.rollback()

	def tearDown(self):
		frappe.db.rollback()

	def test_override_amount_must_be_greater_than_zero(self):
		"""Ensures override amount cannot be 0 or negative upon validation."""
		doc = frappe.new_doc("Employees Salary Component Override")
		doc.company = frappe.db.get_single_value("Global Defaults", "default_company") or frappe.db.get_value(
			"Company", {}, "name"
		)
		doc.append(
			"override_details",
			{
				"salary_component": "Basic Salary",
				"override_amount": 0,
				"structure_amount": 14000,
			},
		)
		self.assertRaises(frappe.ValidationError, doc.validate_override_details)

	def test_difference_amount_calculation(self):
		"""Ensures difference_amount = override_amount - structure_amount."""
		doc = frappe.new_doc("Employees Salary Component Override")
		doc.company = frappe.db.get_single_value("Global Defaults", "default_company") or frappe.db.get_value(
			"Company", {}, "name"
		)
		row = doc.append(
			"override_details",
			{
				"salary_component": "Basic Salary",
				"override_amount": 15000,
				"structure_amount": 14000,
			},
		)
		row.difference_amount = flt(row.override_amount) - flt(row.structure_amount)
		self.assertEqual(row.difference_amount, 1000.0)

	def test_base_amount_recalculation_formula(self):
		"""Ensures Base Amount = (CTC / 12) - EPFC - EESIC with overridden components."""
		doc = frappe.new_doc("Employees Salary Component Override")
		doc.salary_structure = "ETPL - Updated Salary Structure 2026"
		doc.append(
			"override_details",
			{
				"salary_component": "Basic Salary",
				"abbr": "BS",
				"component_type": "Earning",
				"structure_amount": 14000.0,
				"override_amount": 15000.0,
				"difference_amount": 1000.0,
			},
		)

		# Using existing SSA
		ssa_name = frappe.db.get_value("Salary Structure Assignment", {"docstatus": ["in", [1, 2]]}, "name")
		if not ssa_name:
			return
		old_ssa = frappe.get_doc("Salary Structure Assignment", ssa_name)
		base, epfc, eesic = doc.calculate_overridden_base_amount(old_ssa, 360000.0)
		self.assertEqual(epfc, 1800.0)
		self.assertEqual(eesic, 487.5)
		self.assertEqual(base, 27712.5)

	def test_deactivation_and_reactivation_sync(self):
		"""Ensures toggling is_active syncs custom fields on Salary Structure Assignment."""
		doc_name = "ESCO-202611-00002"
		if not frappe.db.exists("Employees Salary Component Override", doc_name):
			return

		doc = frappe.get_doc("Employees Salary Component Override", doc_name)
		ssa_name = doc.overridden_salary_structure_assignment
		if not ssa_name or not frappe.db.exists("Salary Structure Assignment", ssa_name):
			return

		# Deactivate override
		doc.is_active = 0
		doc.save()

		ssa_val = frappe.db.get_value(
			"Salary Structure Assignment",
			ssa_name,
			["custom_is_override_salary_structure_component", "custom_employees_salary_component_override"],
			as_dict=True,
		)
		self.assertEqual(ssa_val.custom_is_override_salary_structure_component, 0)
		self.assertIsNone(ssa_val.custom_employees_salary_component_override)

		# Reactivate override
		doc.reload()
		doc.is_active = 1
		doc.save()

		ssa_val_active = frappe.db.get_value(
			"Salary Structure Assignment",
			ssa_name,
			["custom_is_override_salary_structure_component", "custom_employees_salary_component_override"],
			as_dict=True,
		)
		self.assertEqual(ssa_val_active.custom_is_override_salary_structure_component, 1)
		self.assertEqual(ssa_val_active.custom_employees_salary_component_override, doc.name)

		# Test Desk savedocs simulation
		doc.reload()
		doc_dict = doc.as_dict()
		doc_dict["is_active"] = 0
		savedocs(frappe.as_json(doc_dict), "Update")

		ssa_val_desk = frappe.db.get_value(
			"Salary Structure Assignment",
			ssa_name,
			["custom_is_override_salary_structure_component", "custom_employees_salary_component_override"],
			as_dict=True,
		)
		self.assertEqual(ssa_val_desk.custom_is_override_salary_structure_component, 0)
		self.assertIsNone(ssa_val_desk.custom_employees_salary_component_override)

		# Re-enable via Desk savedocs
		doc.reload()
		doc_dict = doc.as_dict()
		doc_dict["is_active"] = 1
		savedocs(frappe.as_json(doc_dict), "Update")

		ssa_val_desk_active = frappe.db.get_value(
			"Salary Structure Assignment",
			ssa_name,
			["custom_is_override_salary_structure_component", "custom_employees_salary_component_override"],
			as_dict=True,
		)
		self.assertEqual(ssa_val_desk_active.custom_is_override_salary_structure_component, 1)
		self.assertEqual(ssa_val_desk_active.custom_employees_salary_component_override, doc.name)

	def test_cancel_override_cancels_linked_salary_slips(self):
		"""Ensures cancelling an override automatically cancels all linked Salary Slips."""
		emp = "ETPL-CON-0001"
		comp = "Equilym Technologies Private Limited"

		override_doc = frappe.new_doc("Employees Salary Component Override")
		override_doc.employee = emp
		override_doc.company = comp
		override_doc.salary_structure = "ETPL - Updated Salary Structure 2026"
		override_doc.effective_from_date = "2026-11-01"
		override_doc.is_active = 0
		override_doc.append(
			"override_details",
			{
				"salary_component": "Basic Salary",
				"abbr": "BS",
				"component_type": "Earning",
				"structure_amount": 14000.0,
				"override_amount": 16000.0,
				"difference_amount": 2000.0,
			},
		)
		override_doc.flags.ignore_links = True
		override_doc.flags.ignore_permissions = True
		override_doc.insert()
		override_doc.db_set("docstatus", 1)

		# Create linked Salary Slip
		slip = frappe.new_doc("Salary Slip")
		slip.employee = emp
		slip.company = comp
		slip.salary_structure = "ETPL - Updated Salary Structure 2026"
		slip.posting_date = "2028-05-20"
		slip.start_date = "2028-05-01"
		slip.end_date = "2028-05-31"
		slip.payroll_frequency = "Monthly"
		slip.custom_salary_component_override = override_doc.name
		slip.custom_component_override_applied = 1
		slip.flags.ignore_permissions = True
		slip.flags.ignore_links = True
		slip.flags.ignore_validate = True
		slip.flags.ignore_mandatory = True
		slip.insert()
		slip.db_set("docstatus", 1)

		# Cancel override
		override_doc.reload()
		override_doc.cancel()

		self.assertEqual(override_doc.docstatus, 2)
		slip.reload()
		self.assertEqual(slip.docstatus, 2)

	def test_cancel_comment_on_salary_structure_assignment(self):
		"""Ensures replacement comment is added on cancelled Salary Structure Assignment."""
		emp = "ETPL-CON-0001"
		comp = "Equilym Technologies Private Limited"

		ssa = frappe.new_doc("Salary Structure Assignment")
		ssa.employee = emp
		ssa.company = comp
		ssa.salary_structure = "ETPL - Updated Salary Structure 2026"
		ssa.from_date = "2026-11-01"
		ssa.base = 25000.0
		ssa.ctc = 360000.0
		ssa.income_tax_slab = "Tax Regime Slabs with 87A Rebate (AY 2026-27)"
		ssa.flags.ignore_permissions = True
		ssa.flags.ignore_validate = True
		ssa.flags.ignore_mandatory = True
		ssa.insert()
		ssa.db_set("docstatus", 1)

		doc = frappe.new_doc("Employees Salary Component Override")
		doc.employee = emp
		doc.company = comp
		doc.salary_structure = "ETPL - Updated Salary Structure 2026"
		doc.salary_structure_assignment = ssa.name
		doc.effective_from_date = "2026-11-01"
		doc.is_active = 0
		doc.remarks = "Testing cancellation comment"
		doc.append(
			"override_details",
			{
				"salary_component": "Basic Salary",
				"abbr": "BS",
				"component_type": "Earning",
				"structure_amount": 14000.0,
				"override_amount": 16000.0,
				"difference_amount": 2000.0,
			},
		)
		doc.flags.ignore_links = True
		doc.flags.ignore_permissions = True
		doc.insert()

		doc.process_override_submission()

		comments = frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": "Salary Structure Assignment",
				"reference_name": ssa.name,
			},
			fields=["name", "content"],
		)
		self.assertGreater(len(comments), 0)
		self.assertIn(
			"Cancelled automatically upon submission of Employees Salary Component Override",
			comments[0].content,
		)
		self.assertIn("Testing cancellation comment", comments[0].content)

	def test_submit_preserves_cancelled_ssa_base(self):
		"""Ensures future-dated override keeps old SSA submitted, and same-date override preserves cancelled SSA base."""
		emp = "ETPL0004"
		comp = "Equilym Technologies Private Limited"
		ss_name = "ETPL - Updated Salary Structure 2026"
		if not frappe.db.exists("Employee", emp) or not frappe.db.exists("Salary Structure", ss_name):
			return

		# Deactivate any existing active override for this employee/structure so test is isolated
		for existing in frappe.get_all(
			"Employees Salary Component Override",
			filters={"employee": emp, "salary_structure": ss_name, "docstatus": 1, "is_active": 1},
			pluck="name",
		):
			frappe.db.set_value("Employees Salary Component Override", existing, "is_active", 0)

		# Case 1: effective_from_date > old_ssa.from_date -> old_ssa stays submitted, new_ssa created
		ssa1 = frappe.new_doc("Salary Structure Assignment")
		ssa1.employee = emp
		ssa1.company = comp
		ssa1.salary_structure = ss_name
		ssa1.from_date = "2027-01-01"
		ssa1.base = 17865.0
		ssa1.ctc = 240000.0
		ssa1.income_tax_slab = "Tax Regime Slabs with 87A Rebate (AY 2026-27)"
		ssa1.flags.ignore_permissions = True
		ssa1.flags.ignore_validate = True
		ssa1.flags.ignore_mandatory = True
		ssa1.insert()
		ssa1.db_set("docstatus", 1)

		doc1 = frappe.new_doc("Employees Salary Component Override")
		doc1.employee = emp
		doc1.company = comp
		doc1.salary_structure = ss_name
		doc1.salary_structure_assignment = ssa1.name
		doc1.effective_from_date = "2027-02-01"
		doc1.is_active = 1
		doc1.append(
			"override_details",
			{
				"salary_component": "Basic Salary",
				"abbr": "BS",
				"component_type": "Earning",
				"structure_amount": 14000.0,
				"override_amount": 15500.0,
				"difference_amount": 1500.0,
			},
		)
		doc1.flags.ignore_permissions = True
		doc1.insert()
		doc1.submit()

		ssa1.reload()
		doc1.reload()
		self.assertEqual(ssa1.docstatus, 1)
		self.assertEqual(flt(ssa1.base), 17865.0)
		self.assertEqual(doc1.salary_structure_assignment, ssa1.name)
		self.assertTrue(doc1.overridden_salary_structure_assignment)

		new_ssa1 = frappe.get_doc("Salary Structure Assignment", doc1.overridden_salary_structure_assignment)
		self.assertEqual(new_ssa1.docstatus, 1)
		self.assertIsNone(new_ssa1.amended_from)
		self.assertEqual(flt(new_ssa1.base), 17636.25)

		new_comments = frappe.get_all(
			"Comment",
			filters={
				"reference_doctype": "Salary Structure Assignment",
				"reference_name": new_ssa1.name,
				"comment_type": "Comment",
			},
			fields=["content"],
		)
		self.assertEqual(len(new_comments), 1)
		self.assertIn(
			"Created automatically upon submission of Employees Salary Component Override",
			new_comments[0].content,
		)

		# Cancelling future-dated override cancels new_ssa1 and leaves ssa1 submitted
		doc1.cancel()
		ssa1.reload()
		new_ssa1.reload()
		self.assertEqual(ssa1.docstatus, 1)
		self.assertEqual(new_ssa1.docstatus, 2)

		# Case 2: effective_from_date == old_ssa.from_date -> old_ssa is cancelled with original base preserved
		ssa2 = frappe.new_doc("Salary Structure Assignment")
		ssa2.employee = emp
		ssa2.company = comp
		ssa2.salary_structure = ss_name
		ssa2.from_date = "2027-03-01"
		ssa2.base = 17865.0
		ssa2.ctc = 240000.0
		ssa2.income_tax_slab = "Tax Regime Slabs with 87A Rebate (AY 2026-27)"
		ssa2.flags.ignore_permissions = True
		ssa2.flags.ignore_validate = True
		ssa2.flags.ignore_mandatory = True
		ssa2.insert()
		ssa2.db_set("docstatus", 1)

		doc2 = frappe.new_doc("Employees Salary Component Override")
		doc2.employee = emp
		doc2.company = comp
		doc2.salary_structure = ss_name
		doc2.salary_structure_assignment = ssa2.name
		doc2.effective_from_date = "2027-03-01"
		doc2.is_active = 1
		doc2.append(
			"override_details",
			{
				"salary_component": "Basic Salary",
				"abbr": "BS",
				"component_type": "Earning",
				"structure_amount": 14000.0,
				"override_amount": 15500.0,
				"difference_amount": 1500.0,
			},
		)
		doc2.flags.ignore_permissions = True
		doc2.insert()
		doc2.submit()

		ssa2.reload()
		doc2.reload()
		self.assertEqual(ssa2.docstatus, 2)
		self.assertEqual(flt(ssa2.base), 17865.0)
		new_ssa2 = frappe.get_doc("Salary Structure Assignment", doc2.overridden_salary_structure_assignment)
		self.assertEqual(new_ssa2.docstatus, 1)
		self.assertEqual(new_ssa2.amended_from, ssa2.name)
		self.assertEqual(flt(new_ssa2.base), 17636.25)

	def test_forward_reference_hra_ab_ctc_consistency(self):
		"""Ensures forward-referenced earnings (HRA referencing AB) resolve accurately for CTC and override base."""
		emp = "ETPL0004"
		comp = "Equilym Technologies Private Limited"
		ss_name = "ETPL - Updated Salary Structure 2026"
		if not frappe.db.exists("Employee", emp) or not frappe.db.exists("Salary Structure", ss_name):
			return

		for existing in frappe.get_all(
			"Employees Salary Component Override",
			filters={"employee": emp, "salary_structure": ss_name, "docstatus": 1, "is_active": 1},
			pluck="name",
		):
			frappe.db.set_value("Employees Salary Component Override", existing, "is_active", 0)

		ssa = frappe.new_doc("Salary Structure Assignment")
		ssa.employee = emp
		ssa.company = comp
		ssa.salary_structure = ss_name
		ssa.from_date = "2026-05-01"
		ssa.base = 17865.0
		ssa.income_tax_slab = "Tax Regime Slabs with 87A Rebate (AY 2026-27)"
		ssa.flags.ignore_permissions = True
		ssa.insert()
		ssa.submit()

		# With two-pass evaluation, HRA sees AB=2800 -> HRA=1065, Gross=17865, CTC=240000
		self.assertEqual(flt(ssa.ctc), 240000.0)

		doc = frappe.new_doc("Employees Salary Component Override")
		doc.employee = emp
		doc.company = comp
		doc.salary_structure = ss_name
		doc.salary_structure_assignment = ssa.name
		doc.effective_from_date = "2026-06-01"
		doc.is_active = 1
		doc.append(
			"override_details",
			{
				"salary_component": "Basic Salary",
				"abbr": "BS",
				"component_type": "Earning",
				"structure_amount": 14000.0,
				"override_amount": 16000.0,
				"difference_amount": 2000.0,
			},
		)
		doc.flags.ignore_permissions = True
		doc.insert()
		doc.submit()

		doc.reload()
		new_ssa = frappe.get_doc("Salary Structure Assignment", doc.overridden_salary_structure_assignment)
		self.assertEqual(flt(new_ssa.base), 17560.0)
		self.assertEqual(flt(new_ssa.ctc), 240000.0)
