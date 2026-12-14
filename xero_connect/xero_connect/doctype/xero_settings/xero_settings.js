// Xero Settings — aturan sinkron untuk semua Company; koneksi API ada di Xero Connection (per Company).
const XS = "xero_connect.api.";

frappe.ui.form.on("Xero Settings", {
	refresh(frm) {
		frm.add_custom_button(__("Xero Dashboard"), () => frappe.set_route("xero-dashboard"));
		frm.add_custom_button(__("COA Mapping"), () => frappe.set_route("xero-coa-mapping"));
		frm.add_custom_button(__("Xero Connection"), () => frappe.set_route("List", "Xero Connection"));
		frm.trigger("render_connections");
		frm.trigger("sync_cron");
	},
	render_connections(frm) {
		const $w = frm.get_field("connections_html").$wrapper;
		frappe.call({ method: XS + "connections_overview" }).then((r) => {
			const rows = r.message || [];
			if (!rows.length) {
				$w.html(`<div class="text-muted small">${__("Belum ada koneksi. Klik 'Tambah Koneksi Xero' — satu per Company.")}</div>`);
				return;
			}
			$w.html(`<table class="table table-sm small" style="margin:0">
				<thead><tr><th>${__("Company")}</th><th>${__("Organisasi Xero")}</th><th>${__("Status")}</th><th>${__("Webhook")}</th></tr></thead>
				<tbody>${rows
					.map(
						(c) => `<tr>
					<td><a href="/app/xero-connection/${encodeURIComponent(c.name)}">${frappe.utils.escape_html(c.company)}</a>${c.enabled ? "" : ` <span class="text-muted">(${__("nonaktif")})</span>`}</td>
					<td>${frappe.utils.escape_html(c.tenant_name || "—")}${c.sandbox_mode ? ` <span class="indicator-pill yellow">${__("Sandbox")}</span>` : ""}</td>
					<td>${frappe.utils.escape_html(c.connection_status || "")}</td>
					<td>${c.webhook_enabled ? (c.webhook_last_at ? frappe.datetime.prettyDate(c.webhook_last_at) : __("menunggu")) : "—"}</td>
				</tr>`
					)
					.join("")}</tbody></table>`);
		});
	},
	add_connection_btn() {
		frappe.new_doc("Xero Connection");
	},
	sync_cron(frm) {
		const $w = frm.get_field("next_runs_html").$wrapper;
		if (!frm.doc.sync_cron) return $w.html("");
		frappe
			.call({ method: XS + "next_runs", args: { expr: frm.doc.sync_cron } })
			.then((r) => {
				$w.html(
					`<div class="small text-muted">${__("5 jadwal berikutnya")}:</div><div class="small">${(r.message || [])
						.map((d) => frappe.datetime.str_to_user(d))
						.join(" · ")}</div>`
				);
			})
			.catch(() => $w.html(`<div class="small text-danger">${__("Ekspresi cron tidak valid")}</div>`));
	},
	sync_now_btn() {
		frappe.call({ method: XS + "sync_now" }).then(() => {
			frappe.show_alert({ message: __("Sinkron berjalan di latar belakang — pantau di Xero Dashboard."), indicator: "blue" });
		});
	},
	pull_masters_btn() {
		frappe.call({ method: XS + "pull_masters", freeze: true, freeze_message: __("Menarik COA & kontak dari Xero…") }).then((r) => {
			const lines = Object.entries(r.message || {}).map(([c, v]) => `<li><b>${c}</b>: ${v.accounts} ${__("akun")}, ${v.contacts_matched} ${__("kontak cocok")}</li>`);
			frappe.msgprint(`<ul>${lines.join("")}</ul>`, __("Master Xero"));
		});
	},
	automap_btn() {
		frappe.call({ method: XS + "automap", freeze: true }).then((r) => {
			const lines = Object.entries(r.message || {}).map(([c, n]) => `<li><b>${c}</b>: ${n} ${__("akun dipetakan otomatis")}</li>`);
			frappe.msgprint(`<ul>${lines.join("")}</ul><p>${__("Periksa hasilnya di Xero COA Mapping.")}</p>`, __("Peta COA otomatis"));
		});
	},
	pull_tracking_btn() {
		frappe.call({ method: XS + "pull_tracking", freeze: true }).then((r) => {
			const lines = Object.entries(r.message || {}).map(
				([c, v]) => `<li><b>${c}</b>: ${v.options} ${__("opsi tracking")}, ${v.mapped || 0} ${__("cost center dipetakan")}, ${v.created || 0} ${__("opsi baru dibuat di Xero")}</li>`
			);
			frappe.msgprint(`<ul>${lines.join("")}</ul>`, __("Cost Center → Tracking"));
		});
	},
	pull_status_btn() {
		frappe.call({ method: XS + "pull_status", freeze: true }).then((r) => {
			frappe.show_alert({ message: __("{0} dokumen diperbarui dari Xero", [r.message || 0]), indicator: "green" });
		});
	},
	dashboard_btn() {
		frappe.set_route("xero-dashboard");
	},
});
