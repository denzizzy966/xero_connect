import frappe
from frappe import _
from frappe.model.document import Document


class XeroAccountMap(Document):
	def autoname(self):
		self.name = self.erp_account

	def validate(self):
		if frappe.get_cached_value("Account", self.erp_account, "company") != self.company:
			frappe.throw(_("Akun {0} bukan milik {1}.").format(self.erp_account, self.company))
		if self.xero_account and frappe.db.get_value("Xero Account", self.xero_account, "company") != self.company:
			frappe.throw(_("Akun Xero {0} bukan milik organisasi {1}.").format(self.xero_account, self.company))
