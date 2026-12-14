import frappe
from frappe import _
from frappe.model.document import Document


class XeroTrackingOption(Document):
	def autoname(self):
		abbr = frappe.get_cached_value("Company", self.company, "abbr")
		self.name = f"{self.category_name}: {self.option_name} - {abbr}"
