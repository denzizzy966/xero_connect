app_name = "xero_connect"
app_title = "Xero Connect"
app_publisher = "RMI"
app_description = "Konektor ERPNext → Xero: invoice, bill, pembayaran, jurnal, mapping COA, dashboard sinkron & AR/AP"
app_email = "denzizzy966@gmail.com"
app_license = "mit"
required_apps = ["erpnext"]

add_to_apps_screen = [
	{
		"name": "xero_connect",
		"logo": "/assets/xero_connect/xero.svg",
		"title": "Xero Connect",
		"route": "/app/xero-dashboard",
		"has_permission": "xero_connect.api.has_app_permission",
	}
]

after_install = "xero_connect.setup.install.after_install"
after_migrate = "xero_connect.setup.install.after_migrate"

# Tombol & status Xero di form dokumen yang disinkron.
doctype_js = {
	"Sales Invoice": "public/js/xero_form.js",
	"Purchase Invoice": "public/js/xero_form.js",
	"Payment Entry": "public/js/xero_form.js",
	"Journal Entry": "public/js/xero_form.js",
}

doc_events = {
	dt: {
		"on_submit": "xero_connect.sync.on_submit",
		"on_cancel": "xero_connect.sync.on_cancel",
	}
	for dt in ("Sales Invoice", "Purchase Invoice", "Payment Entry", "Journal Entry")
}

scheduler_events = {
	# Cek tiap 5 menit apakah "Ekspresi Cron" di Xero Settings sudah jatuh tempo → jalankan sinkron.
	"cron": {"*/5 * * * *": ["xero_connect.tasks.tick"]},
	# Refresh token Xero kedaluwarsa bila 60 hari tak dipakai → segarkan tiap hari.
	"daily": ["xero_connect.tasks.keep_alive"],
}
