import frappe
from frappe.model.document import Document


class XeroAccount(Document):
	def autoname(self):
		abbr = frappe.get_cached_value("Company", self.company, "abbr")
		self.name = f"{self.code or (self.account_id or '')[:8]} - {self.account_name} - {abbr}"
