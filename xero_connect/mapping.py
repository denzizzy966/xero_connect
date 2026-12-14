"""Master data Xero & pemetaan: COA (Xero Account Map) dan kontak (Xero Contact Map)."""

import re
from difflib import SequenceMatcher

import frappe
from frappe import _
from frappe.utils import cint

from xero_connect import client

# Akun sistem Xero yang tidak boleh dipakai di baris invoice/bill/jurnal manual.
SYSTEM_BLOCKED = ("DEBTORS", "CREDITORS", "GST", "RETAINEDEARNINGS", "HISTORICAL", "TRACKINGTRANSFERS")

# Kecocokan tipe akun ERPNext ↔ kelas/tipe Xero (untuk saran otomatis).
ROOT_TO_CLASS = {"Asset": "ASSET", "Liability": "LIABILITY", "Equity": "EQUITY", "Income": "REVENUE", "Expense": "EXPENSE"}


# ───────────────────────── Tarik master ─────────────────────────


def pull_accounts(company):
	t = client.tenant_for(company)
	rows = client.request("GET", "/Accounts", t.tenant_id).get("Accounts") or []
	seen = set()
	for a in rows:
		existing = frappe.db.get_value("Xero Account", {"company": company, "account_id": a["AccountID"]}, "name")
		doc = frappe.get_doc("Xero Account", existing) if existing else frappe.new_doc("Xero Account")
		doc.update(
			{
				"company": company,
				"tenant_id": t.tenant_id,
				"account_id": a["AccountID"],
				"code": a.get("Code") or "",
				"account_name": a.get("Name"),
				"account_type": a.get("Type"),
				"account_class": a.get("Class"),
				"status": a.get("Status"),
				"system_account": a.get("SystemAccount") or "",
				"enable_payments": 1 if (a.get("EnablePaymentsToAccount") or a.get("Type") == "BANK") else 0,
				"tax_type": a.get("TaxType"),
			}
		)
		doc.flags.ignore_permissions = True
		doc.save() if existing else doc.insert()
		seen.add(doc.name)
	# akun yang dihapus di Xero → tandai, jangan hapus (mungkin sudah dipakai di mapping)
	for name in frappe.get_all("Xero Account", {"company": company, "name": ("not in", list(seen) or [""])}, pluck="name"):
		frappe.db.set_value("Xero Account", name, "status", "DELETED")
	return len(rows)


def pull_contacts(company):
	"""Cocokkan kontak Xero yang sudah ada dengan Customer/Supplier (nama sama persis) → Xero Contact Map."""
	t = client.tenant_for(company)
	n, page = 0, 1
	while True:
		rows = client.request("GET", "/Contacts", t.tenant_id, params={"page": page}).get("Contacts") or []
		for c in rows:
			for party_type in ("Customer", "Supplier"):
				name_field = "customer_name" if party_type == "Customer" else "supplier_name"
				party = frappe.db.get_value(party_type, {name_field: c["Name"]}, "name")
				if party and not _contact_map(company, party_type, party):
					_save_contact_map(company, party_type, party, c["ContactID"], c["Name"])
					n += 1
		if len(rows) < 100:
			break
		page += 1
	return n


# ───────────────────────── COA ─────────────────────────


def _norm(name, abbr=None):
	s = (name or "").lower()
	if abbr:
		s = re.sub(rf"\s*-\s*{re.escape(abbr.lower())}\s*$", "", s)
	s = re.sub(r"^\s*[\d.]+\s*-\s*", "", s)  # nomor akun di depan "1110 - "
	s = s.replace("&", " and ")
	s = re.sub(r"[^a-z0-9 ]+", " ", s)
	return re.sub(r"\s+", " ", s).strip()


def _type_ok(erp, xero):
	"""Skor kecocokan tipe 0..1."""
	at, root = erp.account_type or "", erp.root_type or ""
	xt, xc = xero.account_type or "", xero.account_class or ""
	if at in ("Bank", "Cash"):
		return 1.0 if xt == "BANK" else 0.0
	if at == "Receivable":
		return 1.0 if xero.system_account == "DEBTORS" else 0.0
	if at == "Payable":
		return 1.0 if xero.system_account == "CREDITORS" else 0.0
	if at == "Fixed Asset" or at == "Accumulated Depreciation":
		return 1.0 if xt == "FIXED" else 0.2
	if at == "Depreciation":
		return 1.0 if xt == "DEPRECIATN" else 0.4
	if at == "Round Off":
		return 1.0 if xero.system_account == "ROUNDING" else 0.3
	want = ROOT_TO_CLASS.get(root)
	return 1.0 if want and want == xc else 0.0


def suggest(company, accounts=None):
	"""Saran akun Xero untuk tiap akun ERPNext (leaf). Kembalikan list dict + skor 0..1."""
	abbr = frappe.get_cached_value("Company", company, "abbr")
	filters = {"company": company, "is_group": 0, "disabled": 0}
	if accounts:
		filters["name"] = ("in", accounts)
	erp_accounts = frappe.get_all("Account", filters, ["name", "account_name", "account_number", "account_type", "root_type"])
	xero = frappe.get_all(
		"Xero Account",
		{"company": company, "status": "ACTIVE"},
		["name", "code", "account_name", "account_type", "account_class", "system_account"],
	)
	out = []
	for e in erp_accounts:
		en = _norm(e.account_name, abbr)
		best, best_score = None, 0.0
		for x in xero:
			tscore = _type_ok(e, x)
			if tscore == 0:
				continue
			if e.account_number and x.code and str(e.account_number) == str(x.code):
				score = 1.0
			else:
				xn = _norm(x.account_name)
				ratio = SequenceMatcher(None, en, xn).ratio()
				words_e, words_x = set(en.split()), set(xn.split())
				overlap = len(words_e & words_x) / max(len(words_e | words_x), 1)
				score = max(ratio, overlap) * 0.85 + tscore * 0.15
			if score > best_score:
				best, best_score = x, score
		out.append({"erp_account": e.name, "xero_account": best and best.name, "score": round(best_score, 2)})
	return out


def automap(company, min_score=0.75, overwrite=False):
	"""Simpan saran dengan skor ≥ min_score sebagai mapping (Sumber = Auto). Mapping Manual tidak ditimpa."""
	made = 0
	for s in suggest(company):
		if not s["xero_account"] or s["score"] < min_score:
			continue
		cur = frappe.db.get_value("Xero Account Map", s["erp_account"], ["source", "xero_account"], as_dict=True)
		if cur and (cur.source == "Manual" or not overwrite) and cur.xero_account:
			continue
		set_map(company, s["erp_account"], s["xero_account"], source="Auto", score=s["score"])
		made += 1
	return made


def set_map(company, erp_account, xero_account, source="Manual", score=None):
	if frappe.db.exists("Xero Account Map", erp_account):
		doc = frappe.get_doc("Xero Account Map", erp_account)
	else:
		doc = frappe.new_doc("Xero Account Map")
		doc.erp_account = erp_account
	doc.company = company
	doc.xero_account = xero_account or None
	doc.source = source
	if score is not None:
		doc.score = score
	doc.flags.ignore_permissions = True
	doc.save()
	return doc


def xero_code(company, erp_account, fallback=None):
	"""Kode akun Xero untuk akun ERPNext. Kembalikan (code, xero_account_info) atau raise XeroMapError."""
	row = frappe.db.get_value("Xero Account Map", erp_account, ["xero_account", "company"], as_dict=True)
	if row and row.xero_account:
		x = frappe.db.get_value("Xero Account", row.xero_account, ["code", "account_type", "system_account", "status", "enable_payments", "account_name"], as_dict=True)
		if x and x.status == "ACTIVE":
			return x.code, x
	if fallback:
		x = frappe.db.get_value("Xero Account", {"company": company, "code": fallback}, ["code", "account_type", "system_account", "status", "enable_payments", "account_name"], as_dict=True)
		if x:
			return x.code, x
	raise MapError(_("Akun {0} belum dipetakan ke akun Xero (Xero COA Mapping).").format(erp_account), erp_account)


class MapError(frappe.ValidationError):
	def __init__(self, message, account=None):
		super().__init__(message)
		self.account = account


# ───────────────────────── Kontak ─────────────────────────


def _contact_map(company, party_type, party):
	return frappe.db.get_value("Xero Contact Map", {"company": company, "party_type": party_type, "party": party}, ["name", "xero_contact_id"], as_dict=True)


def _save_contact_map(company, party_type, party, contact_id, xero_name):
	frappe.get_doc(
		{
			"doctype": "Xero Contact Map",
			"company": company,
			"party_type": party_type,
			"party": party,
			"xero_contact_id": contact_id,
			"xero_name": xero_name,
		}
	).insert(ignore_permissions=True)


def contact_id(company, party_type, party):
	"""ContactID Xero untuk Customer/Supplier: dari map → cari nama di Xero → buat kontak baru."""
	m = _contact_map(company, party_type, party)
	if m:
		return m.xero_contact_id
	t = client.tenant_for(company)
	name_field = "customer_name" if party_type == "Customer" else "supplier_name"
	name = (frappe.db.get_value(party_type, party, name_field) or party).strip()
	safe = name.replace('"', '\\"')
	found = client.request("GET", "/Contacts", t.tenant_id, params={"where": f'Name=="{safe}"'}).get("Contacts") or []
	if found:
		cid = found[0]["ContactID"]
	else:
		body = {"Contacts": [{"Name": name, "AccountNumber": party if party != name else None}]}
		email = frappe.db.get_value(party_type, party, "email_id") if frappe.get_meta(party_type).has_field("email_id") else None
		if email:
			body["Contacts"][0]["EmailAddress"] = email
		cid = client.request("POST", "/Contacts", t.tenant_id, body=body)["Contacts"][0]["ContactID"]
	_save_contact_map(company, party_type, party, cid, name)
	return cid


# ───────────────────────── Cost Center ↔ Tracking Category ─────────────────────────


def pull_tracking(company):
	"""Tarik Tracking Category & opsinya dari Xero → Xero Tracking Option."""
	t = client.tenant_for(company)
	cats = client.request("GET", "/TrackingCategories", t.tenant_id).get("TrackingCategories") or []
	n = 0
	for c in cats:
		for o in c.get("Options") or []:
			_upsert_option(company, c, o)
			n += 1
	return n


def _upsert_option(company, cat, opt):
	name = frappe.db.get_value("Xero Tracking Option", {"company": company, "option_id": opt["TrackingOptionID"]}, "name")
	doc = frappe.get_doc("Xero Tracking Option", name) if name else frappe.new_doc("Xero Tracking Option")
	doc.update(
		{
			"company": company,
			"category_id": cat["TrackingCategoryID"],
			"category_name": cat["Name"],
			"option_id": opt["TrackingOptionID"],
			"option_name": opt["Name"],
			"status": opt.get("Status") or "ACTIVE",
		}
	)
	doc.flags.ignore_permissions = True
	doc.save() if name else doc.insert()
	return doc.name


def _cc_label(cost_center, company):
	abbr = frappe.get_cached_value("Company", company, "abbr")
	name = frappe.get_cached_value("Cost Center", cost_center, "cost_center_name") or cost_center
	return re.sub(rf"\s*-\s*{re.escape(abbr)}\s*$", "", name).strip()[:100] if abbr else name[:100]


def _category(company, create=False):
	"""(category_id, name) Tracking Category untuk cost center di tenant ini; dibuat bila belum ada & diizinkan."""
	t = client.tenant_for(company)
	want = (t.tracking_category or "Cost Center").strip()
	row = frappe.db.get_value("Xero Tracking Option", {"company": company, "category_name": want}, "category_id")
	if row:
		return row, want
	cats = client.request("GET", "/TrackingCategories", t.tenant_id).get("TrackingCategories") or []
	cat = next((c for c in cats if c["Name"].lower() == want.lower()), None)
	if not cat and create:
		cat = client.request("PUT", "/TrackingCategories", t.tenant_id, body={"Name": want})["TrackingCategories"][0]
	return (cat["TrackingCategoryID"], cat["Name"]) if cat else (None, want)


def _create_option(company, cost_center):
	t = client.tenant_for(company)
	cat_id, cat_name = _category(company, create=True)
	label = _cc_label(cost_center, company)
	try:
		opt = client.request("PUT", f"/TrackingCategories/{cat_id}/Options", t.tenant_id, body={"Name": label})["Options"][0]
	except client.XeroError:
		# sudah ada di Xero tapi belum di cache → tarik ulang lalu cari
		pull_tracking(company)
		name = frappe.db.get_value("Xero Tracking Option", {"company": company, "category_id": cat_id, "option_name": label}, "name")
		if not name:
			raise
		return name
	return _upsert_option(company, {"TrackingCategoryID": cat_id, "Name": cat_name}, opt)


def set_cc_map(company, cost_center, tracking_option, source="Manual", score=None):
	if frappe.db.exists("Xero Cost Center Map", cost_center):
		doc = frappe.get_doc("Xero Cost Center Map", cost_center)
	else:
		doc = frappe.new_doc("Xero Cost Center Map")
		doc.cost_center = cost_center
	doc.company = company
	doc.tracking_option = tracking_option or None
	doc.source = source
	if score is not None:
		doc.score = score
	doc.flags.ignore_permissions = True
	doc.save()
	return doc


def suggest_cc(company):
	t = client.tenant_for(company)
	want = (t.tracking_category or "Cost Center").strip().lower()
	opts = [o for o in frappe.get_all("Xero Tracking Option", {"company": company, "status": "ACTIVE"}, ["name", "category_name", "option_name"]) if o.category_name.lower() == want]
	out = []
	for cc in frappe.get_all("Cost Center", {"company": company, "is_group": 0, "disabled": 0}, pluck="name"):
		label = _norm(_cc_label(cc, company))
		best, score = None, 0.0
		for o in opts:
			r = SequenceMatcher(None, label, _norm(o.option_name)).ratio()
			if r > score:
				best, score = o.name, r
		out.append({"cost_center": cc, "tracking_option": best, "score": round(score, 2)})
	return out


def automap_cc(company, min_score=0.8, create_missing=None):
	"""Petakan cost center ke opsi tracking yang namanya mirip; yang tidak ada → buat opsi baru di Xero."""
	t = client.tenant_for(company)
	if create_missing is None:
		create_missing = cint(t.create_tracking_options)
	made = created = 0
	for s in suggest_cc(company):
		if frappe.db.get_value("Xero Cost Center Map", s["cost_center"], "tracking_option"):
			continue
		if s["tracking_option"] and s["score"] >= min_score:
			set_cc_map(company, s["cost_center"], s["tracking_option"], source="Auto", score=s["score"])
			made += 1
		elif create_missing:
			opt = _create_option(company, s["cost_center"])
			set_cc_map(company, s["cost_center"], opt, source="Dibuat di Xero", score=1)
			created += 1
	return {"mapped": made, "created": created}


def tracking_for(company, cost_center):
	"""[{"Name": kategori, "Option": opsi}] untuk baris Xero, [] bila tidak dikirim. MapError bila wajib & belum dipetakan."""
	s = frappe.get_cached_doc("Xero Settings")
	if not cint(s.send_cost_center) or not cost_center:
		return []
	opt = frappe.db.get_value("Xero Cost Center Map", cost_center, "tracking_option")
	if not opt:
		t = client.tenant_for(company)
		if cint(t.create_tracking_options):
			opt = _create_option(company, cost_center)
			set_cc_map(company, cost_center, opt, source="Dibuat di Xero", score=1)
		elif cint(s.strict_cost_center):
			raise MapError(_("Cost Center {0} belum dipetakan ke opsi Tracking Xero (Xero COA Mapping → Cost Center).").format(cost_center))
		else:
			return []
	o = frappe.db.get_value("Xero Tracking Option", opt, ["category_name", "option_name", "status"], as_dict=True)
	if not o or o.status != "ACTIVE":
		if cint(s.strict_cost_center):
			raise MapError(_("Opsi Tracking Xero untuk {0} sudah diarsipkan di Xero.").format(cost_center))
		return []
	return [{"Name": o.category_name, "Option": o.option_name}]
