// Xero Connection — satu organisasi Xero per Company: OAuth, pilih organisasi, webhook.
const XC = "xero_connect.api.";

frappe.ui.form.on("Xero Connection", {
	refresh(frm) {
		if (frappe.route_options && frappe.route_options.connected) {
			frappe.show_alert({ message: __("Terhubung ke Xero."), indicator: "green" }, 6);
		}
		if (frm.is_new()) {
			frm.set_intro(__("Pilih Company, lalu simpan. Untuk uji tanpa akun Xero biarkan Mode Sandbox menyala."), "blue");
			return;
		}
		const ok = (frm.doc.connection_status || "").startsWith("Terhubung");
		const steps = [];
		if (!frm.doc.sandbox_mode && !frm.doc.client_id) steps.push(__("isi Client ID & Secret dari developer.xero.com lalu simpan"));
		if (!ok) steps.push(__("klik Hubungkan ke Xero"));
		else if (!frm.doc.tenant_id) steps.push(__("klik Pilih Organisasi Xero"));
		frm.set_intro(
			steps.length
				? __("Langkah berikutnya: {0}.", [steps.join(" → ")])
				: __("Terhubung ke {0}{1}.", [frappe.utils.escape_html(frm.doc.tenant_name || ""), frm.doc.sandbox_mode ? " " + __("(Xero palsu / sandbox)") : ""]),
			steps.length ? "orange" : frm.doc.sandbox_mode ? "yellow" : "green"
		);
		frm.add_custom_button(__("Xero Dashboard"), () => frappe.set_route("xero-dashboard"));
		frm.add_custom_button(__("COA Mapping"), () => frappe.set_route("xero-coa-mapping"));
		if (frm.doc.webhook_enabled) frm.add_custom_button(__("Log Webhook"), () => frappe.set_route("List", "Xero Webhook Log", { connection: frm.doc.name }));
		for (const f of ["redirect_uri", "webhook_url"]) {
			const $in = frm.get_field(f) && frm.get_field(f).$wrapper;
			if ($in && frm.doc[f] && !$in.find(".xc-copy").length) {
				$(`<button class="btn btn-xs btn-default xc-copy" style="margin-top:4px">${__("Salin")}</button>`)
					.appendTo($in.find(".control-input-wrapper"))
					.on("click", () => frappe.utils.copy_to_clipboard(frm.doc[f]));
			}
		}
	},
	connect_btn(frm) {
		const go = () =>
			frappe.call({ method: XC + "connect", args: { connection: frm.doc.name }, freeze: true }).then((r) => {
				const m = r.message || {};
				if (m.url) window.location.href = m.url;
				else {
					frappe.show_alert({ message: __("Terhubung ke Xero Sandbox"), indicator: "green" });
					frm.reload_doc();
				}
			});
		frm.is_dirty() ? frm.save().then(go) : go();
	},
	disconnect_btn(frm) {
		frappe.confirm(__("Putuskan koneksi Xero untuk {0}? Sinkron Company ini berhenti sampai dihubungkan lagi.", [frm.doc.company]), () =>
			frappe.call({ method: XC + "disconnect", args: { connection: frm.doc.name }, freeze: true }).then(() => frm.reload_doc())
		);
	},
	choose_tenant_btn(frm) {
		frappe.call({ method: XC + "load_tenants", args: { connection: frm.doc.name }, freeze: true }).then((r) => {
			const rows = r.message || [];
			if (!rows.length) return frappe.msgprint(__("Token ini tidak mengizinkan organisasi Xero mana pun. Hubungkan ulang dan centang organisasinya di layar Xero."));
			const d = new frappe.ui.Dialog({
				title: __("Pilih organisasi Xero untuk {0}", [frm.doc.company]),
				fields: [
					{
						fieldname: "tenant_id",
						fieldtype: "Select",
						label: __("Organisasi Xero"),
						reqd: 1,
						options: rows.map((o) => ({
							value: o.tenant_id,
							label: o.tenant_name + (o.used_by ? ` — ${__("dipakai")} ${o.used_by}` : o.current ? ` — ${__("sekarang")}` : ""),
						})),
						default: (rows.find((o) => o.current) || rows.find((o) => !o.used_by) || {}).tenant_id,
					},
				],
				primary_action_label: __("Pakai"),
				primary_action(v) {
					frappe.call({ method: XC + "choose_tenant", args: { connection: frm.doc.name, tenant_id: v.tenant_id }, freeze: true }).then((res) => {
						d.hide();
						frappe.show_alert({ message: __("Organisasi: {0}", [res.message]), indicator: "green" });
						frm.reload_doc();
					});
				},
			});
			d.show();
		});
	},
	webhook_test_btn(frm) {
		const go = () =>
			frappe.call({ method: "xero_connect.webhook.send_test", args: { connection: frm.doc.name }, freeze: true, freeze_message: __("Membayar invoice di Xero palsu & mengirim webhook…") }).then((r) => {
				const m = r.message || {};
				frappe.msgprint(
					m.status === 200
						? __("Webhook diterima (HTTP 200). Invoice {0} sekarang berstatus {1} di ERPNext. Log: {2}", [m.invoice, m.xero_status, m.log]) +
								(m.payment_entry
									? "<br>" + __("Pembayaran dicatat di Xero → Payment Entry {0} dibuat di ERPNext.", [`<a href="/app/payment-entry/${m.payment_entry}">${m.payment_entry}</a>`])
									: "<br>" + __("Pembayaran dicatat di ERPNext → hanya status yang diperbarui.")) +
								(m.message ? `<br><span class="text-muted">${frappe.utils.escape_html(m.message)}</span>` : "")
						: __("Webhook ditolak: HTTP {0}", [m.status]),
					__("Uji Webhook")
				);
				frm.reload_doc();
			});
		frm.is_dirty() ? frm.save().then(go) : go();
	},
});
