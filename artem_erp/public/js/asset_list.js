// Copyright (c) 2026, Artem Healthtech and contributors
// For license information, please see license.txt
//
// Asset list view: colour indicators + custom columns

frappe.listview_settings["Asset"] = {
	// ── Columns shown in the list ────────────────────────────────────────────
	add_fields: [
		"asset_name",
		"asset_category",
		"custodian",
		"custom_employee_name",
		"location",
		"status",
		"custom_asset_status",
		"custom_warranty_expiry",
	],

	// ── Indicator colour logic ───────────────────────────────────────────────
	get_indicator(doc) {
		const today = frappe.datetime.get_today();

		// Warranty expired
		if (doc.custom_warranty_expiry && doc.custom_warranty_expiry < today) {
			return [__("Warranty Expired"), "red", "custom_warranty_expiry,<,today"];
		}

		// In Repair
		if (doc.custom_asset_status === "In Repair") {
			return [__("In Repair"), "orange", "custom_asset_status,=,In Repair"];
		}

		// Assigned (has custodian or marked Assigned)
		if (doc.custom_asset_status === "Assigned" || doc.custodian) {
			return [__("Assigned"), "green", "custom_asset_status,=,Assigned"];
		}

		// In Stock
		return [__("In Stock"), "blue", "custom_asset_status,=,In Stock"];
	},

	// ── Filters exposed in the sidebar ──────────────────────────────────────
	filters: [["Asset", "asset_category", "is", "set"]],

	// ── Dynamic specification columns when filtered by Asset Category ────────
	onload(listview) {
		_inject_spec_list_styles();
		listview._artem_spec_req_seq = 0;

		// Clear immediately if the standard asset_category filter input is cleared
		const cat_field = listview.page?.fields_dict?.asset_category;
		if (cat_field && cat_field.$input) {
			cat_field.$input.on("change", () => {
				if (!cat_field.get_value()) {
					_clear_spec_columns(listview);
				}
			});
		}
	},

	refresh(listview) {
		_sync_spec_columns(listview);
	},
};

function _inject_spec_list_styles() {
	if (document.getElementById("artem-asset-list-spec-styles")) {
		return;
	}

	const style = document.createElement("style");
	style.id = "artem-asset-list-spec-styles";
	style.textContent = `
		.frappe-list .result.artem-asset-list-has-specs {
			overflow-x: auto;
		}
		.frappe-list .result.artem-asset-list-has-specs .list-row-head,
		.frappe-list .result.artem-asset-list-has-specs .list-row {
			width: max-content;
			min-width: 100%;
		}
		.frappe-list .result.artem-asset-list-has-specs .list-row-head .level-left,
		.frappe-list .result.artem-asset-list-has-specs .list-row .level-left {
			flex: 0 0 auto;
		}
		.frappe-list .result.artem-asset-list-has-specs .list-row-col.list-subject {
			flex: 0 0 220px;
			min-width: 220px;
		}
		.frappe-list .result.artem-asset-list-has-specs .list-row-col:not(.list-subject):not(.artem-spec-col):not(.tag-col) {
			flex: 0 0 135px;
			min-width: 135px;
		}
		.frappe-list .result.artem-asset-list-has-specs .list-row-col.artem-spec-col {
			flex: 0 0 140px;
			min-width: 140px;
			max-width: 140px;
			padding-right: 10px;
		}
		.frappe-list .result.artem-asset-list-has-specs .list-row-head .level-right,
		.frappe-list .result.artem-asset-list-has-specs .list-row .level-right {
			flex: 0 0 auto;
			min-width: 90px;
			margin-left: auto;
		}
		.frappe-list .result.artem-asset-list-has-specs .artem-spec-header {
			font-weight: 600;
			color: var(--text-muted);
		}
		.frappe-list .result.artem-asset-list-has-specs .artem-spec-empty {
			color: var(--text-light);
		}
	`;
	document.head.appendChild(style);
}

function _get_active_asset_category(listview) {
	const area_filters = listview.filter_area ? listview.filter_area.get() : [];
	const cat_filters = area_filters.filter((f) => f && f[1] === "asset_category");

	if (cat_filters.length > 0) {
		if (cat_filters.length !== 1) {
			return null;
		}
		const [, , operator, value] = cat_filters[0];
		if (operator === "=" && typeof value === "string" && value.trim()) {
			return value.trim();
		}
		return null;
	}

	const std_val = listview.page?.fields_dict?.asset_category?.get_value?.();
	if (typeof std_val === "string" && std_val.trim()) {
		return std_val.trim();
	}

	return null;
}

function _clear_spec_columns(listview) {
	if (!listview || !listview.$result) {
		return;
	}
	listview.$result.removeClass("artem-asset-list-has-specs");
	listview.$result.find(".artem-spec-col").remove();
}

function _sync_spec_columns(listview) {
	if (!listview || !listview.$result) {
		return;
	}

	const asset_category = _get_active_asset_category(listview);
	if (!asset_category) {
		listview._artem_spec_req_seq = (listview._artem_spec_req_seq || 0) + 1;
		_clear_spec_columns(listview);
		return;
	}

	const rows = listview.data || [];
	if (!rows.length) {
		listview._artem_spec_req_seq = (listview._artem_spec_req_seq || 0) + 1;
		_clear_spec_columns(listview);
		return;
	}

	const asset_names = rows.map((d) => d.name).filter(Boolean);
	const req_seq = (listview._artem_spec_req_seq = (listview._artem_spec_req_seq || 0) + 1);

	frappe.call({
		method: "artem_erp.override.asset.get_category_specifications_for_list",
		args: {
			asset_category,
			asset_names,
		},
		callback(r) {
			// Race condition guard: ignore stale responses
			if (req_seq !== listview._artem_spec_req_seq) {
				return;
			}
			if (_get_active_asset_category(listview) !== asset_category) {
				_clear_spec_columns(listview);
				return;
			}

			const payload = r.message || {};
			const columns = payload.columns || [];
			const values = payload.values || {};

			if (!columns.length) {
				_clear_spec_columns(listview);
				return;
			}

			_render_spec_columns(listview, columns, values);
		},
	});
}

function _render_spec_columns(listview, columns, values) {
	_clear_spec_columns(listview);
	listview.$result.addClass("artem-asset-list-has-specs");

	const $header_left = listview.$result.find(".list-row-head .level-left.list-header-subject");
	if ($header_left.length) {
		columns.forEach((col) => {
			const spec_name = col.spec_name || "";
			const escaped_label = frappe.utils.escape_html(spec_name);
			$header_left.append(
				`<div class="list-row-col hidden-xs ellipsis artem-spec-col artem-spec-header" title="${escaped_label}">${escaped_label}</div>`
			);
		});
	}

	const $row_containers = listview.$result.find(".list-row-container");
	$row_containers.each((idx, el) => {
		const $container = $(el);
		if ($container.find(".list-row-head").length) {
			return;
		}

		const $row_left = $container.find(".list-row .level-left");
		if (!$row_left.length) {
			return;
		}

		const raw_name = $container.find(".list-row-checkbox").attr("data-name");
		let asset_name = raw_name ? decodeURIComponent(raw_name) : "";
		if (!asset_name && listview.data && listview.data[idx - 1]) {
			asset_name = listview.data[idx - 1].name;
		}

		const asset_specs = values[asset_name] || {};
		columns.forEach((col) => {
			const spec_name = col.spec_name || "";
			const raw_val = asset_specs[spec_name];
			const has_val =
				raw_val !== undefined && raw_val !== null && String(raw_val).trim() !== "";

			if (has_val) {
				const escaped_val = frappe.utils.escape_html(String(raw_val));
				$row_left.append(
					`<div class="list-row-col hidden-xs ellipsis artem-spec-col" title="${escaped_val}"><span class="ellipsis">${escaped_val}</span></div>`
				);
			} else {
				$row_left.append(
					`<div class="list-row-col hidden-xs ellipsis artem-spec-col artem-spec-empty" title="${__(
						"Not set"
					)}">&mdash;</div>`
				);
			}
		});
	});
}
