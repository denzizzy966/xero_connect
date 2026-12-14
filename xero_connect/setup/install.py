import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

ROLES = ("Xero Manager",)
DOCTYPES = {
	# doctype: field sesudah bagian Xero disisipkan
	"Sales Invoice": "remarks",
	"Purchase Invoice": "remarks",
	"Payment Entry": "remarks",
	"Journal Entry": "user_remark",
}


def _fields(after):
	ro = {"read_only": 1, "no_copy": 1, "allow_on_submit": 1, "print_hide": 1, "report_hide": 0}
	return [
		{
			"fieldname": "xero_section",
			"fieldtype": "Section Break",
			"label": "Xero",
			"insert_after": after,
			"collapsible": 1,
			"depends_on": "eval:doc.xero_sync_status",
		},
		dict(ro, fieldname="xero_sync_status", fieldtype="Data", label="Status Sinkron Xero", insert_after="xero_section", in_standard_filter=1),
		dict(ro, fieldname="xero_id", fieldtype="Data", label="Xero ID", insert_after="xero_sync_status"),
		dict(ro, fieldname="xero_number", fieldtype="Data", label="Nomor di Xero", insert_after="xero_id"),
		{"fieldname": "xero_col", "fieldtype": "Column Break", "insert_after": "xero_number"},
		dict(ro, fieldname="xero_status", fieldtype="Data", label="Status di Xero", insert_after="xero_col"),
		dict(ro, fieldname="xero_synced_at", fieldtype="Datetime", label="Terakhir Sinkron Xero", insert_after="xero_status"),
	]


def after_install():
	after_migrate()


def after_migrate():
	for role in ROLES:
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)
	create_custom_fields({dt: _fields(after) for dt, after in DOCTYPES.items()}, ignore_validate=True, update=True)
	create_custom_fields(
		{
			"Payment Entry": [
				{
					"fieldname": "xero_origin",
					"fieldtype": "Data",
					"label": "Berasal dari Xero (Payment ID)",
					"insert_after": "xero_status",
					"read_only": 1,
					"no_copy": 1,
					"print_hide": 1,
					"depends_on": "eval:doc.xero_origin",
					"search_index": 1,
				}
			]
		},
		ignore_validate=True,
		update=True,
	)
	# Xero Tenant (tabel organisasi di Settings) diganti DocType Xero Connection per Company.
	if frappe.db.exists("DocType", "Xero Tenant"):
		frappe.delete_doc("DocType", "Xero Tenant", force=True, ignore_permissions=True)
	# Redirect URI & Delivery URL mengikuti host_name situs (berubah saat pindah server/domain).
	from xero_connect.client import redirect_uri
	from xero_connect.webhook import delivery_url

	urls = {"redirect_uri": redirect_uri(), "webhook_url": delivery_url()}
	for c in frappe.get_all("Xero Connection", fields=["name", "redirect_uri", "webhook_url"]):
		if (c.redirect_uri, c.webhook_url) != (urls["redirect_uri"], urls["webhook_url"]):
			frappe.db.set_value("Xero Connection", c.name, urls, update_modified=False)
	if frappe.db.exists("DocType", "Xero Settings"):
		s = frappe.get_single("Xero Settings")

		changed = False
		# Field baru pada Single yang sudah ada tidak otomatis memakai default → isi sekali.
		for field, default in (("send_cost_center", 1),):
			if not frappe.db.exists("Singles", {"doctype": "Xero Settings", "field": field}):
				s.set(field, default)
				changed = True
		if changed:
			s.flags.ignore_mandatory = True
			s.save(ignore_permissions=True)
	frappe.db.commit()
