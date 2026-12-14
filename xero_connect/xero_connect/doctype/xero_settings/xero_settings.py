from frappe.model.document import Document


class XeroSettings(Document):
	def validate(self):
		from xero_connect.tasks import validate_cron

		if self.sync_cron:
			validate_cron(self.sync_cron)
