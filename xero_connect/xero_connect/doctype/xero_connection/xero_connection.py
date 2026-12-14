import frappe
from frappe import _
from frappe.model.document import Document


class XeroConnection(Document):
	def validate(self):
		from xero_connect.client import redirect_uri
		from xero_connect.webhook import delivery_url

		self.redirect_uri = redirect_uri()
		self.webhook_url = delivery_url()
		if not self.connection_status:
			self.connection_status = "Tidak terhubung"
		if self.has_value_changed("sandbox_mode") and not self.is_new():
			# token sandbox tidak berlaku di Xero asli (dan sebaliknya) → wajib hubungkan ulang
			self.access_token = self.refresh_token = None
			self.token_expires_at = self.connected_at = None
			self.tenant_id = self.tenant_name = self.short_code = self.base_currency = None
			self.connection_status = "Tidak terhubung"
		if self.payment_bank_account and frappe.get_cached_value("Account", self.payment_bank_account, "company") != self.company:
			frappe.throw(_("Akun {0} bukan milik {1}.").format(self.payment_bank_account, self.company))
		if self.webhook_enabled and not self.sandbox_mode and not self.get_password("webhook_key", raise_exception=False):
			frappe.throw(_("Isi Webhook Key dari developer.xero.com → Webhooks, atau matikan 'Terima Webhook'."))

	def on_update(self):
		frappe.cache.delete_value(f"xero_arap:{self.company}")
