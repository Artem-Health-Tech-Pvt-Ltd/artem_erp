// Copyright (c) 2026, Artem Healthtech and contributors
// For license information, please see license.txt

frappe.ui.form.on("Asset Repair", {
	onload(frm) {
		_simplify_asset_repair_form(frm);
	},

	refresh(frm) {
		_simplify_asset_repair_form(frm);
	},

	repair_cost(frm) {
		frm.set_value("total_repair_cost", flt(frm.doc.repair_cost));
	},
});

function _simplify_asset_repair_form(frm) {
	const hidden_fields = [
		"invoices",
		"stock_consumption_details_section",
		"stock_items",
		"consumed_items_cost",
		"capitalizations_section",
		"capitalize_repair_cost",
		"total_repair_cost",
		"increase_in_asset_life",
		"accounting_dimensions_section",
		"cost_center",
		"project",
	];

	hidden_fields.forEach((fn) => {
		frm.set_df_property(fn, "hidden", 1);
		frm.set_df_property(fn, "mandatory_depends_on", "");
		frm.toggle_display(fn, false);
	});

	frm.set_df_property("repair_cost", "read_only", 0);
	frm.set_df_property("repair_cost", "label", __("Cost for Repair"));
	frm.toggle_display("repair_cost", true);

	if (frm.fields_dict.custom_repair_bill) {
		frm.set_df_property("custom_repair_bill", "hidden", 0);
		frm.toggle_display("custom_repair_bill", true);
	}
}
