import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	doctype = "Leave Application"

	fields = [
		"custom_partial_day_section",
		"custom_is_partial_day_leave",
		"custom_partial_day_type",
		"custom_partial_day_duration",
		"custom_partial_day_col_break",
		"custom_shift",
		"custom_adjusted_time",
	]

	# Delete existing custom fields
	for fieldname in fields:
		if frappe.db.exists(
			"Custom Field",
			{"dt": doctype, "fieldname": fieldname},
		):
			frappe.delete_doc(
				"Custom Field",
				frappe.db.get_value(
					"Custom Field",
					{"dt": doctype, "fieldname": fieldname},
				),
				force=True,
			)

	frappe.db.commit()

	# Recreate custom fields
	custom_fields = {
		doctype: [
			{
				"fieldname": "custom_partial_day_section",
				"fieldtype": "Section Break",
				"label": "Partial Day Details",
				"insert_after": "leave_balance",
				"depends_on": "eval:doc.custom_is_partial_day_leave",
			},
			{
				"fieldname": "custom_is_partial_day_leave",
				"label": "Is Partial Day Leave",
				"fieldtype": "Check",
				"insert_after": "custom_partial_day_section",
				"read_only": 1,
				"hidden": 1,
			},
			{
				"fieldname": "custom_partial_day_type",
				"label": "Partial Day Type",
				"fieldtype": "Select",
				"options": "\nLate Arrival\nEarly Exit",
				"insert_after": "custom_is_partial_day_leave",
				"depends_on": "eval:doc.custom_is_partial_day_leave",
				"mandatory_depends_on": "eval:doc.custom_is_partial_day_leave",
			},
			{
				"fieldname": "custom_partial_day_duration",
				"label": "Partial Day Duration (Minutes)",
				"fieldtype": "Int",
				"insert_after": "custom_partial_day_type",
				"depends_on": "eval:doc.custom_is_partial_day_leave",
				"mandatory_depends_on": "eval:doc.custom_is_partial_day_leave",
			},
			{
				"fieldname": "custom_partial_day_col_break",
				"fieldtype": "Column Break",
				"insert_after": "custom_partial_day_duration",
				"depends_on": "eval:doc.custom_is_partial_day_leave",
			},
			{
				"fieldname": "custom_shift",
				"label": "Shift",
				"fieldtype": "Link",
				"options": "Shift Type",
				"insert_after": "custom_partial_day_col_break",
				"read_only": 1,
				"depends_on": "eval:doc.custom_is_partial_day_leave",
			},
			{
				"fieldname": "custom_adjusted_time",
				"label": "Adjusted Time",
				"fieldtype": "Time",
				"insert_after": "custom_shift",
				"read_only": 1,
				"depends_on": "eval:doc.custom_is_partial_day_leave",
			},
		],
	}

	create_custom_fields(
		custom_fields,
		update=True,
	)

	frappe.clear_cache(doctype=doctype)
