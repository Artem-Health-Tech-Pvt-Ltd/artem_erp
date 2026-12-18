# Copyright (c) 2026, Artem Healthtech and contributors
# For license information, please see license.txt

from frappe.model.document import Document
from frappe.utils import flt

try:
	from erpnext.assets.doctype.asset_repair.asset_repair import AssetRepair
except ImportError:
	AssetRepair = Document


class CustomAssetRepair(AssetRepair):
	"""Allows direct entry of repair_cost without requiring Repair Purchase Invoices."""

	def calculate_repair_cost(self):
		if self.get("invoices"):
			self.repair_cost = sum(flt(pi.repair_cost) for pi in self.invoices)
		else:
			self.repair_cost = flt(self.repair_cost)

	def calculate_total_repair_cost(self):
		self.total_repair_cost = flt(self.repair_cost) + flt(self.get("consumed_items_cost"))

	def get_gl_entries_for_repair_cost(self, gl_entries, fixed_asset_account):
		if not self.get("invoices"):
			return
		super().get_gl_entries_for_repair_cost(gl_entries, fixed_asset_account)
