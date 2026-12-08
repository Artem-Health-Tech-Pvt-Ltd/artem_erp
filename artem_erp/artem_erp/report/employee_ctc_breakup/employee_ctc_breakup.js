// Copyright (c) 2026, Artem HealthTech and contributors
// For license information, please see license.txt

frappe.query_reports["Employee CTC Breakup"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			reqd: 1,
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "employee",
			label: __("Employee"),
			fieldtype: "Link",
			options: "Employee",
			reqd: 1,
			get_query: function () {
				let company = frappe.query_report.get_filter_value("company");
				return {
					filters: {
						company: company,
					},
				};
			},
			on_change: function () {
				let employee = frappe.query_report.get_filter_value("employee");
				frappe.query_report.set_filter_value("salary_structure_assignment", "");
				if (!employee) return;
				frappe.db
					.get_list("Salary Structure Assignment", {
						filters: { employee: employee, docstatus: 1 },
						fields: ["name"],
						order_by: "from_date desc",
						limit: 1,
					})
					.then(function (result) {
						if (frappe.query_report.get_filter_value("salary_structure_assignment"))
							return;
						frappe.query_report.set_filter_value(
							"salary_structure_assignment",
							(result[0] && result[0].name) || ""
						);
					});
			},
		},
		{
			fieldname: "salary_structure_assignment",
			label: __("Salary Structure Assignment"),
			fieldtype: "Link",
			options: "Salary Structure Assignment",
			reqd: 1,
			get_query: function () {
				let employee = frappe.query_report.get_filter_value("employee");
				if (!employee) return;
				return {
					filters: {
						employee: employee,
						docstatus: 1,
					},
					order_by: "from_date desc",
				};
			},
		},
	],
	onload: async function (report) {
		if (report.get_filter_value("employee")) return;

		const r = await frappe.db.get_value("Employee", { user_id: frappe.session.user }, [
			"name",
			"company",
		]);
		const employee = r?.message;
		if (!employee?.name) return;

		report._no_refresh = true;
		if (employee.company) {
			const company_filter = report.get_filter("company");
			if (company_filter) {
				await company_filter.set_value(employee.company);
			}
		}

		const employee_filter = report.get_filter("employee");
		if (employee_filter) {
			await employee_filter.set_value(employee.name);
		}
		report._no_refresh = true;
	},
	formatter: function (value, row, column, data, default_formatter) {
		if (column.fieldname === "per_cycle" && data?.is_additional_salary) {
			return "";
		}
		value = default_formatter(value, row, column, data);
		if (data?.bold && value) value = `<strong>${value}</strong>`;
		if (column.fieldname == "type" && value) {
			let indicator_color = value === "Fixed" ? "blue" : "orange";
			value = `<span class="indicator-pill no-indicator-dot ${indicator_color}">${value}</span>`;
		}
		return value;
	},
};
