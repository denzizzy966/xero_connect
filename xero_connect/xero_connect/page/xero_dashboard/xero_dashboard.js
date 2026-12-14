// Xero Dashboard — status koneksi, ringkasan sinkron per modul, grafik, AR/AP, jurnal, error, log.
frappe.pages["xero-dashboard"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Xero Dashboard"), single_column: true });
	wrapper.xero = new XeroDashboard(page, wrapper);
};
frappe.pages["xero-dashboard"].on_page_show = function (wrapper) {
	wrapper.xero && wrapper.xero.refresh();
};

const XD_API = "xero_connect.api.";
const XD_MODULE_ICON = { "Sales Invoice": "↗", "Purchase Invoice": "↙", "Payment Entry": "⇄", "Journal Entry": "≡" };

class XeroDashboard {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = $(wrapper);
		this.company = null;
		this.$body = $(`<div class="xd"></div>`).appendTo(page.main);
		this.inject_css();
		this.company_field = page.add_field({
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Select",
			change: () => {
				this.company = this.company_field.get_value();
				this.refresh();
			},
		});
		page.set_primary_action(__("Sinkron sekarang"), () => this.sync_now(), "refresh");
		page.add_inner_button(__("Sinkron ulang…"), () => this.resync_dialog());
		page.add_inner_button(__("Tarik status AR/AP"), () => this.pull_status());
		page.add_menu_item(__("Tarik COA, kontak & cost center dari Xero"), () => this.pull_masters());
		page.add_menu_item(__("Xero COA Mapping"), () => frappe.set_route("xero-coa-mapping"));
		page.add_menu_item(__("Xero Connection (API per Company)"), () => frappe.set_route("List", "Xero Connection"));
		page.add_menu_item(__("Xero Settings (aturan sinkron)"), () => frappe.set_route("Form", "Xero Settings"));
		page.add_menu_item(__("Log Webhook"), () => frappe.set_route("List", "Xero Webhook Log"));
		page.add_menu_item(__("Semua Sync Record"), () => frappe.set_route("List", "Xero Sync Record"));
		page.add_menu_item(__("Semua Sync Log"), () => frappe.set_route("List", "Xero Sync Log"));
		this.refresh();
	}

	call(method, args, opts = {}) {
		return frappe.call({ method: XD_API + method, args, freeze: !!opts.freeze, freeze_message: opts.freeze }).then((r) => r.message);
	}

	money(v) {
		return format_currency(v || 0, this.currency || "IDR", 0);
	}

	async refresh() {
		const d = await this.call("dashboard", { company: this.company });
		this.data = d;
		if (!d.companies.length) return this.render_empty(d);
		this.company = d.company;
		this.company_field.df.options = d.companies.map((c) => c.company);
		this.company_field.refresh();
		this.company_field.set_input(d.company);
		this.render(d);
		this.load_arap();
		this.load_journals();
	}

	render_empty(d) {
		this.$body.html(`
			<div class="xd-card xd-empty">
				<h4>${__("Belum ada Company yang terhubung ke Xero")}</h4>
				<p class="text-muted">${__("Buat Xero Connection untuk Company Anda (satu organisasi Xero per Company): isi Client ID/Secret, Hubungkan ke Xero, lalu pilih organisasinya. Untuk mencoba tanpa akun Xero biarkan Mode Sandbox menyala, atau jalankan:")}</p>
				<pre>bench --site ${frappe.boot.sitename || "&lt;site&gt;"} execute xero_connect.sandbox.setup_demo</pre>
				<button class="btn btn-primary btn-sm" data-go="settings">${__("Buat Xero Connection")}</button>
			</div>`);
		this.$body.find("[data-go=settings]").on("click", () => frappe.new_doc("Xero Connection"));
	}

	render(d) {
		const s = d.settings;
		const org = d.companies.find((c) => c.company === d.company) || {};
		const conn_ok = (s.connection_status || "").startsWith("Terhubung");
		const last = s.last_run ? `${frappe.datetime.prettyDate(s.last_run)}` : __("belum pernah");
		const sched = s.auto_sync
			? `${__("Otomatis")} <code>${frappe.utils.escape_html(s.sync_cron || "")}</code>${s.next_run ? ` · ${__("berikutnya")} ${s.next_run.slice(11)}` : ""}`
			: __("Otomatis mati — sinkron manual");
		const mods = d.modules
			.map(
				(m) => `
			<div class="xd-card xd-mod ${m.enabled ? "" : "is-off"}" data-dt="${m.doctype}">
				<div class="xd-mod-head"><span class="xd-mod-ic">${XD_MODULE_ICON[m.doctype] || ""}</span>${__(m.label)}
					${m.enabled ? "" : `<span class="xd-tag">${__("nonaktif")}</span>`}
					${m.doctype === "Payment Entry" && s.payment_owner === "Xero" ? `<span class="xd-tag" title="${__("Pembayaran dicatat di Xero; Payment Entry ERPNext dibuat dari Xero")}">${__("dari Xero")}</span>` : ""}</div>
				<div class="xd-mod-num">${m.synced}<span>${__("tersinkron")}</span></div>
				<div class="xd-chips">
					<a class="xd-chip ${m.pending ? "c-warn" : ""}" data-status="Pending">${m.pending} ${__("menunggu")}</a>
					<a class="xd-chip ${m.error ? "c-err" : ""}" data-status="Error">${m.error} ${__("gagal")}</a>
					<a class="xd-chip" data-status="Skipped">${m.skipped} ${__("dilewati")}</a>
					${m.voided ? `<a class="xd-chip" data-status="Voided">${m.voided} ${__("void")}</a>` : ""}
				</div>
			</div>`
			)
			.join("");
		const mp = d.mapping || {};
		const sb = d.sandbox_org;
		this.$body.html(`
			<div class="xd-status xd-card">
				<div class="xd-st-item">
					<div class="xd-lbl">${__("Koneksi")}</div>
					<div><span class="indicator-pill ${conn_ok ? "green" : "red"}">${frappe.utils.escape_html(s.connection_status || __("Tidak terhubung"))}</span>
					${s.sandbox ? `<span class="indicator-pill yellow">${__("Sandbox")}</span>` : ""}
					${s.enabled ? "" : `<span class="indicator-pill gray">${__("Sinkron dimatikan")}</span>`}</div>
				</div>
				<div class="xd-st-item">
					<div class="xd-lbl">${__("Organisasi Xero")}</div>
					<a class="xd-strong" data-go="conn">${frappe.utils.escape_html(org.tenant_name || "—")}</a>
					<div class="xd-sub">${
						s.webhook && s.webhook.enabled
							? __("Webhook: {0}", [s.webhook.last_at ? frappe.datetime.prettyDate(s.webhook.last_at) : __("menunggu event pertama")])
							: __("Webhook mati — status ditarik terjadwal")
					}</div>
				</div>
				<div class="xd-st-item">
					<div class="xd-lbl">${__("Sinkron terakhir")}</div>
					<div class="xd-strong">${last}</div>
					<div class="xd-sub">${frappe.utils.escape_html((s.last_run_status || "").slice(0, 120))}</div>
				</div>
				<div class="xd-st-item">
					<div class="xd-lbl">${__("Jadwal")}</div>
					<div>${sched}</div>
					<div class="xd-sub">${s.sync_from_date ? __("Mulai tanggal {0}", [frappe.datetime.str_to_user(s.sync_from_date)]) : ""}</div>
				</div>
				<div class="xd-st-item">
					<div class="xd-lbl">${__("Mapping")}</div>
					<a class="xd-strong" data-go="coa">${__("COA {0} akun", [mp.mapped || 0])}</a>
					<div class="xd-sub">${mp.send_cost_center ? __("Cost center {0}/{1} dipetakan", [mp.cc_mapped || 0, mp.cost_centers || 0]) : __("Cost center tidak dikirim")}</div>
				</div>
			</div>

			<div class="xd-grid4">${mods}</div>

			<div class="xd-grid2">
				<div class="xd-card">
					<div class="xd-title">${__("Dokumen tersinkron · 14 hari")}</div>
					<div class="xd-chart"></div>
				</div>
				<div class="xd-card xd-errors">
					<div class="xd-title">${__("Perlu diperbaiki")} <span class="xd-count">${d.errors.length}</span>
						${d.errors.length && d.can_manage ? `<button class="btn btn-xs btn-default xd-retry-all">${__("Coba lagi semua")}</button>` : ""}</div>
					${this.errors_html(d.errors)}
				</div>
			</div>

			<div class="xd-grid2 xd-arap">
				<div class="xd-card" data-side="ar"><div class="xd-title">${__("Piutang (AR)")}</div><div class="xd-loading">${__("Memuat dari Xero…")}</div></div>
				<div class="xd-card" data-side="ap"><div class="xd-title">${__("Utang (AP)")}</div><div class="xd-loading">${__("Memuat dari Xero…")}</div></div>
			</div>

			<div class="xd-grid2">
				<div class="xd-card xd-journals"><div class="xd-title">${__("Jurnal di Xero")}</div><div class="xd-loading">${__("Memuat…")}</div></div>
				<div class="xd-card">
					<div class="xd-title">${__("Riwayat sinkron")}</div>
					${this.logs_html(d.logs)}
				</div>
			</div>
			${
				sb
					? `<div class="xd-card xd-sandbox">
				<div class="xd-title">${__("Isi organisasi Xero Sandbox")}</div>
				<div class="xd-sb">
					${[
						["accounts", __("Akun")],
						["contacts", __("Kontak")],
						["invoices", __("Invoice")],
						["bills", __("Bill")],
						["credit_notes", __("Credit note")],
						["payments", __("Pembayaran")],
						["bank_transfers", __("Transfer bank")],
						["manual_journals", __("Jurnal manual")],
					]
						.map(([k, l]) => `<div><b>${sb[k]}</b><span>${l}</span></div>`)
						.join("")}
				</div>
				<div class="xd-sub">${__("Data ini hanya ada di server ini (Mode Sandbox). Sebagian invoice/bill/jurnal sengaja dibuat \"langsung di Xero\" agar AR/AP terlihat seperti org sungguhan.")}</div>
			</div>`
					: ""
			}
		`);
		this.draw_chart(d.chart);
		this.bind();
	}

	errors_html(rows) {
		if (!rows.length) return `<div class="xd-ok">✓ ${__("Tidak ada dokumen gagal.")}</div>`;
		return `<div class="xd-list">${rows
			.slice(0, 12)
			.map(
				(r) => `
			<div class="xd-err">
				<div class="xd-err-top">
					<a href="/app/${frappe.router.slug(r.reference_doctype)}/${encodeURIComponent(r.reference_name)}">${frappe.utils.escape_html(r.reference_name)}</a>
					<span class="xd-sub">${__(r.reference_doctype)} · ${r.posting_date ? frappe.datetime.str_to_user(r.posting_date) : ""} · ${frappe.utils.escape_html(r.party || "")}</span>
					${this.data.can_manage ? `<button class="btn btn-xs btn-default xd-retry" data-name="${frappe.utils.escape_html(r.name)}">${__("Coba lagi")}</button>` : ""}
				</div>
				<div class="xd-err-msg">${frappe.utils.escape_html(r.last_error || "")}</div>
			</div>`
			)
			.join("")}</div>`;
	}

	logs_html(rows) {
		if (!rows.length) return `<div class="text-muted">${__("Belum ada proses sinkron.")}</div>`;
		const color = { Done: "green", "Done with errors": "orange", Failed: "red", Running: "blue" };
		return `<table class="xd-table"><thead><tr><th>${__("Waktu")}</th><th>${__("Pemicu")}</th><th>${__("Modul")}</th><th class="num">${__("Sukses")}</th><th class="num">${__("Gagal")}</th><th></th></tr></thead><tbody>${rows
			.map(
				(l) => `<tr>
				<td><a href="/app/xero-sync-log/${l.name}">${frappe.datetime.prettyDate(l.started_at)}</a></td>
				<td>${__(l.trigger)}</td>
				<td class="xd-ell">${frappe.utils.escape_html(l.modules || "")}</td>
				<td class="num">${l.ok || 0}</td>
				<td class="num ${l.errors ? "t-err" : ""}">${l.errors || 0}</td>
				<td><span class="indicator-pill ${color[l.status] || "gray"}">${__(l.status)}</span></td>
			</tr>`
			)
			.join("")}</tbody></table>`;
	}

	draw_chart(c) {
		const el = this.$body.find(".xd-chart")[0];
		if (!el || !c) return;
		new frappe.Chart(el, {
			type: "bar",
			height: 220,
			barOptions: { stacked: 1, spaceRatio: 0.4 },
			colors: ["#13B5EA", "#E24C4B"],
			data: {
				labels: c.labels.map((d) => frappe.datetime.str_to_user(d).slice(0, 5)),
				datasets: [
					{ name: __("Tersinkron"), values: c.synced },
					{ name: __("Gagal"), values: c.errors },
				],
			},
			axisOptions: { xIsSeries: 1 },
		});
	}

	async load_arap(refresh = 0) {
		const $cards = this.$body.find(".xd-arap .xd-card");
		try {
			const r = await this.call("ar_ap", { company: this.company, refresh });
			this.currency = r.currency;
			for (const side of ["ar", "ap"]) {
				const x = r[side];
				const max = Math.max(...Object.values(x.aging), 1);
				const order = ["belum jatuh tempo", "0-30", "31-60", "61-90", ">90"];
				const diff = Math.round(x.diff_synced || 0);
				this.$body.find(`.xd-arap [data-side=${side}]`).html(`
					<div class="xd-title">${side === "ar" ? __("Piutang (AR)") : __("Utang (AP)")}
						<span class="xd-sub">${__("dari Xero · {0}", [r.fetched_at.slice(11, 16)])}</span></div>
					<div class="xd-kpis">
						<div><span>${__("Outstanding di Xero")}</span><b>${this.money(x.xero_total)}</b><small>${x.xero_count} ${__("dokumen")}</small></div>
						<div><span>${__("Outstanding di ERPNext")}</span><b>${this.money(x.erpnext_total)}</b><small>${__("semua dokumen")}</small></div>
						<div><span>${__("Selisih (dok. tersinkron)")}</span><b class="${diff ? "t-err" : "t-ok"}">${this.money(diff)}</b><small>${diff ? __("cek pembayaran yang belum dikirim") : __("cocok")}</small></div>
					</div>
					<div class="xd-split"><span style="flex:${x.xero_from_erpnext || 0.0001}" class="s-erp"></span><span style="flex:${x.xero_native || 0.0001}" class="s-nat"></span></div>
					<div class="xd-legend"><span class="s-erp"></span>${__("Dari ERPNext")} ${this.money(x.xero_from_erpnext)} <span class="s-nat"></span>${__("Dibuat langsung di Xero")} ${this.money(x.xero_native)}</div>
					<div class="xd-sub2">${__("Umur tagihan (dari jatuh tempo)")}</div>
					<div class="xd-aging">${order
						.map(
							(k) => `<div class="xd-age"><span class="xd-age-l">${k === "belum jatuh tempo" ? __("Belum jatuh tempo") : k + " " + __("hari")}</span>
						<span class="xd-age-bar"><i style="width:${(100 * x.aging[k]) / max}%" class="${k === ">90" || k === "61-90" ? "late" : ""}"></i></span>
						<span class="xd-age-v">${this.money(x.aging[k])}</span></div>`
						)
						.join("")}</div>
					<div class="xd-sub2">${__("Kontak terbesar")}</div>
					${x.top.length ? `<table class="xd-table">${x.top.map((t) => `<tr><td>${frappe.utils.escape_html(t.contact)}</td><td class="num">${this.money(t.amount)}</td></tr>`).join("")}</table>` : `<div class="text-muted">—</div>`}
				`);
			}
		} catch (e) {
			$cards.find(".xd-loading").text(__("Gagal memuat AR/AP dari Xero."));
		}
	}

	async load_journals() {
		const $c = this.$body.find(".xd-journals");
		try {
			const rows = await this.call("journals", { company: this.company });
			const st = { POSTED: "green", DRAFT: "gray", VOIDED: "red", DELETED: "red" };
			$c.html(`<div class="xd-title">${__("Jurnal di Xero")}<span class="xd-sub">${__("terbaru")}</span></div>
				${
					rows.length
						? `<table class="xd-table"><thead><tr><th>${__("Tanggal")}</th><th>${__("Keterangan")}</th><th class="num">${__("Nilai")}</th><th>${__("Asal")}</th><th></th></tr></thead><tbody>${rows
								.map(
									(j) => `<tr>
							<td>${j.date ? frappe.datetime.str_to_user(j.date.slice(0, 10)) : ""}</td>
							<td class="xd-ell" title="${frappe.utils.escape_html(j.narration || "")}">${frappe.utils.escape_html(j.narration || "")}</td>
							<td class="num">${this.money(j.total)}</td>
							<td>${j.erpnext ? `<a href="/app/journal-entry/${encodeURIComponent(j.erpnext)}">${frappe.utils.escape_html(j.erpnext)}</a>` : `<span class="xd-tag">${__("Xero")}</span>`}</td>
							<td><span class="indicator-pill ${st[j.status] || "gray"}">${j.status}</span></td>
						</tr>`
								)
								.join("")}</tbody></table>`
						: `<div class="text-muted">${__("Belum ada jurnal manual.")}</div>`
				}`);
		} catch (e) {
			$c.find(".xd-loading").text(__("Gagal memuat jurnal dari Xero."));
		}
	}

	bind() {
		this.$body.find(".xd-mod .xd-chip").on("click", (e) => {
			e.stopPropagation();
			const dt = $(e.currentTarget).closest(".xd-mod").data("dt");
			const status = $(e.currentTarget).data("status");
			if (status === "Pending") {
				frappe.set_route("List", dt, { docstatus: 1, company: this.company, xero_sync_status: ["is", "not set"] });
			} else {
				frappe.set_route("List", "Xero Sync Record", { reference_doctype: dt, status, company: this.company });
			}
		});
		this.$body.find(".xd-mod").on("click", (e) => {
			const dt = $(e.currentTarget).data("dt");
			frappe.set_route("List", "Xero Sync Record", { reference_doctype: dt, company: this.company });
		});
		this.$body.find("[data-go=coa]").on("click", () => frappe.set_route("xero-coa-mapping"));
		this.$body.find("[data-go=conn]").on("click", () => frappe.set_route("Form", "Xero Connection", this.company));
		this.$body.find(".xd-retry").on("click", (e) => this.retry([$(e.currentTarget).data("name")]));
		this.$body.find(".xd-retry-all").on("click", () => this.retry(this.data.errors.map((r) => r.name)));
	}

	async retry(names) {
		const res = await this.call("retry", { names }, { freeze: __("Mengirim ulang ke Xero…") });
		const ok = res.filter((r) => r.status === "Synced").length;
		frappe.show_alert({ message: __("{0} dari {1} berhasil dikirim", [ok, res.length]), indicator: ok === res.length ? "green" : "orange" });
		this.refresh();
	}

	async sync_now() {
		await this.call("sync_now", { company: this.company });
		frappe.show_alert({ message: __("Sinkron berjalan di latar belakang…"), indicator: "blue" });
		this.poll();
	}

	poll(tries = 0) {
		clearTimeout(this._poll);
		this._poll = setTimeout(async () => {
			const d = await this.call("dashboard", { company: this.company });
			const running = (d.logs[0] || {}).status === "Running";
			const changed = JSON.stringify(d.logs[0]) !== JSON.stringify((this.data.logs || [])[0]);
			if (changed && !running) {
				const l = d.logs[0];
				frappe.show_alert({ message: l.message || __("Selesai"), indicator: l.errors ? "orange" : "green" }, 7);
				this.refresh();
			} else if (tries < 40) this.poll(tries + 1);
		}, 2500);
	}

	async pull_status() {
		const r = await frappe.call({ method: XD_API + "pull_status", args: { company: this.company }, freeze: true, freeze_message: __("Menarik status dari Xero…") });
		let msg = __("{0} dokumen diperbarui dari Xero", [r.message]);
		if (r.payments_imported) msg += " · " + __("{0} Payment Entry dibuat dari Xero", [r.payments_imported]);
		frappe.show_alert({ message: msg, indicator: (r.payment_errors || []).length ? "orange" : "green" }, 7);
		if ((r.payment_errors || []).length) frappe.msgprint(r.payment_errors.map((e) => frappe.utils.escape_html(e)).join("<br>"), __("Gagal membuat Payment Entry dari Xero"));
		this.load_arap(1);
		this.refresh();
	}

	async pull_masters() {
		const r = await this.call("pull_masters", { company: this.company }, { freeze: __("Menarik COA & kontak…") });
		const t = await this.call("pull_tracking", { company: this.company }, { freeze: __("Menarik tracking category…") });
		const x = r[this.company] || {};
		const y = t[this.company] || {};
		frappe.msgprint(
			__("COA Xero: {0} akun · kontak cocok: {1} · opsi tracking: {2} · cost center dipetakan: {3}, dibuat di Xero: {4}", [
				x.accounts || 0,
				x.contacts_matched || 0,
				y.options || 0,
				y.mapped || 0,
				y.created || 0,
			])
		);
		this.refresh();
	}

	resync_dialog() {
		const d = new frappe.ui.Dialog({
			title: __("Sinkron ulang ke Xero"),
			fields: [
				{ fieldname: "company", label: __("Company"), fieldtype: "Select", options: this.data.companies.map((c) => c.company), default: this.company, reqd: 1 },
				{ fieldtype: "Column Break" },
				{ fieldname: "from_date", label: __("Dari tanggal"), fieldtype: "Date", default: this.data.settings.sync_from_date },
				{ fieldname: "to_date", label: __("Sampai tanggal"), fieldtype: "Date", default: frappe.datetime.get_today() },
				{ fieldtype: "Section Break", label: __("Modul") },
				{
					fieldname: "modules",
					fieldtype: "MultiCheck",
					columns: 2,
					options: [
						{ label: __("Penjualan (Sales Invoice)"), value: "Sales Invoice", checked: 1 },
						{ label: __("Pembelian (Purchase Invoice)"), value: "Purchase Invoice", checked: 1 },
						{ label: __("Pembayaran (Payment Entry)"), value: "Payment Entry", checked: 1 },
						{ label: __("Jurnal (Journal Entry)"), value: "Journal Entry", checked: 1 },
					],
				},
				{ fieldtype: "Section Break", label: __("COA khusus (opsional)") },
				{
					fieldname: "accounts",
					label: __("Hanya dokumen yang memakai akun"),
					fieldtype: "MultiSelectList",
					get_data: (txt) =>
						frappe.db.get_link_options("Account", txt, { company: d.get_value("company"), is_group: 0 }),
					description: __("Kosong = semua akun. Contoh: pilih akun Pendapatan Kamar untuk mengirim ulang hanya invoice yang memakai akun itu."),
				},
				{ fieldtype: "Section Break" },
				{
					fieldname: "mode",
					label: __("Mode"),
					fieldtype: "Select",
					default: "changed",
					options: [
						{ value: "pending", label: __("Hanya yang belum / gagal") },
						{ value: "changed", label: __("Kirim yang berubah (mis. setelah mapping diubah)") },
						{ value: "force", label: __("Paksa kirim ulang semua (update objek Xero yang sama)") },
					],
				},
			],
			primary_action_label: __("Jalankan"),
			primary_action: async (v) => {
				d.hide();
				await this.call("resync", {
					company: v.company,
					from_date: v.from_date,
					to_date: v.to_date,
					modules: JSON.stringify(v.modules || []),
					accounts: JSON.stringify(v.accounts || []),
					mode: v.mode,
				});
				frappe.show_alert({ message: __("Sinkron ulang berjalan di latar belakang…"), indicator: "blue" });
				this.poll();
			},
		});
		d.show();
	}

	inject_css() {
		if (document.getElementById("xd-css")) return;
		const css = `
		.xd { padding: 4px 0 40px; display: flex; flex-direction: column; gap: 16px; }
		.xd-card { background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 12px; padding: 16px 18px; }
		.xd-empty pre { background: var(--control-bg); padding: 10px; border-radius: 8px; }
		.xd-status { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 18px; }
		.xd-lbl { font-size: 11px; text-transform: uppercase; letter-spacing: .04em; color: var(--text-muted); margin-bottom: 4px; }
		.xd-strong { font-weight: 600; color: var(--text-color); }
		.xd-sub { font-size: 12px; color: var(--text-muted); margin-left: 6px; font-weight: 400; }
		.xd-st-item .xd-sub { margin-left: 0; margin-top: 2px; display: block; }
		.xd-sub2 { font-size: 12px; color: var(--text-muted); margin: 14px 0 6px; font-weight: 600; }
		.xd-grid4 { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; }
		.xd-grid2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
		.xd-mod { cursor: pointer; transition: border-color .15s; }
		.xd-mod:hover { border-color: var(--primary); }
		.xd-mod.is-off { opacity: .6; }
		.xd-mod-head { font-weight: 600; display: flex; gap: 8px; align-items: center; }
		.xd-mod-ic { width: 26px; height: 26px; border-radius: 8px; background: #e7f7fd; color: #0b84ad; display: inline-flex; align-items: center; justify-content: center; font-size: 14px; }
		.xd-mod-num { font-size: 30px; font-weight: 700; margin: 10px 0 8px; font-variant-numeric: tabular-nums; }
		.xd-mod-num span { font-size: 12px; font-weight: 500; color: var(--text-muted); margin-left: 6px; }
		.xd-chips { display: flex; gap: 6px; flex-wrap: wrap; }
		.xd-chip { font-size: 12px; padding: 2px 9px; border-radius: 99px; background: var(--control-bg); color: var(--text-muted); cursor: pointer; }
		.xd-chip:hover { text-decoration: none; color: var(--text-color); }
		.xd-chip.c-warn { background: #fff4e0; color: #9a5b00; }
		.xd-chip.c-err { background: #fdecec; color: #b42318; }
		.xd-tag { font-size: 11px; padding: 1px 7px; border-radius: 6px; background: var(--control-bg); color: var(--text-muted); font-weight: 500; }
		.xd-title { font-weight: 600; margin-bottom: 12px; display: flex; align-items: center; gap: 8px; }
		.xd-title .btn { margin-left: auto; }
		.xd-count { background: #fdecec; color: #b42318; border-radius: 99px; padding: 0 8px; font-size: 12px; }
		.xd-ok { color: #1a7f37; }
		.xd-list { max-height: 300px; overflow: auto; display: flex; flex-direction: column; gap: 10px; }
		.xd-err { border-left: 3px solid #e24c4b; padding: 2px 0 2px 10px; }
		.xd-err-top { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
		.xd-err-top a { font-weight: 600; }
		.xd-err-top .btn { margin-left: auto; }
		.xd-err-msg { font-size: 12px; color: var(--text-color); margin-top: 3px; }
		.xd-table { width: 100%; font-size: 13px; }
		.xd-table th { font-size: 11px; text-transform: uppercase; color: var(--text-muted); font-weight: 600; padding: 4px 6px; border-bottom: 1px solid var(--border-color); }
		.xd-table td { padding: 6px; border-bottom: 1px solid var(--border-color); vertical-align: middle; }
		.xd-table tr:last-child td { border-bottom: 0; }
		.xd-table .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
		.xd-ell { max-width: 260px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
		.t-err { color: #b42318; } .t-ok { color: #1a7f37; }
		.xd-kpis { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }
		.xd-kpis span { display: block; font-size: 12px; color: var(--text-muted); }
		.xd-kpis b { display: block; font-size: 18px; font-variant-numeric: tabular-nums; margin: 2px 0; }
		.xd-kpis small { color: var(--text-muted); }
		.xd-split { display: flex; height: 8px; border-radius: 99px; overflow: hidden; margin: 14px 0 6px; background: var(--control-bg); }
		.xd-split .s-erp, .xd-legend .s-erp { background: #13B5EA; }
		.xd-split .s-nat, .xd-legend .s-nat { background: #8a94a6; }
		.xd-legend { font-size: 12px; color: var(--text-muted); display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
		.xd-legend span { width: 10px; height: 10px; border-radius: 3px; display: inline-block; margin-left: 6px; }
		.xd-age { display: grid; grid-template-columns: 130px 1fr 130px; gap: 10px; align-items: center; font-size: 13px; margin: 4px 0; }
		.xd-age-bar { height: 8px; background: var(--control-bg); border-radius: 99px; overflow: hidden; }
		.xd-age-bar i { display: block; height: 100%; background: #13B5EA; border-radius: 99px; }
		.xd-age-bar i.late { background: #e8833a; }
		.xd-age-v { text-align: right; font-variant-numeric: tabular-nums; }
		.xd-sb { display: grid; grid-template-columns: repeat(8, minmax(0, 1fr)); gap: 10px; margin-bottom: 8px; }
		.xd-sb div { background: var(--control-bg); border-radius: 10px; padding: 10px; }
		.xd-sb b { display: block; font-size: 18px; }
		.xd-sb span { font-size: 12px; color: var(--text-muted); }
		.xd-loading { color: var(--text-muted); }
		@media (max-width: 1100px) { .xd-status { grid-template-columns: repeat(2, minmax(0, 1fr)); } .xd-grid4 { grid-template-columns: repeat(2, minmax(0, 1fr)); } .xd-grid2 { grid-template-columns: 1fr; } .xd-sb { grid-template-columns: repeat(4, minmax(0, 1fr)); } }
		@media (max-width: 600px) { .xd-grid4, .xd-status, .xd-kpis { grid-template-columns: 1fr; } .xd-age { grid-template-columns: 100px 1fr 110px; } }
		`;
		$(`<style id="xd-css">${css}</style>`).appendTo("head");
	}
}
