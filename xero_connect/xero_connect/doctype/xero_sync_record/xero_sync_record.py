from frappe.model.document import Document


class XeroSyncRecord(Document):
	def autoname(self):
		self.name = record_name(self.reference_doctype, self.reference_name)


PREFIX = {"Sales Invoice": "SI", "Purchase Invoice": "PI", "Payment Entry": "PE", "Journal Entry": "JE"}


def record_name(doctype, name):
	return f"{PREFIX.get(doctype, doctype)}-{name}"
