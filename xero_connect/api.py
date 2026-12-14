"""Endpoint untuk Xero Settings, Xero Dashboard, Xero COA Mapping, dan tombol di form dokumen."""

import json
from datetime import timedelta

import frappe
from frappe import _
from urllib.parse import quote

from frappe.utils import add_days, cint, flt, getdate, now_datetime, nowdate

from xero_connect import client, mapping, sync
from xero_connect.client import XeroError

READERS = {"System Manager", "Xero Manager", "Accounts Manager", "Accounts User"}
MANAGERS = {"System Manager", "Xero Manager", "Accounts Manager"}


def _has(roles):
	return frappe.session.user == "Administrator" or bool(set(frappe.get_roles()) & roles)


def _require(roles=MANAGERS):
	if not _has(roles):
		frappe.throw(_("Anda tidak punya akses ke Xero Connect."), frappe.PermissionError)


def has_app_permission():
	return _has(READERS)


def _companies(company=None):
	rows = client.connected_companies()
	if company:
		if company not in rows:
			frappe.throw(_("Company {0} belum punya Xero Connection aktif yang sudah memilih organisasi Xero.").format(company))
		return [company]
	return rows


# ───────────────────────── Koneksi (per Xero Connection) ─────────────────────────

ADMINS = {"System Manager", "Xero Manager"}


@frappe.whitelist(methods=["POST"])
def connect(connection):
	_require(ADMINS)
	conn = frappe.get_doc("Xero Connection", connection)
	if conn.sandbox_mode:
		client.connect_sandbox(conn)
		return {"sandbox": 1}
	return {"url": client.authorize_url(conn)}


@frappe.whitelist()
def oauth_callback(code=None, state=None, error=None, **kwargs):
	"""Redirect URI Xero (satu untuk semua koneksi; `state` menunjuk Xero Connection yang sedang dihubungkan).
	Pengguna sedang login di Desk (cookie sesi ikut), jadi tidak perlu allow_guest."""
	if frappe.session.user == "Guest":
		frappe.throw(_("Login ke ERPNext dulu, lalu ulangi Hubungkan ke Xero."), frappe.PermissionError)
	_require(ADMINS)
	if error:
		frappe.throw(_("Xero menolak otorisasi: {0}").format(error))
	name = client.check_state(state)
	conn = frappe.get_doc("Xero Connection", name)
	client.exchange_code(conn, code)
	try:
		orgs = client.connections(conn)
		if len(orgs) == 1 or conn.tenant_id:
			pick = next((o for o in orgs if o["tenantId"] == conn.tenant_id), orgs[0] if len(orgs) == 1 else None)
			if pick:
				_choose(conn, pick["tenantId"])
	except Exception:
		frappe.log_error(title="Xero: gagal memuat organisasi setelah otorisasi")
	frappe.db.commit()
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = f"/app/xero-connection/{quote(name)}?connected=1"


@frappe.whitelist(methods=["POST"])
def disconnect(connection):
	_require(ADMINS)
	client.disconnect(frappe.get_doc("Xero Connection", connection))
	return "ok"


@frappe.whitelist()
def load_tenants(connection):
	"""Organisasi Xero yang diizinkan token koneksi ini + Company lain yang sudah memakainya."""
	_require(ADMINS)
	conn = frappe.get_doc("Xero Connection", connection)
	used = dict(frappe.get_all("Xero Connection", {"tenant_id": ("is", "set"), "name": ("!=", conn.name)}, ["tenant_id", "company"], as_list=True))
	return [{"tenant_id": o["tenantId"], "tenant_name": o["tenantName"], "used_by": used.get(o["tenantId"]), "current": o["tenantId"] == conn.tenant_id} for o in client.connections(conn)]


@frappe.whitelist(methods=["POST"])
def choose_tenant(connection, tenant_id):
	_require(ADMINS)
	conn = frappe.get_doc("Xero Connection", connection)
	if not any(o["tenantId"] == tenant_id for o in client.connections(conn)):
		frappe.throw(_("Organisasi Xero ini tidak diizinkan untuk token koneksi {0}.").format(connection))
	other = frappe.db.get_value("Xero Connection", {"tenant_id": tenant_id, "name": ("!=", conn.name)}, "company")
	if other:
		frappe.throw(_("Organisasi Xero ini sudah dipakai Company {0}. Satu organisasi Xero hanya untuk satu Company.").format(other))
	return _choose(conn, tenant_id).tenant_name


def _choose(conn, tenant_id):
	if conn.tenant_id and conn.tenant_id != tenant_id and frappe.db.exists("Xero Sync Record", {"company": conn.company, "status": "Synced"}):
		frappe.throw(_("Company {0} sudah punya dokumen tersinkron ke organisasi Xero lain. Mengganti organisasi akan membuat dokumen ganda.").format(conn.company))
	frappe.db.set_value("Xero Connection", conn.name, "tenant_id", tenant_id)
	return client.load_organisation(frappe.get_doc("Xero Connection", conn.name))


@frappe.whitelist()
def connections_overview():
	_require(READERS)
	rows = frappe.get_all(
		"Xero Connection",
		fields=["name", "company", "enabled", "sandbox_mode", "connection_status", "tenant_name", "webhook_enabled", "webhook_last_at"],
		order_by="company asc",
	)
	return rows


@frappe.whitelist()
def next_runs(expr):
	from xero_connect.tasks import next_runs as nr

	return [str(d)[:16] for d in nr(expr)]


# ───────────────────────── Master & mapping ─────────────────────────


@frappe.whitelist(methods=["POST"])
def pull_masters(company=None):
	_require()
	out = {}
	for c in _companies(company):
		out[c] = {"accounts": mapping.pull_accounts(c), "contacts_matched": mapping.pull_contacts(c)}
	frappe.db.commit()
	return out


@frappe.whitelist(methods=["POST"])
def automap(company=None, min_score=0.75):
	_require()
	out = {c: mapping.automap(c, flt(min_score) or 0.75) for c in _companies(company)}
	frappe.db.commit()
	return out


@frappe.whitelist()
def coa_rows(company, show="used"):
	"""Baris halaman Xero COA Mapping: akun ERPNext (leaf) + mapping + saran + jumlah transaksi."""
	_require(READERS)
	accounts = frappe.get_all(
		"Account",
		{"company": company, "is_group": 0, "disabled": 0},
		["name", "account_name", "account_number", "root_type", "account_type", "parent_account"],
		order_by="root_type asc, lft asc",
	)
	used = dict(
		frappe.db.sql(
			"""select account, count(*) from `tabGL Entry` where company=%s and is_cancelled=0 group by account""",
			company,
		)
	)
	maps = {
		m.erp_account: m
		for m in frappe.get_all("Xero Account Map", {"company": company}, ["erp_account", "xero_account", "xero_code", "xero_account_name", "source", "score"])
	}
	sugg = {s["erp_account"]: s for s in mapping.suggest(company)}
	rows = []
	for a in accounts:
		m = maps.get(a.name)
		row = dict(a, used=cint(used.get(a.name)), mapped=m and m.xero_account, xero_code=m and m.xero_code, xero_account_name=m and m.xero_account_name, source=m and m.source, score=m and m.score)
		sg = sugg.get(a.name) or {}
		row["suggest"] = sg.get("xero_account")
		row["suggest_score"] = sg.get("score")
		if show == "used" and not row["used"] and not row["mapped"]:
			continue
		if show == "unmapped" and row["mapped"]:
			continue
		rows.append(row)
	xero = frappe.get_all(
		"Xero Account",
		{"company": company, "status": "ACTIVE"},
		["name", "code", "account_name", "account_type", "account_class", "system_account"],
		order_by="code asc",
	)
	return {"rows": rows, "xero_accounts": xero, "total_used_unmapped": sum(1 for a in accounts if used.get(a.name) and not (maps.get(a.name) and maps[a.name].xero_account))}


@frappe.whitelist(methods=["POST"])
def save_mapping(company, rows):
	_require()
	rows = json.loads(rows) if isinstance(rows, str) else rows
	n = 0
	for r in rows:
		if r.get("xero_account"):
			mapping.set_map(company, r["erp_account"], r["xero_account"], source=r.get("source") or "Manual", score=r.get("score"))
			n += 1
		elif frappe.db.exists("Xero Account Map", r["erp_account"]):
			frappe.delete_doc("Xero Account Map", r["erp_account"], ignore_permissions=True)
			n += 1
	frappe.db.commit()
	return n


@frappe.whitelist(methods=["POST"])
def pull_tracking(company=None, automap_=1):
	"""Tarik Tracking Category dari Xero lalu peta Cost Center (buat opsi baru bila diizinkan)."""
	_require()
	out = {}
	for c in _companies(company):
		n = mapping.pull_tracking(c)
		out[c] = {"options": n, **(mapping.automap_cc(c) if cint(automap_) else {})}
	frappe.db.commit()
	return out


@frappe.whitelist()
def cc_rows(company):
	_require(READERS)
	maps = {m.cost_center: m for m in frappe.get_all("Xero Cost Center Map", {"company": company}, ["cost_center", "tracking_option", "option_name", "category_name", "source", "score"])}
	used = dict(frappe.db.sql("select cost_center, count(*) from `tabGL Entry` where company=%s and is_cancelled=0 group by cost_center", company))
	sugg = {s["cost_center"]: s for s in mapping.suggest_cc(company)} if frappe.db.exists("Xero Tracking Option", {"company": company}) else {}
	rows = []
	for cc in frappe.get_all("Cost Center", {"company": company, "is_group": 0, "disabled": 0}, ["name", "cost_center_name", "parent_cost_center"], order_by="lft asc"):
		m = maps.get(cc.name)
		sg = sugg.get(cc.name) or {}
		rows.append(dict(cc, used=cint(used.get(cc.name)), mapped=m and m.tracking_option, option_name=m and m.option_name, source=m and m.source, suggest=sg.get("tracking_option"), suggest_score=sg.get("score")))
	t = client.tenant_for(company)
	opts = frappe.get_all("Xero Tracking Option", {"company": company, "status": "ACTIVE"}, ["name", "category_name", "option_name"], order_by="category_name asc, option_name asc")
	return {"rows": rows, "options": opts, "category": t.tracking_category or "Cost Center", "create_missing": cint(t.create_tracking_options)}


@frappe.whitelist(methods=["POST"])
def save_cc_mapping(company, rows):
	_require()
	rows = json.loads(rows) if isinstance(rows, str) else rows
	n = 0
	for r in rows:
		if r.get("tracking_option"):
			mapping.set_cc_map(company, r["cost_center"], r["tracking_option"], source=r.get("source") or "Manual")
		elif frappe.db.exists("Xero Cost Center Map", r["cost_center"]):
			frappe.delete_doc("Xero Cost Center Map", r["cost_center"], ignore_permissions=True)
		n += 1
	frappe.db.commit()
	return n


@frappe.whitelist(methods=["POST"])
def create_tracking_option(company, cost_center):
	"""Buat opsi tracking baru di Xero untuk satu cost center lalu petakan."""
	_require()
	opt = mapping._create_option(company, cost_center)
	mapping.set_cc_map(company, cost_center, opt, source="Dibuat di Xero", score=1)
	frappe.db.commit()
	return opt


# ───────────────────────── Sinkron ─────────────────────────


@frappe.whitelist(methods=["POST"])
def sync_now(company=None, wait=0):
	_require()
	if cint(wait):
		return {"log": sync.run(trigger="Manual", company=company or None)}
	sync.enqueue_run(trigger="Manual", company=company or None)
	return {"queued": 1}


@frappe.whitelist(methods=["POST"])
def resync(company, from_date=None, to_date=None, modules=None, accounts=None, mode="changed", wait=0):
	_require()
	if mode not in ("pending", "changed", "force"):
		frappe.throw(_("Mode tidak dikenal."))
	_companies(company)
	kw = dict(trigger="Resync", company=company, from_date=from_date or None, to_date=to_date or None, modules=modules, accounts=accounts, mode=mode)
	if cint(wait):
		return {"log": sync.run(**kw)}
	sync.enqueue_run(**kw)
	return {"queued": 1}


@frappe.whitelist(methods=["POST"])
def push_doc(doctype, name, mode="force"):
	if doctype not in sync.MODULES:
		frappe.throw(_("Dokumen ini tidak disinkron ke Xero."))
	_require()
	frappe.has_permission(doctype, "read", name, throw=True)
	res = sync.push(doctype, name, mode=mode)
	frappe.db.commit()
	return dict(res, info=doc_info(doctype, name))


@frappe.whitelist(methods=["POST"])
def retry(names):
	_require()
	names = json.loads(names) if isinstance(names, str) else names
	out = []
	for n in names[:200]:
		r = frappe.db.get_value("Xero Sync Record", n, ["reference_doctype", "reference_name"], as_dict=True)
		if r:
			out.append(dict(sync.push(r.reference_doctype, r.reference_name, mode="force"), name=n))
			frappe.db.commit()
	return out


@frappe.whitelist(methods=["POST"])
def pull_status(company=None):
	_require(READERS)
	n = 0
	stats = {}
	for c in _companies(company):
		n += sync.refresh_records(company=c, stats=stats)
		frappe.cache.delete_value(f"xero_arap:{c}")
	frappe.response["payments_imported"] = stats.get("payments", 0)
	frappe.response["payment_errors"] = stats.get("payment_errors", [])
	return n


@frappe.whitelist()
def doc_info(doctype, name):
	if not _has(READERS):
		return None
	from xero_connect.xero_connect.doctype.xero_sync_record.xero_sync_record import record_name

	rn = record_name(doctype, name)
	if not frappe.db.exists("Xero Sync Record", rn):
		return {"record": None}
	rec = frappe.get_doc("Xero Sync Record", rn)
	t = frappe.db.get_value("Xero Connection", rec.company, ["sandbox_mode", "short_code"], as_dict=True) or frappe._dict(sandbox_mode=1)
	out = {
		"record": {k: rec.get(k) for k in ("name", "status", "xero_type", "xero_id", "xero_number", "xero_status", "total", "amount_due", "amount_paid", "last_synced_at", "last_error", "attempts")},
		"sandbox": cint(t.sandbox_mode),
		"url": None if t.sandbox_mode else client.deep_link(rec.xero_type, rec.xero_id, t.short_code),
	}
	return out


@frappe.whitelist()
def xero_object(doctype, name):
	"""Objek di Xero (JSON) untuk dokumen ini — dipakai tombol 'Lihat di Xero' pada mode sandbox."""
	_require(READERS)
	info = doc_info(doctype, name)
	rec = (info or {}).get("record")
	if not rec or not rec.get("xero_id"):
		frappe.throw(_("Dokumen ini belum ada di Xero."))
	company = frappe.db.get_value(doctype, name, "company")
	tid = client.tenant_for(company).tenant_id
	paths = {"Invoice": "/Invoices/", "Bill": "/Invoices/", "Credit Note": "/CreditNotes/", "Manual Journal": "/ManualJournals/", "Payment": "/Payments/"}
	if rec["xero_type"] == "Bank Transfer":
		from xero_connect import sandbox

		return sandbox.get_object(company, "Bank Transfer", rec["xero_id"]) if client.is_sandbox(company) else {"BankTransferID": rec["xero_id"]}
	if rec["xero_type"] == "Payment":
		refs = json.loads(frappe.db.get_value("Xero Sync Record", rec["name"], "xero_refs") or "[]")
		return [client.request("GET", paths["Payment"] + p["PaymentID"], tid)["Payments"][0] for p in refs]
	data = client.request("GET", paths[rec["xero_type"]] + rec["xero_id"], tid)
	return next(iter(v for k, v in data.items() if isinstance(v, list)), [None])[0]


# ───────────────────────── Dashboard ─────────────────────────


@frappe.whitelist()
def dashboard(company=None):
	_require(READERS)
	s = frappe.get_cached_doc("Xero Settings")
	conns = frappe.get_all(
		"Xero Connection",
		{"enabled": 1, "tenant_id": ("is", "set")},
		["company", "tenant_name", "short_code", "sandbox_mode", "connection_status", "webhook_enabled", "webhook_last_at", "webhook_last_status", "payment_owner"],
		order_by="company asc",
	)
	companies = [c.company for c in conns]
	company = company if company in companies else (companies[0] if companies else None)
	cur = next((c for c in conns if c.company == company), frappe._dict())
	out = {
		"settings": {
			"enabled": cint(s.enabled),
			"sandbox": cint(cur.sandbox_mode),
			"connection_status": cur.connection_status,
			"connection": company,
			"payment_owner": cur.payment_owner or "ERPNext",
			"webhook": {"enabled": cint(cur.webhook_enabled), "last_at": cur.webhook_last_at, "last_status": cur.webhook_last_status},
			"total_connections": frappe.db.count("Xero Connection"),
			"auto_sync": cint(s.auto_sync),
			"sync_cron": s.sync_cron,
			"last_run": s.last_run,
			"last_run_status": s.last_run_status,
			"sync_from_date": s.sync_from_date,
			"modules": {dt: cint(s.get(f)) for dt, f in sync.MODULES.items()},
		},
		"companies": [{"company": c.company, "tenant_name": c.tenant_name, "short_code": c.short_code} for c in conns],
		"company": company,
		"can_manage": _has(MANAGERS),
	}
	if s.sync_cron and cint(s.auto_sync):
		try:
			from xero_connect.tasks import next_runs as nr

			out["settings"]["next_run"] = str(nr(s.sync_cron, 1)[0])[:16]
		except Exception:
			pass
	if not company:
		return out
	out["modules"] = _module_stats(company, s)
	out["chart"] = _chart(company)
	out["errors"] = frappe.get_all(
		"Xero Sync Record",
		{"company": company, "status": "Error"},
		["name", "reference_doctype", "reference_name", "posting_date", "party", "last_error", "attempts", "last_synced_at"],
		order_by="last_synced_at desc",
		limit_page_length=50,
	)
	out["logs"] = frappe.get_all(
		"Xero Sync Log",
		{},
		["name", "trigger", "status", "started_at", "finished_at", "company", "modules", "total", "ok", "errors", "skipped", "message", "user"],
		order_by="creation desc",
		limit_page_length=15,
	)
	out["mapping"] = {
		"xero_accounts": frappe.db.count("Xero Account", {"company": company, "status": "ACTIVE"}),
		"mapped": frappe.db.count("Xero Account Map", {"company": company, "xero_account": ("is", "set")}),
		"cost_centers": frappe.db.count("Cost Center", {"company": company, "is_group": 0, "disabled": 0}),
		"cc_mapped": frappe.db.count("Xero Cost Center Map", {"company": company, "tracking_option": ("is", "set")}),
		"send_cost_center": cint(s.send_cost_center),
	}
	if cur.sandbox_mode:
		from xero_connect import sandbox

		out["sandbox_org"] = sandbox.summary(company)
	return out


def _module_stats(company, s):
	stats = []
	from_date = s.sync_from_date
	for dt in sync.MODULES:
		counts = dict(
			frappe.db.sql(
				"select status, count(*) from `tabXero Sync Record` where company=%s and reference_doctype=%s group by status",
				(company, dt),
			)
		)
		cond = "and posting_date >= %(fd)s" if from_date else ""
		unsynced = frappe.db.sql(
			f"""select count(*) from `tab{dt}` d where d.company=%(c)s and d.docstatus=1 {cond}
			and not exists (select 1 from `tabXero Sync Record` r where r.reference_doctype=%(dt)s and r.reference_name=d.name)""",
			{"c": company, "fd": from_date, "dt": dt},
		)[0][0]
		stats.append(
			{
				"doctype": dt,
				"label": sync.MODULE_LABEL[dt],
				"enabled": cint(s.get(sync.MODULES[dt])),
				"synced": cint(counts.get("Synced")),
				"error": cint(counts.get("Error")),
				"skipped": cint(counts.get("Skipped")),
				"voided": cint(counts.get("Voided")),
				"pending": cint(counts.get("Pending")) + cint(unsynced),
			}
		)
	return stats


def _chart(company, days=14):
	start = add_days(nowdate(), -(days - 1))
	rows = frappe.db.sql(
		"""select date(last_synced_at) d, status, count(*) n from `tabXero Sync Record`
		where company=%s and last_synced_at >= %s group by date(last_synced_at), status""",
		(company, start),
		as_dict=True,
	)
	labels = [str(add_days(start, i)) for i in range(days)]
	synced = {str(r.d): r.n for r in rows if r.status in ("Synced", "Voided")}
	errors = {str(r.d): r.n for r in rows if r.status == "Error"}
	return {"labels": labels, "synced": [synced.get(d, 0) for d in labels], "errors": [errors.get(d, 0) for d in labels]}


@frappe.whitelist()
def ar_ap(company, refresh=0):
	"""Piutang/utang: outstanding ERPNext vs AmountDue Xero, aging dari Xero, 8 kontak teratas."""
	_require(READERS)
	key = f"xero_arap:{company}"
	if not cint(refresh):
		cached = frappe.cache.get_value(key)
		if cached:
			return cached
	tid = client.tenant_for(company).tenant_id
	invoices, page = [], 1
	while page <= 20:
		rows = client.request("GET", "/Invoices", tid, params={"Statuses": "AUTHORISED", "page": page}).get("Invoices") or []
		invoices += rows
		if len(rows) < 100:
			break
		page += 1
	today = getdate(nowdate())
	synced_ids = set(frappe.get_all("Xero Sync Record", {"company": company, "xero_type": ("in", ("Invoice", "Bill"))}, pluck="xero_id"))
	out = {}
	for side, typ, dt in (("ar", "ACCREC", "Sales Invoice"), ("ap", "ACCPAY", "Purchase Invoice")):
		rows = [x for x in invoices if x["Type"] == typ and flt(x.get("AmountDue")) > 0]
		buckets = {"0-30": 0.0, "31-60": 0.0, "61-90": 0.0, ">90": 0.0, "belum jatuh tempo": 0.0}
		contacts = {}
		for x in rows:
			due = client.xdate(x.get("DueDateString") or x.get("DueDate") or x.get("DateString") or x.get("Date"))
			age = (today - due).days
			amt = flt(x["AmountDue"])
			b = "belum jatuh tempo" if age < 0 else "0-30" if age <= 30 else "31-60" if age <= 60 else "61-90" if age <= 90 else ">90"
			buckets[b] += amt
			name = (x.get("Contact") or {}).get("Name") or "-"
			contacts[name] = contacts.get(name, 0) + amt
		erp = frappe.db.sql(
			f"select coalesce(sum(outstanding_amount),0) from `tab{dt}` where company=%s and docstatus=1",
			company,
		)[0][0]
		erp_synced = frappe.db.sql(
			f"""select coalesce(sum(d.outstanding_amount),0) from `tab{dt}` d
			join `tabXero Sync Record` r on r.reference_doctype=%s and r.reference_name=d.name and r.status='Synced'
			where d.company=%s and d.docstatus=1""",
			(dt, company),
		)[0][0]
		xero_total = sum(flt(x["AmountDue"]) for x in rows)
		xero_from_erp = sum(flt(x["AmountDue"]) for x in rows if x["InvoiceID"] in synced_ids)
		out[side] = {
			"xero_total": xero_total,
			"xero_count": len(rows),
			"xero_from_erpnext": xero_from_erp,
			"xero_native": xero_total - xero_from_erp,
			"erpnext_total": flt(erp),
			"erpnext_synced": flt(erp_synced),
			"diff_synced": flt(erp_synced) - xero_from_erp,
			"aging": buckets,
			"top": sorted(({"contact": k, "amount": v} for k, v in contacts.items()), key=lambda r: -r["amount"])[:8],
		}
	out["currency"] = client.tenant_for(company).base_currency or frappe.get_cached_value("Company", company, "default_currency")
	out["fetched_at"] = str(now_datetime())[:19]
	frappe.cache.set_value(key, out, expires_in_sec=300)
	return out


@frappe.whitelist()
def journals(company, limit=15):
	_require(READERS)
	tid = client.tenant_for(company).tenant_id
	rows = client.request("GET", "/ManualJournals", tid, params={"page": 1}).get("ManualJournals") or []
	by_id = dict(frappe.get_all("Xero Sync Record", {"company": company, "xero_type": "Manual Journal"}, ["xero_id", "reference_name"], as_list=True))
	out = []
	for mj in rows[: cint(limit) or 15]:
		total = sum(flt(li.get("LineAmount")) for li in mj.get("JournalLines") or [] if flt(li.get("LineAmount")) > 0)
		out.append(
			{
				"id": mj["ManualJournalID"],
				"date": str(client.xdate(mj.get("Date")) or ""),
				"narration": mj.get("Narration"),
				"status": mj.get("Status"),
				"total": total,
				"lines": len(mj.get("JournalLines") or []),
				"erpnext": by_id.get(mj["ManualJournalID"]),
			}
		)
	return out
