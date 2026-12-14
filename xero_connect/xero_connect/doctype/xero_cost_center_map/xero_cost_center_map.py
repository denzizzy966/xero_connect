import frappe
from frappe import _
from frappe.model.document import Document


class XeroCostCenterMap(Document):
	def autoname(self):
		self.name = self.cost_center

	def validate(self):
		if frappe.get_cached_value("Cost Center", self.cost_center, "company") != self.company:
			frappe.throw(_("Cost Center {0} bukan milik {1}.").format(self.cost_center, self.company))
