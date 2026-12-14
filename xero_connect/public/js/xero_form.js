// Bagian "Xero" di Sales Invoice, Purchase Invoice, Payment Entry, Journal Entry.
(() => {
	const COLORS = { Synced: "green", Error: "red", Pending: "orange", Skipped: "gray", Voided: "gray" };
	const can = () => frappe.user.has_role(["System Manager", "Xero Manager", "Accounts Manager"]);
	const handler = {
		refresh(frm) {
			if (frm.is_new() || frm.doc.docstatus === 0) return;
			const st = frm.doc.xero_sync_status;
			if (st) {
				const label = st === "Synced" ? `Xero: ${frm.doc.xero_status || "OK"}${frm.doc.xero_number ? " · " + frm.doc.xero_number : ""}` : `Xero: ${__(st)}`;
				frm.dashboard.add_indicator(label, COLORS[st] || "gray");
			}
			if (!frappe.user.has_role(["System Manager", "Xero Manager", "Accounts Manager", "Accounts User"])) return;
			if (frm.doc.docstatus === 1 && can()) {
				frm.add_custom_button(st === "Synced" ? __("Kirim ulang ke Xero") : __("Kirim ke Xero"), () => push(frm), __("Xero"));
			}
			if (frm.doc.xero_id) frm.add_custom_button(__("Lihat di Xero"), () => view(frm), __("Xero"));
			if (st) frm.add_custom_button(__("Riwayat sinkron"), () => frappe.set_route("List", "Xero Sync Record", { reference_name: frm.doc.name }), __("Xero"));
			if (st === "Error") {
				frappe.call({ method: "xero_connect.api.doc_info", args: { doctype: frm.doctype, name: frm.docname } }).then((r) => {
					const rec = r.message && r.message.record;
					if (rec && rec.last_error) frm.dashboard.set_headline_alert(`<b>${__("Gagal dikirim ke Xero")}:</b> ${frappe.utils.escape_html(rec.last_error)}`, "red");
				});
			}
		},
	};

	function push(frm) {
		frappe
			.call({ method: "xero_connect.api.push_doc", args: { doctype: frm.doctype, name: frm.docname, mode: "force" }, freeze: true, freeze_message: __("Mengirim ke Xero…") })
			.then((r) => {
				const m = r.message || {};
				frappe.show_alert({ message: m.status === "Synced" ? __("Terkirim ke Xero") : `${__(m.status)}: ${m.message || ""}`, indicator: COLORS[m.status] || "orange" }, 8);
				frm.reload_doc();
			});
	}

	function view(frm) {
		frappe.call({ method: "xero_connect.api.doc_info", args: { doctype: frm.doctype, name: frm.docname } }).then((r) => {
			const info = r.message || {};
			if (info.url) return window.open(info.url, "_blank");
			frappe.call({ method: "xero_connect.api.xero_object", args: { doctype: frm.doctype, name: frm.docname } }).then((o) => {
				const d = new frappe.ui.Dialog({ title: __("Objek di Xero (Sandbox)"), size: "large", fields: [{ fieldname: "html", fieldtype: "HTML" }] });
				d.fields_dict.html.$wrapper.html(`<pre style="max-height:60vh;overflow:auto;font-size:12px">${frappe.utils.escape_html(JSON.stringify(o.message, null, 2))}</pre>`);
				d.show();
			});
		});
	}

	for (const dt of ["Sales Invoice", "Purchase Invoice", "Payment Entry", "Journal Entry"]) frappe.ui.form.on(dt, handler);
})();
