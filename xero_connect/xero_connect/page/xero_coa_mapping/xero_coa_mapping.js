// Xero COA Mapping — akun ERPNext ↔ akun Xero, dan Cost Center ↔ opsi Tracking Category Xero.
frappe.pages["xero-coa-mapping"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("Xero COA Mapping"), single_column: true });
	wrapper.xm = new XeroMapping(page);
};

class XeroMapping {
	constructor(page) {
		this.page = page;
		this.tab = "coa";
		this.show = "used";
		this.dirty = {};
		this.$body = $(`<div class="xm"></div>`).appendTo(page.main);
		this.css();
		this.company_field = page.add_field({
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Select",
			change: () => this.confirm_leave(() => {
				this.company = this.company_field.get_value();
				this.load();
			}),
		});
		this.search_field = page.add_field({
			fieldname: "search",
			label: __("Cari akun"),
			fieldtype: "Data",
			change: () => this.render_rows(),
		});
		this.search_field.$input.on("input", frappe.utils.debounce(() => this.render_rows(), 250));
		page.set_primary_action(__("Simpan"), () => this.save(), "check");
		page.add_inner_button(__("Isi dengan saran"), () => this.apply_suggestions());
		page.add_menu_item(__("Tarik ulang COA & tracking dari Xero"), () => this.pull());
		page.add_menu_item(__("Xero Dashboard"), () => frappe.set_route("xero-dashboard"));
		page.add_menu_item(__("Daftar Xero Account Map"), () => frappe.set_route("List", "Xero Account Map"));
		page.add_menu_item(__("Daftar Xero Cost Center Map"), () => frappe.set_route("List", "Xero Cost Center Map"));
		this.init();
	}

	async init() {
		const r = await frappe.call("xero_connect.api.dashboard");
		const companies = (r.message.companies || []).map((c) => c.company);
		if (!companies.length) {
			this.$body.html(`<div class="xm-card">${__("Belum ada Company yang terhubung ke Xero. Buat Xero Connection dulu.")}</div>`);
			return;
		}
		this.company_field.df.options = companies;
		this.company_field.refresh();
		this.company = r.message.company;
		this.company_field.set_input(this.company);
		this.load();
	}

	confirm_leave(fn) {
		if (!Object.keys(this.dirty).length) return fn();
		frappe.confirm(__("Ada perubahan yang belum disimpan. Buang perubahan?"), () => {
			this.dirty = {};
			fn();
		});
	}

	async load() {
		this.dirty = {};
		this.$body.html(`<div class="text-muted">${__("Memuat…")}</div>`);
		const [coa, cc] = await Promise.all([
			frappe.call("xero_connect.api.coa_rows", { company: this.company, show: "all" }),
			frappe.call("xero_connect.api.cc_rows", { company: this.company }),
		]);
		this.coa = coa.message;
		this.cc = cc.message;
		this.xero_by_name = Object.fromEntries(this.coa.xero_accounts.map((x) => [x.name, x]));
		this.opt_by_name = Object.fromEntries(this.cc.options.map((o) => [o.name, o]));
		this.render();
	}

	render() {
		const used = this.coa.rows.filter((r) => r.used);
		const used_unmapped = used.filter((r) => !r.mapped).length;
		const cc_unmapped = this.cc.rows.filter((r) => !r.mapped).length;
		this.$body.html(`
			<div class="xm-tabs">
				<button class="xm-tab ${this.tab === "coa" ? "on" : ""}" data-tab="coa">${__("Akun (COA)")}
					${used_unmapped ? `<span class="xm-badge">${used_unmapped}</span>` : ""}</button>
				<button class="xm-tab ${this.tab === "cc" ? "on" : ""}" data-tab="cc">${__("Cost Center → Tracking")}
					${cc_unmapped ? `<span class="xm-badge">${cc_unmapped}</span>` : ""}</button>
			</div>
			<div class="xm-card xm-help"></div>
			<div class="xm-card xm-rows"></div>`);
		this.$body.find(".xm-tab").on("click", (e) => {
			this.tab = $(e.currentTarget).data("tab");
			this.render();
		});
		this.render_help();
		this.render_rows();
	}

	render_help() {
		const $h = this.$body.find(".xm-help");
		if (this.tab === "coa") {
			const total_used = this.coa.rows.filter((r) => r.used).length;
			const mapped_used = this.coa.rows.filter((r) => r.used && r.mapped).length;
			$h.html(`
				<div class="xm-help-row">
					<div>
						<b>${__("{0} dari {1} akun yang dipakai transaksi sudah dipetakan", [mapped_used, total_used])}</b>
						<div class="text-muted small">${__("Setiap baris invoice/bill/jurnal dikirim ke akun Xero di kolom kanan. Akun sistem Xero (Accounts Receivable/Payable, GST, Retained Earnings) tidak bisa dipakai di baris & jurnal manual.")}</div>
					</div>
					<div class="xm-filter">
						${[
							["used", __("Dipakai transaksi")],
							["unmapped", __("Belum dipetakan")],
							["all", __("Semua akun")],
						]
							.map(([k, l]) => `<button class="btn btn-xs ${this.show === k ? "btn-primary" : "btn-default"}" data-show="${k}">${l}</button>`)
							.join("")}
					</div>
				</div>`);
			$h.find("[data-show]").on("click", (e) => {
				this.show = $(e.currentTarget).data("show");
				this.render_help();
				this.render_rows();
			});
		} else {
			$h.html(`
				<div class="xm-help-row">
					<div>
						<b>${__("Tracking Category Xero: {0}", [frappe.utils.escape_html(this.cc.category)])}</b>
						<div class="text-muted small">${__("Cost Center di baris ERPNext dikirim sebagai opsi tracking ini. {0}", [
							this.cc.create_missing ? __("Cost center yang belum ada otomatis dibuat sebagai opsi baru di Xero saat sinkron.") : __("Pembuatan opsi otomatis dimatikan (Xero Connection → Akun Default & Cost Center).")
						])}</div>
					</div>
				</div>`);
		}
	}

	matches(r) {
		const q = (this.search_field.get_value() || "").toLowerCase();
		if (!q) return true;
		return [r.name, r.account_name, r.cost_center_name, r.xero_code, r.xero_account_name, r.option_name].some((v) => (v || "").toLowerCase().includes(q));
	}

	render_rows() {
		const $r = this.$body.find(".xm-rows");
		if (this.tab === "cc") return this.render_cc($r);
		let rows = this.coa.rows.filter((r) => this.matches(r));
		if (this.show === "used") rows = rows.filter((r) => r.used || r.mapped);
		if (this.show === "unmapped") rows = rows.filter((r) => !this.current(r));
		const groups = {};
		for (const x of this.coa.xero_accounts) (groups[x.account_class || "LAIN"] ||= []).push(x);
		const options = (sel) =>
			`<option value="">${__("— belum dipetakan —")}</option>` +
			Object.entries(groups)
				.map(
					([cls, xs]) =>
						`<optgroup label="${cls}">${xs
							.map((x) => `<option value="${frappe.utils.escape_html(x.name)}" ${sel === x.name ? "selected" : ""}>${frappe.utils.escape_html(`${x.code} · ${x.account_name}`)}${x.system_account ? " ⚠" : ""}</option>`)
							.join("")}</optgroup>`
				)
				.join("");
		if (!rows.length) {
			$r.html(`<div class="text-muted">${__("Tidak ada akun untuk filter ini.")}</div>`);
			return;
		}
		$r.html(`<table class="xm-table">
			<thead><tr><th>${__("Akun ERPNext")}</th><th class="num">${__("Transaksi")}</th><th>${__("Akun Xero")}</th><th>${__("Catatan")}</th></tr></thead>
			<tbody>${rows
				.map((r) => {
					const cur = this.current(r);
					const x = this.xero_by_name[cur];
					const sg = r.suggest && r.suggest !== cur && (r.suggest_score || 0) >= 0.6 ? this.xero_by_name[r.suggest] : null;
					return `<tr data-acc="${frappe.utils.escape_html(r.name)}" class="${this.dirty[r.name] !== undefined ? "is-dirty" : ""}">
						<td><div class="xm-acc">${frappe.utils.escape_html(r.account_number ? r.account_number + " - " + r.account_name : r.account_name)}</div>
							<div class="xm-meta">${__(r.root_type)}${r.account_type ? " · " + __(r.account_type) : ""}</div></td>
						<td class="num">${r.used || ""}</td>
						<td><select class="form-control input-xs xm-sel">${options(cur)}</select>
							${sg ? `<a class="xm-sugg" data-v="${frappe.utils.escape_html(r.suggest)}">${__("Saran")}: ${frappe.utils.escape_html(sg.code + " · " + sg.account_name)} <span>${Math.round((r.suggest_score || 0) * 100)}%</span></a>` : ""}</td>
						<td>${this.note(r, x)}</td>
					</tr>`;
				})
				.join("")}</tbody></table>`);
		$r.find(".xm-sel").on("change", (e) => {
			const acc = $(e.currentTarget).closest("tr").data("acc");
			this.dirty[acc] = $(e.currentTarget).val();
			this.render_rows();
		});
		$r.find(".xm-sugg").on("click", (e) => {
			const acc = $(e.currentTarget).closest("tr").data("acc");
			this.dirty[acc] = $(e.currentTarget).data("v");
			this.render_rows();
		});
	}

	current(r) {
		return this.dirty[r.name] !== undefined ? this.dirty[r.name] : r.mapped || "";
	}

	note(r, x) {
		const out = [];
		if (this.dirty[r.name] !== undefined) out.push(`<span class="xm-pill p-blue">${__("belum disimpan")}</span>`);
		else if (r.mapped) {
			const by_type = r.source === "Auto" && (r.score || 0) < 0.5;
			const label = r.source !== "Auto" ? __("manual") : by_type ? __("otomatis · menurut tipe akun") : __("otomatis {0}%", [Math.round(r.score * 100)]);
			out.push(`<span class="xm-pill" title="${by_type ? __("Dipetakan ke akun Xero default untuk tipe akun ini — periksa") : ""}">${label}</span>`);
		}
		if (r.used && !x) out.push(`<span class="xm-pill p-red">${__("dipakai, belum dipetakan")}</span>`);
		if (x && x.system_account && ["DEBTORS", "CREDITORS", "GST", "RETAINEDEARNINGS", "HISTORICAL"].includes(x.system_account))
			out.push(`<span class="xm-pill p-orange" title="${__("Akun sistem Xero tidak bisa dipakai di baris invoice atau jurnal manual")}">${__("akun sistem")} ${x.system_account}</span>`);
		const cls = { Asset: "ASSET", Liability: "LIABILITY", Equity: "EQUITY", Income: "REVENUE", Expense: "EXPENSE" }[r.root_type];
		if (x && cls && x.account_class && x.account_class !== cls) out.push(`<span class="xm-pill p-orange">${__("kelas beda")}: ${x.account_class}</span>`);
		return out.join(" ");
	}

	render_cc($r) {
		const rows = this.cc.rows.filter((r) => this.matches(r));
		const opts = (sel) =>
			`<option value="">${__("— tanpa tracking —")}</option>` +
			this.cc.options.map((o) => `<option value="${frappe.utils.escape_html(o.name)}" ${sel === o.name ? "selected" : ""}>${frappe.utils.escape_html(o.category_name + ": " + o.option_name)}</option>`).join("");
		$r.html(`<table class="xm-table">
			<thead><tr><th>${__("Cost Center ERPNext")}</th><th class="num">${__("Transaksi")}</th><th>${__("Opsi Tracking Xero")}</th><th></th></tr></thead>
			<tbody>${rows
				.map((r) => {
					const cur = this.dirty[r.name] !== undefined ? this.dirty[r.name] : r.mapped || "";
					const sg = r.suggest && r.suggest !== cur && (r.suggest_score || 0) >= 0.5 ? this.opt_by_name[r.suggest] : null;
					return `<tr data-cc="${frappe.utils.escape_html(r.name)}" class="${this.dirty[r.name] !== undefined ? "is-dirty" : ""}">
						<td><div class="xm-acc">${frappe.utils.escape_html(r.cost_center_name || r.name)}</div><div class="xm-meta">${frappe.utils.escape_html(r.parent_cost_center || "")}</div></td>
						<td class="num">${r.used || ""}</td>
						<td><select class="form-control input-xs xm-ccsel">${opts(cur)}</select>
							${sg ? `<a class="xm-sugg" data-v="${frappe.utils.escape_html(r.suggest)}">${__("Saran")}: ${frappe.utils.escape_html(sg.option_name)} <span>${Math.round(r.suggest_score * 100)}%</span></a>` : ""}</td>
						<td>${
							this.dirty[r.name] !== undefined
								? `<span class="xm-pill p-blue">${__("belum disimpan")}</span>`
								: r.mapped
								? `<span class="xm-pill">${__(r.source || "Manual")}</span>`
								: `<button class="btn btn-xs btn-default xm-create">${__("Buat opsi di Xero")}</button>`
						}</td>
					</tr>`;
				})
				.join("")}</tbody></table>`);
		$r.find(".xm-ccsel").on("change", (e) => {
			this.dirty[$(e.currentTarget).closest("tr").data("cc")] = $(e.currentTarget).val();
			this.render_rows();
		});
		$r.find(".xm-sugg").on("click", (e) => {
			this.dirty[$(e.currentTarget).closest("tr").data("cc")] = $(e.currentTarget).data("v");
			this.render_rows();
		});
		$r.find(".xm-create").on("click", async (e) => {
			const cc = $(e.currentTarget).closest("tr").data("cc");
			await frappe.call({ method: "xero_connect.api.create_tracking_option", args: { company: this.company, cost_center: cc }, freeze: true });
			frappe.show_alert({ message: __("Opsi tracking dibuat di Xero"), indicator: "green" });
			this.load();
		});
	}

	apply_suggestions() {
		let n = 0;
		if (this.tab === "coa") {
			for (const r of this.coa.rows) {
				if (!this.current(r) && r.suggest && (r.suggest_score || 0) >= 0.6) {
					this.dirty[r.name] = r.suggest;
					n++;
				}
			}
		} else {
			for (const r of this.cc.rows) {
				if (!r.mapped && this.dirty[r.name] === undefined && r.suggest && (r.suggest_score || 0) >= 0.6) {
					this.dirty[r.name] = r.suggest;
					n++;
				}
			}
		}
		frappe.show_alert({ message: n ? __("{0} saran diisi — periksa lalu Simpan", [n]) : __("Tidak ada saran dengan skor ≥ 60%"), indicator: n ? "blue" : "orange" });
		this.render_rows();
	}

	async save() {
		const entries = Object.entries(this.dirty);
		if (!entries.length) return frappe.show_alert({ message: __("Tidak ada perubahan"), indicator: "gray" });
		const coa = entries.filter(([k]) => this.coa.rows.some((r) => r.name === k)).map(([k, v]) => ({ erp_account: k, xero_account: v, source: "Manual" }));
		const cc = entries.filter(([k]) => this.cc.rows.some((r) => r.name === k)).map(([k, v]) => ({ cost_center: k, tracking_option: v, source: "Manual" }));
		if (coa.length) await frappe.call({ method: "xero_connect.api.save_mapping", args: { company: this.company, rows: JSON.stringify(coa) }, freeze: true });
		if (cc.length) await frappe.call({ method: "xero_connect.api.save_cc_mapping", args: { company: this.company, rows: JSON.stringify(cc) }, freeze: true });
		frappe.show_alert({ message: __("{0} mapping disimpan. Jalankan Sinkron ulang mode \"Kirim yang berubah\" untuk memperbarui dokumen yang sudah di Xero.", [entries.length]), indicator: "green" }, 8);
		this.load();
	}

	async pull() {
		await frappe.call({ method: "xero_connect.api.pull_masters", args: { company: this.company }, freeze: true, freeze_message: __("Menarik COA…") });
		await frappe.call({ method: "xero_connect.api.pull_tracking", args: { company: this.company, automap_: 0 }, freeze: true });
		this.load();
	}

	css() {
		if (document.getElementById("xm-css")) return;
		$(`<style id="xm-css">
		.xm { display: flex; flex-direction: column; gap: 14px; padding-bottom: 40px; }
		.xm-card { background: var(--card-bg); border: 1px solid var(--border-color); border-radius: 12px; padding: 14px 16px; }
		.xm-tabs { display: flex; gap: 6px; }
		.xm-tab { border: 1px solid var(--border-color); background: var(--card-bg); border-radius: 10px; padding: 7px 14px; font-weight: 600; color: var(--text-muted); }
		.xm-tab.on { color: var(--text-color); border-color: var(--primary); box-shadow: inset 0 -2px 0 var(--primary); }
		.xm-badge { background: #fdecec; color: #b42318; border-radius: 99px; padding: 0 7px; font-size: 11px; margin-left: 4px; }
		.xm-help-row { display: flex; gap: 16px; align-items: center; justify-content: space-between; flex-wrap: wrap; }
		.xm-filter { display: flex; gap: 6px; }
		.xm-table { width: 100%; font-size: 13px; }
		.xm-table th { font-size: 11px; text-transform: uppercase; color: var(--text-muted); padding: 6px; border-bottom: 1px solid var(--border-color); }
		.xm-table td { padding: 8px 6px; border-bottom: 1px solid var(--border-color); vertical-align: top; }
		.xm-table td:nth-child(3) { width: 38%; }
		.xm-table .num { text-align: right; font-variant-numeric: tabular-nums; width: 80px; }
		.xm-table tr.is-dirty { background: rgba(19, 181, 234, .06); }
		.xm-acc { font-weight: 600; }
		.xm-meta { font-size: 12px; color: var(--text-muted); }
		.xm-sugg { display: inline-block; font-size: 12px; margin-top: 4px; cursor: pointer; }
		.xm-sugg span { color: var(--text-muted); }
		.xm-pill { display: inline-block; font-size: 11px; padding: 1px 8px; border-radius: 99px; background: var(--control-bg); color: var(--text-muted); margin: 0 4px 4px 0; }
		.xm-pill.p-red { background: #fdecec; color: #b42318; }
		.xm-pill.p-orange { background: #fff4e0; color: #9a5b00; }
		.xm-pill.p-blue { background: #e7f7fd; color: #0b6f91; }
		</style>`).appendTo("head");
	}
}
