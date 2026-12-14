"""Xero tiruan (Mode Sandbox) — meniru Xero Accounting API di dalam proses, tanpa akun Xero.

State disimpan di sites/<site>/private/xero_sandbox.json. Satu organisasi palsu per Company ERPNext.
Validasi meniru Xero agar error yang muncul di uji = error yang akan muncul di Xero asli:
- kode akun harus ada & ACTIVE; akun sistem (AR/AP/…) tidak boleh dipakai di baris invoice / jurnal manual;
- jurnal manual harus seimbang (jumlah LineAmount = 0);
- pembayaran hanya untuk invoice AUTHORISED, tidak melebihi AmountDue, ke akun BANK / EnablePaymentsToAccount;
- nomor invoice penjualan unik; invoice yang sudah ada pembayaran tidak bisa diubah/di-void.

Data awal: COA hotel (pola COA RMI di Xero), kontak OTA & pemasok, serta invoice/bill/jurnal yang "dibuat
langsung di Xero" (bukan dari ERPNext) supaya dashboard AR/AP & jurnal langsung berisi.
"""

import json
import os
import uuid
from datetime import date, timedelta

import frappe
from frappe import _
from frappe.utils import flt, getdate, now_datetime, nowdate

NS = uuid.UUID("6f1d3c1e-7d0a-4c64-9a52-1f2f9a0b7c11")

# (kode, nama, tipe Xero, akun sistem)
COA = [
	("090", "BCA Operasional", "BANK", None),
	("091", "Mandiri Bank IDR", "BANK", None),
	("092", "Petty Cash", "BANK", None),
	("610", "Accounts Receivable", "CURRENT", "DEBTORS"),
	("611", "Staff Receivable", "CURRENT", None),
	("620", "Prepaid Expenses", "PREPAYMENT", None),
	("621", "Prepaid Insurance", "PREPAYMENT", None),
	("630", "Inventory", "INVENTORY", None),
	("626", "PPN Masukan (Input VAT)", "CURRENT", None),
	("640", "Rent Deposit", "CURRENT", None),
	("710", "Office and Computer Equipment", "FIXED", None),
	("711", "Accumulated Depreciation of Office and Computer Equipment", "FIXED", None),
	("720", "Furniture and Fixtures", "FIXED", None),
	("721", "Accumulated Depreciation of Furniture", "FIXED", None),
	("730", "Kitchen Equipment", "FIXED", None),
	("731", "Accumulated Depreciation of Kitchen Equipment", "FIXED", None),
	("740", "Building", "FIXED", None),
	("741", "Accumulated Depreciation of Building", "FIXED", None),
	("800", "Accounts Payable", "CURRLIAB", "CREDITORS"),
	("810", "Salary Payable", "CURRLIAB", None),
	("811", "BPJS Payable", "CURRLIAB", None),
	("820", "VAT Payable (PPN)", "CURRLIAB", "GST"),
	("821", "PPh 21 Payable", "CURRLIAB", None),
	("822", "PPh 23 Payable", "CURRLIAB", None),
	("823", "Local Tax (PHR) Payable", "CURRLIAB", None),
	("824", "Service Charge Payable", "CURRLIAB", None),
	("825", "PPN Keluaran (Output VAT)", "CURRLIAB", None),
	("830", "Utilities Payable", "CURRLIAB", None),
	("835", "Accrued Expenses", "CURRLIAB", None),
	("840", "Historical Adjustment", "CURRLIAB", "HISTORICAL"),
	("850", "Suspense", "CURRLIAB", None),
	("860", "Rounding", "CURRLIAB", "ROUNDING"),
	("877", "Tracking Transfers", "CURRLIAB", "TRACKINGTRANSFERS"),
	("900", "Loan from Shareholder", "TERMLIAB", None),
	("960", "Retained Earnings", "EQUITY", "RETAINEDEARNINGS"),
	("970", "Owner Funds Introduced", "EQUITY", None),
	("200", "Room Income", "REVENUE", None),
	("210", "Food and Beverage Income", "REVENUE", None),
	("220", "Other Services Income", "REVENUE", None),
	("260", "Other Revenue", "REVENUE", None),
	("270", "Interest Income", "OTHERINCOME", None),
	("310", "Cost of Goods Sold", "DIRECTCOSTS", None),
	("320", "Commission Fee", "DIRECTCOSTS", None),
	("400", "Advertising and Marketing", "EXPENSE", None),
	("404", "Bank Charge", "EXPENSE", None),
	("408", "Cleaning Expense", "EXPENSE", None),
	("410", "Cleaning Supplies Expenses", "EXPENSE", None),
	("412", "Professional Fee", "EXPENSE", None),
	("416", "Guest Supplies Expenses", "EXPENSE", None),
	("418", "Linen Supplies Expenses", "EXPENSE", None),
	("420", "Laundry", "EXPENSE", None),
	("425", "Courier and Shipping Expense", "EXPENSE", None),
	("429", "General Expenses", "EXPENSE", None),
	("433", "Insurance of Property", "EXPENSE", None),
	("437", "Interest Expense", "EXPENSE", None),
	("441", "Notary Expense", "EXPENSE", None),
	("445", "Electricity Expense", "EXPENSE", None),
	("446", "Internet Expense", "EXPENSE", None),
	("447", "Telephone Expense", "EXPENSE", None),
	("449", "Petrol Expense", "EXPENSE", None),
	("453", "Office Expense", "EXPENSE", None),
	("461", "Office Supplies Expenses", "EXPENSE", None),
	("465", "Pool Supplies Expenses", "EXPENSE", None),
	("469", "Rent Expense", "EXPENSE", None),
	("473", "Repairs and Maintenance", "EXPENSE", None),
	("477", "Salary and Allowances", "EXPENSE", None),
	("478", "THR and Bonus", "EXPENSE", None),
	("479", "BPJS Employment", "EXPENSE", None),
	("480", "BPJS Health", "EXPENSE", None),
	("485", "Software and Subscription Expense", "EXPENSE", None),
	("489", "Management Fee", "EXPENSE", None),
	("493", "Official Travel Expense", "EXPENSE", None),
	("497", "Local Tax Expense", "EXPENSE", None),
	("498", "PPh 23 Expense", "EXPENSE", None),
	("499", "PPh 21 Expense", "EXPENSE", None),
	("500", "Depreciation Expense", "DEPRECIATN", None),
	("505", "Amortization Expense", "DEPRECIATN", None),
	("510", "Other Operational Expenses", "OVERHEADS", None),
]
CLASS = {
	"BANK": "ASSET", "CURRENT": "ASSET", "FIXED": "ASSET", "INVENTORY": "ASSET", "PREPAYMENT": "ASSET", "NONCURRENT": "ASSET",
	"CURRLIAB": "LIABILITY", "TERMLIAB": "LIABILITY", "LIABILITY": "LIABILITY", "EQUITY": "EQUITY",
	"REVENUE": "REVENUE", "SALES": "REVENUE", "OTHERINCOME": "REVENUE",
	"DIRECTCOSTS": "EXPENSE", "EXPENSE": "EXPENSE", "OVERHEADS": "EXPENSE", "DEPRECIATN": "EXPENSE",
}
TRACKING = ("Cost Center", ["Main", "Rooms Division", "Food & Beverage", "Housekeeping", "Spa & Wellness"])
CONTACTS = [
	("Booking.com B.V.", True, False),
	("Agoda Company Pte Ltd", True, False),
	("Expedia Travel", True, False),
	("PT Wisata Nusantara Travel", True, False),
	("PLN (Persero)", False, True),
	("PT Telkom Indonesia", False, True),
	("CV Laundry Bersih Bali", False, True),
	("PT Sumber Air Bersih", False, True),
	("Toko Bahan Kolam Sejahtera", False, True),
]


def active(company):
	return bool(frappe.db.get_value("Xero Connection", company, "sandbox_mode"))


def _path():
	return frappe.get_site_path("private", "xero_sandbox.json")


def _load():
	p = _path()
	if os.path.exists(p):
		with open(p, encoding="utf-8") as f:
			return json.load(f)
	return {"orgs": {}}


def _save(state):
	p = _path()
	os.makedirs(os.path.dirname(p), exist_ok=True)
	tmp = p + ".tmp"
	with open(tmp, "w", encoding="utf-8") as f:
		json.dump(state, f, ensure_ascii=False, default=str)
	os.replace(tmp, p)


def _id(*parts):
	return str(uuid.uuid5(NS, "/".join(str(p) for p in parts)))


def _new_id():
	return str(uuid.uuid4())


def _ts():
	return now_datetime().strftime("%Y-%m-%dT%H:%M:%S")


def tenant_id_for(company):
	return _id("org", company)


# ───────────────────────── Organisasi ─────────────────────────


def _ensure_org(state, company):
	tid = tenant_id_for(company)
	if tid in state["orgs"]:
		return state["orgs"][tid]
	currency = frappe.get_cached_value("Company", company, "default_currency") or "IDR"
	abbr = frappe.get_cached_value("Company", company, "abbr") or "ORG"
	org = {
		"tenant_id": tid,
		"company": company,
		"name": f"{company} (Xero Sandbox)",
		"short_code": f"!SB{abbr[:4].upper()}",
		"base_currency": currency,
		"accounts": [],
		"contacts": {},
		"invoices": {},
		"credit_notes": {},
		"payments": {},
		"manual_journals": {},
		"bank_transfers": {},
		"tracking": [],
		"seq": {},
	}
	cat, options = TRACKING
	org["tracking"].append(
		{
			"TrackingCategoryID": _id(tid, "tc", cat),
			"Name": cat,
			"Status": "ACTIVE",
			"Options": [{"TrackingOptionID": _id(tid, "to", cat, o), "Name": o, "Status": "ACTIVE"} for o in options],
		}
	)
	for code, name, typ, system in COA:
		org["accounts"].append(
			{
				"AccountID": _id(tid, "acc", code),
				"Code": code,
				"Name": name,
				"Type": typ,
				"Class": CLASS[typ],
				"Status": "ACTIVE",
				"SystemAccount": system,
				"EnablePaymentsToAccount": typ == "BANK",
				"TaxType": "NONE",
				"BankAccountType": "BANK" if typ == "BANK" else None,
				"CurrencyCode": currency if typ == "BANK" else None,
			}
		)
	for name, is_c, is_s in CONTACTS:
		cid = _id(tid, "contact", name)
		org["contacts"][cid] = {"ContactID": cid, "Name": name, "IsCustomer": is_c, "IsSupplier": is_s, "ContactStatus": "ACTIVE"}
	state["orgs"][tid] = org
	_seed_xero_native(org)
	return org


def _seed_xero_native(org):
	"""Transaksi yang 'dibuat langsung di Xero' agar AR/AP aging & daftar jurnal tidak kosong."""
	today = getdate(nowdate())
	by_name = {c["Name"]: c["ContactID"] for c in org["contacts"].values()}
	native = [
		("ACCREC", "Booking.com B.V.", 95, 18500000, 0, "200", "Komisi OTA — rekap reservasi"),
		("ACCREC", "Agoda Company Pte Ltd", 62, 12750000, 5000000, "200", "Rekap reservasi Agoda"),
		("ACCREC", "Expedia Travel", 38, 9200000, 0, "200", "Rekap reservasi Expedia"),
		("ACCREC", "PT Wisata Nusantara Travel", 12, 6400000, 0, "220", "Paket tur & transfer bandara"),
		("ACCPAY", "PLN (Persero)", 70, 4350000, 0, "445", "Tagihan listrik"),
		("ACCPAY", "PT Telkom Indonesia", 33, 1250000, 0, "446", "Internet dedicated"),
		("ACCPAY", "CV Laundry Bersih Bali", 20, 3150000, 1000000, "420", "Laundry linen"),
		("ACCPAY", "Toko Bahan Kolam Sejahtera", 5, 875000, 0, "465", "Kaporit & bahan kolam"),
	]
	for i, (typ, contact, days, amount, paid, acc, desc) in enumerate(native, 1):
		d = today - timedelta(days=days)
		inv = _invoice_from(
			org,
			{
				"Type": typ,
				"Contact": {"ContactID": by_name[contact]},
				"Date": str(d),
				"DueDate": str(d + timedelta(days=14)),
				"InvoiceNumber": f"XERO-{'INV' if typ == 'ACCREC' else 'BILL'}-{i:04d}",
				"Reference": "Dibuat langsung di Xero",
				"Status": "AUTHORISED",
				"LineAmountTypes": "NoTax",
				"LineItems": [{"Description": desc, "Quantity": 1, "UnitAmount": amount, "AccountCode": acc}],
			},
		)
		inv["SentToContact"] = typ == "ACCREC"
		org["invoices"][inv["InvoiceID"]] = inv
		if paid:
			p = {"Invoice": {"InvoiceID": inv["InvoiceID"]}, "Account": {"Code": "090"}, "Date": str(d + timedelta(days=7)), "Amount": paid}
			_apply_payment(org, p)
	for i, (days, narration, lines) in enumerate(
		[
			(40, "Penyusutan bulanan aset tetap", [("500", 7250000), ("711", -2100000), ("721", -1650000), ("741", -3500000)]),
			(25, "Akrual biaya listrik bulan berjalan", [("445", 3900000), ("835", -3900000)]),
			(8, "Reklas biaya kantor ke perlengkapan", [("461", 450000), ("453", -450000)]),
		],
		1,
	):
		mj = {
			"ManualJournalID": _new_id(),
			"Narration": narration,
			"Date": str(today - timedelta(days=days)),
			"Status": "POSTED",
			"LineAmountTypes": "NoTax",
			"JournalLines": [{"AccountCode": c, "LineAmount": a, "Description": narration} for c, a in lines],
			"UpdatedDateUTC": _ts(),
			"Source": "Xero",
		}
		org["manual_journals"][mj["ManualJournalID"]] = mj


def connections(company):
	"""Seolah token sandbox koneksi Company ini mengizinkan satu organisasi: org palsu milik Company itu."""
	state = _load()
	if tenant_id_for(company) not in state["orgs"]:
		_ensure_org(state, company)
		_save(state)
	org = state["orgs"][tenant_id_for(company)]
	return [{"id": _id("conn", org["tenant_id"]), "tenantId": org["tenant_id"], "tenantName": org["name"], "tenantType": "ORGANISATION"}]


def reset(company=None):
	"""Hapus state sandbox (semua, atau satu company) — data awal dibuat ulang saat dipanggil berikutnya."""
	state = _load()
	if company:
		state["orgs"].pop(tenant_id_for(company), None)
	else:
		state = {"orgs": {}}
	_save(state)


# ───────────────────────── Router ─────────────────────────


def _err(message, status=400, element=None):
	return {
		"_status": status,
		"ErrorNumber": 10,
		"Type": "ValidationException",
		"Message": "A validation exception occurred",
		"Elements": [dict(element or {}, ValidationErrors=[{"Message": message}])],
	}


def handle(method, path, tenant_id, params, body):
	state = _load()
	org = state["orgs"].get(tenant_id)
	if not org:
		return {"_status": 403, "Title": "Forbidden", "Detail": "AuthenticationUnsuccessful: tenant tidak dikenal", "Message": "Organisasi Xero tidak ditemukan untuk tenant ini."}
	parts = [p for p in path.split("/") if p]
	res = _route(org, method.upper(), parts, params or {}, body or {})
	if method.upper() != "GET" and res.get("_status", 200) < 300:
		_save(state)
	return res


def _route(org, method, parts, params, body):
	head = parts[0] if parts else ""
	rest = parts[1:]
	if head == "Organisation":
		return {"Organisations": [{"OrganisationID": org["tenant_id"], "Name": org["name"], "ShortCode": org["short_code"], "BaseCurrency": org["base_currency"], "CountryCode": "ID"}]}
	if head == "Accounts":
		return {"Accounts": org["accounts"]}
	if head == "TaxRates":
		return {"TaxRates": [{"TaxType": "NONE", "Name": "Tax Exempt", "EffectiveRate": 0, "Status": "ACTIVE"}, {"TaxType": "OUTPUT", "Name": "PPN Keluaran 11%", "EffectiveRate": 11, "Status": "ACTIVE"}, {"TaxType": "INPUT", "Name": "PPN Masukan 11%", "EffectiveRate": 11, "Status": "ACTIVE"}]}
	if head == "TrackingCategories":
		return _tracking(org, method, rest, body)
	if head == "Contacts":
		return _contacts(org, method, rest, params, body)
	if head == "Invoices":
		return _invoices(org, method, rest, params, body)
	if head == "CreditNotes":
		return _credit_notes(org, method, rest, params, body)
	if head == "Payments":
		return _payments(org, method, rest, params, body)
	if head == "BankTransfers":
		return _bank_transfers(org, method, body)
	if head == "ManualJournals":
		return _manual_journals(org, method, rest, params, body)
	return {"_status": 404, "Message": f"Endpoint sandbox tidak dikenal: {'/'.join(parts)}"}


def _page(rows, params, size=100):
	page = int(params.get("page") or 1)
	return rows[(page - 1) * size : page * size]


# ───────────────────────── Akun ─────────────────────────


def _account(org, code):
	return next((a for a in org["accounts"] if a["Code"] == str(code)), None)


def _check_line_account(org, code, ctx):
	if not code:
		return _("{0}: AccountCode wajib diisi.").format(ctx)
	a = _account(org, code)
	if not a:
		return f"Account code '{code}' is not a valid code for this document."
	if a["Status"] != "ACTIVE":
		return f"The account code '{code}' has been archived, or deleted."
	if a["SystemAccount"] in ("DEBTORS", "CREDITORS", "GST", "RETAINEDEARNINGS", "HISTORICAL", "TRACKINGTRANSFERS"):
		return f"Account code '{code}' ({a['Name']}) is a system account and cannot be used on this document."
	return None


# ───────────────────────── Tracking Category (Cost Center) ─────────────────────────


def _check_tracking(org, tracking):
	if not tracking:
		return None
	if len(tracking) > 2:
		return "A maximum of 2 tracking categories can be applied to a line."
	cats = [c for c in org.setdefault("tracking", []) if c["Status"] == "ACTIVE"]
	for t in tracking:
		cat = next((c for c in cats if c["TrackingCategoryID"] == t.get("TrackingCategoryID") or c["Name"] == t.get("Name")), None)
		if not cat:
			return f"Tracking category '{t.get('Name') or t.get('TrackingCategoryID')}' not found or archived."
		opt = next((o for o in cat["Options"] if o["Status"] == "ACTIVE" and (o["TrackingOptionID"] == t.get("TrackingOptionID") or o["Name"] == t.get("Option"))), None)
		if not opt:
			return f"Tracking option '{t.get('Option') or t.get('TrackingOptionID')}' not found in category '{cat['Name']}'."
	return None


def _tracking(org, method, rest, body):
	cats = org.setdefault("tracking", [])
	if method == "GET":
		if rest:
			c = next((c for c in cats if c["TrackingCategoryID"] == rest[0]), None)
			return {"TrackingCategories": [c]} if c else {"_status": 404, "Message": "Tracking category tidak ditemukan"}
		return {"TrackingCategories": [c for c in cats if c["Status"] == "ACTIVE"]}
	if len(rest) == 2 and rest[1] == "Options":
		cat = next((c for c in cats if c["TrackingCategoryID"] == rest[0]), None)
		if not cat:
			return _err("Tracking category tidak ditemukan", 404)
		out = []
		for o in body.get("Options") or [body]:
			name = (o.get("Name") or "").strip()[:100]
			if not name:
				return _err("Nama opsi tracking wajib diisi.")
			if any(x["Name"].lower() == name.lower() for x in cat["Options"]):
				return _err(f"For each specified tracking option the name must be unique ('{name}').")
			opt = {"TrackingOptionID": _new_id(), "Name": name, "Status": "ACTIVE"}
			cat["Options"].append(opt)
			out.append(opt)
		return {"Options": out}
	name = (body.get("Name") or "").strip()
	if not name:
		return _err("Nama tracking category wajib diisi.")
	if sum(1 for c in cats if c["Status"] == "ACTIVE") >= 2:
		return _err("You can only have 2 active tracking categories.")
	if any(c["Name"].lower() == name.lower() for c in cats):
		return _err(f"Tracking category '{name}' sudah ada.")
	c = {"TrackingCategoryID": _new_id(), "Name": name, "Status": "ACTIVE", "Options": []}
	cats.append(c)
	return {"TrackingCategories": [c]}


# ───────────────────────── Kontak ─────────────────────────


def _contacts(org, method, rest, params, body):
	if method == "GET":
		rows = list(org["contacts"].values())
		if rest:
			c = org["contacts"].get(rest[0])
			return {"Contacts": [c]} if c else {"_status": 404, "Message": "Contact tidak ditemukan"}
		where = params.get("where") or ""
		if where.startswith('Name=="') and where.endswith('"'):
			name = where[len('Name=="') : -1].replace('\\"', '"')
			rows = [c for c in rows if c["Name"].lower() == name.lower()]
		term = (params.get("searchTerm") or "").lower()
		if term:
			rows = [c for c in rows if term in c["Name"].lower()]
		return {"Contacts": _page(rows, params)}
	out = []
	for c in body.get("Contacts") or []:
		name = (c.get("Name") or "").strip()
		if c.get("ContactID"):
			cur = org["contacts"].get(c["ContactID"])
			if not cur:
				return _err("Contact tidak ditemukan", 404)
			cur.update({k: v for k, v in c.items() if v is not None})
			out.append(cur)
			continue
		if not name:
			return _err("The contact name must be specified.")
		if any(x["Name"].lower() == name.lower() for x in org["contacts"].values()):
			return _err(f"The contact name {name} is already assigned to another contact. The contact name must be unique across all active contacts.")
		cid = _new_id()
		rec = {"ContactID": cid, "Name": name, "EmailAddress": c.get("EmailAddress"), "IsCustomer": False, "IsSupplier": False, "ContactStatus": "ACTIVE", "AccountNumber": c.get("AccountNumber")}
		org["contacts"][cid] = rec
		out.append(rec)
	return {"Contacts": out}


def _contact_ref(org, ref, as_customer):
	ref = ref or {}
	c = org["contacts"].get(ref.get("ContactID") or "")
	if not c and ref.get("Name"):
		c = next((x for x in org["contacts"].values() if x["Name"].lower() == ref["Name"].lower()), None)
		if not c:
			cid = _new_id()
			c = org["contacts"][cid] = {"ContactID": cid, "Name": ref["Name"], "IsCustomer": False, "IsSupplier": False, "ContactStatus": "ACTIVE"}
	if c:
		c["IsCustomer" if as_customer else "IsSupplier"] = True
	return c


# ───────────────────────── Invoice / Bill ─────────────────────────


def _totals(doc, key="LineItems"):
	sub = 0.0
	for li in doc.get(key) or []:
		qty = flt(li.get("Quantity") if li.get("Quantity") is not None else 1)
		amount = flt(li.get("LineAmount")) if li.get("UnitAmount") is None else flt(qty * flt(li.get("UnitAmount")), 2)
		li["LineAmount"] = amount
		li.setdefault("TaxType", "NONE")
		li["TaxAmount"] = 0
		li.setdefault("LineItemID", _new_id())
		sub += amount
	doc["SubTotal"] = flt(sub, 2)
	doc["TotalTax"] = 0
	doc["Total"] = flt(sub, 2)


def _invoice_from(org, data, existing=None):
	inv = dict(existing or {})
	inv.update({k: v for k, v in data.items() if k not in ("InvoiceID",)})
	inv.setdefault("InvoiceID", _new_id())
	inv.setdefault("Payments", [])
	inv.setdefault("CreditNotes", [])
	inv.setdefault("CurrencyCode", org["base_currency"])
	inv.setdefault("CurrencyRate", 1)
	if not inv.get("InvoiceNumber"):
		key = "INV" if inv["Type"] == "ACCREC" else "BILL"
		org["seq"][key] = org["seq"].get(key, 0) + 1
		inv["InvoiceNumber"] = f"{key}-{org['seq'][key]:04d}" if inv["Type"] == "ACCREC" else ""
	_totals(inv)
	inv["AmountPaid"] = flt(sum(flt(p["Amount"]) for p in inv["Payments"]), 2)
	inv["AmountCredited"] = flt(sum(flt(c["Amount"]) for c in inv["CreditNotes"]), 2)
	inv["AmountDue"] = flt(inv["Total"] - inv["AmountPaid"] - inv["AmountCredited"], 2)
	if inv.get("Status") in ("AUTHORISED", "PAID"):
		inv["Status"] = "PAID" if inv["AmountDue"] <= 0 and inv["Total"] > 0 else "AUTHORISED"
	inv["UpdatedDateUTC"] = _ts()
	c = org["contacts"].get(inv["Contact"]["ContactID"])
	inv["Contact"] = {"ContactID": c["ContactID"], "Name": c["Name"]}
	return inv


def _invoices(org, method, rest, params, body):
	if method == "GET":
		if rest:
			inv = org["invoices"].get(rest[0])
			return {"Invoices": [inv]} if inv else {"_status": 404, "Message": "Invoice tidak ditemukan"}
		rows = sorted(org["invoices"].values(), key=lambda x: (x.get("Date") or "", x["InvoiceID"]))
		if params.get("IDs"):
			ids = set(params["IDs"].split(","))
			rows = [r for r in rows if r["InvoiceID"] in ids]
		if params.get("Statuses"):
			sts = set(params["Statuses"].split(","))
			rows = [r for r in rows if r.get("Status") in sts]
		where = params.get("where") or ""
		if 'Type=="ACCREC"' in where:
			rows = [r for r in rows if r["Type"] == "ACCREC"]
		elif 'Type=="ACCPAY"' in where:
			rows = [r for r in rows if r["Type"] == "ACCPAY"]
		return {"Invoices": _page(rows, params)}
	out = []
	for data in body.get("Invoices") or []:
		res = _write_invoice(org, data, rest[0] if rest else None)
		if "_status" in res:
			return res
		out.append(res)
	return {"Invoices": out}


def _write_invoice(org, data, path_id=None):
	iid = data.get("InvoiceID") or path_id
	cur = org["invoices"].get(iid) if iid else None
	if iid and not cur:
		return _err("Invoice tidak ditemukan", 404)
	status = data.get("Status") or (cur or {}).get("Status") or "DRAFT"
	if cur:
		if cur["Status"] in ("VOIDED", "DELETED"):
			return _err(f"Invoice sudah {cur['Status']} — tidak bisa diubah.")
		if status in ("VOIDED", "DELETED"):
			if cur["Payments"] or cur["CreditNotes"]:
				return _err("Invoice not of valid status for modification. Hapus pembayaran/alokasi kredit di Xero dulu.")
			if status == "DELETED" and cur["Status"] != "DRAFT" and cur["Status"] != "SUBMITTED":
				return _err("Hanya invoice DRAFT yang bisa di-DELETE; invoice AUTHORISED harus di-VOID.")
			if status == "VOIDED" and cur["Status"] == "DRAFT":
				return _err("Invoice DRAFT tidak bisa di-VOID; gunakan DELETED.")
			cur["Status"] = status
			cur["AmountDue"] = 0
			cur["UpdatedDateUTC"] = _ts()
			return cur
		if cur["Payments"] and data.get("LineItems") is not None:
			return _err("Invoice not of valid status for modification — sudah ada pembayaran.")
	typ = data.get("Type") or (cur or {}).get("Type")
	if typ not in ("ACCREC", "ACCPAY"):
		return _err("Invoice Type harus ACCREC atau ACCPAY.")
	contact = _contact_ref(org, data.get("Contact") or (cur or {}).get("Contact"), typ == "ACCREC")
	if not contact:
		return _err("A Contact must be specified for this type of transaction.")
	data = dict(data, Contact={"ContactID": contact["ContactID"]}, Status=status, Type=typ)
	if not (data.get("Date") or (cur or {}).get("Date")):
		return _err("Date wajib diisi.")
	lines = data.get("LineItems") if data.get("LineItems") is not None else (cur or {}).get("LineItems") or []
	if status in ("AUTHORISED", "SUBMITTED") and not lines:
		return _err("Invoice AUTHORISED harus punya minimal satu baris.")
	for n, li in enumerate(lines, 1):
		if status in ("AUTHORISED", "SUBMITTED") or li.get("AccountCode"):
			msg = _check_line_account(org, li.get("AccountCode"), f"Baris {n}")
			if msg:
				return _err(msg, element={"LineItems": [li]})
		msg = _check_tracking(org, li.get("Tracking"))
		if msg:
			return _err(msg, element={"LineItems": [li]})
	num = data.get("InvoiceNumber")
	if typ == "ACCREC" and num:
		dup = next((x for x in org["invoices"].values() if x["Type"] == "ACCREC" and x.get("InvoiceNumber") == num and x["InvoiceID"] != (cur or {}).get("InvoiceID") and x["Status"] not in ("DELETED", "VOIDED")), None)
		if dup:
			return _err("Invoice # must be unique.")
	inv = _invoice_from(org, data, cur)
	if inv["Total"] < 0:
		return _err("The document total must be zero or positive.")
	org["invoices"][inv["InvoiceID"]] = inv
	return inv


# ───────────────────────── Credit Note ─────────────────────────


def _credit_notes(org, method, rest, params, body):
	if method == "GET":
		if rest:
			cn = org["credit_notes"].get(rest[0])
			return {"CreditNotes": [cn]} if cn else {"_status": 404, "Message": "Credit note tidak ditemukan"}
		return {"CreditNotes": _page(list(org["credit_notes"].values()), params)}
	if len(rest) == 2 and rest[1] == "Allocations":
		cn = org["credit_notes"].get(rest[0])
		if not cn:
			return _err("Credit note tidak ditemukan", 404)
		out = []
		for al in body.get("Allocations") or []:
			inv = org["invoices"].get((al.get("Invoice") or {}).get("InvoiceID") or "")
			amt = flt(al.get("Amount"))
			if not inv or inv["Status"] != "AUTHORISED":
				return _err("Invoice untuk alokasi harus AUTHORISED.")
			if amt <= 0 or amt > flt(cn["RemainingCredit"]) + 0.001 or amt > flt(inv["AmountDue"]) + 0.001:
				return _err("Jumlah alokasi melebihi sisa kredit atau sisa tagihan.")
			inv["CreditNotes"].append({"CreditNoteID": cn["CreditNoteID"], "Amount": amt})
			org["invoices"][inv["InvoiceID"]] = _invoice_from(org, {}, inv)
			cn["RemainingCredit"] = flt(cn["RemainingCredit"] - amt, 2)
			cn.setdefault("Allocations", []).append({"Invoice": {"InvoiceID": inv["InvoiceID"]}, "Amount": amt, "Date": al.get("Date")})
			out.append({"Amount": amt, "Invoice": {"InvoiceID": inv["InvoiceID"]}})
		return {"Allocations": out}
	out = []
	for data in body.get("CreditNotes") or []:
		cid = data.get("CreditNoteID") or (rest[0] if rest else None)
		cur = org["credit_notes"].get(cid) if cid else None
		status = data.get("Status") or (cur or {}).get("Status") or "DRAFT"
		if cur and status in ("VOIDED", "DELETED"):
			if cur.get("Allocations"):
				return _err("Credit note sudah dialokasikan — hapus alokasi dulu.")
			cur["Status"] = status
			out.append(cur)
			continue
		typ = data.get("Type") or (cur or {}).get("Type")
		if typ not in ("ACCRECCREDIT", "ACCPAYCREDIT"):
			return _err("Type credit note harus ACCRECCREDIT atau ACCPAYCREDIT.")
		contact = _contact_ref(org, data.get("Contact"), typ == "ACCRECCREDIT")
		if not contact:
			return _err("A Contact must be specified for this type of transaction.")
		for n, li in enumerate(data.get("LineItems") or [], 1):
			msg = _check_line_account(org, li.get("AccountCode"), f"Baris {n}") or _check_tracking(org, li.get("Tracking"))
			if msg:
				return _err(msg)
		cn = dict(cur or {})
		cn.update(data)
		cn.update({"Contact": {"ContactID": contact["ContactID"], "Name": contact["Name"]}, "Status": status, "Type": typ})
		cn.setdefault("CreditNoteID", _new_id())
		cn.setdefault("CurrencyCode", org["base_currency"])
		_totals(cn)
		allocated = sum(flt(a["Amount"]) for a in cn.get("Allocations") or [])
		cn["RemainingCredit"] = flt(cn["Total"] - allocated, 2)
		cn["UpdatedDateUTC"] = _ts()
		org["credit_notes"][cn["CreditNoteID"]] = cn
		out.append(cn)
	return {"CreditNotes": out}


# ───────────────────────── Payment ─────────────────────────


def _apply_payment(org, p):
	inv = org["invoices"].get((p.get("Invoice") or {}).get("InvoiceID") or "")
	if not inv:
		return _err("Invoice untuk pembayaran tidak ditemukan.")
	if inv["Status"] != "AUTHORISED":
		return _err(f"Payment can only be made against Authorised documents (status invoice: {inv['Status']}).")
	acc = _account(org, (p.get("Account") or {}).get("Code") or "")
	if not acc:
		return _err(f"Account code '{(p.get('Account') or {}).get('Code')}' is not a valid code for this document.")
	if not (acc["Type"] == "BANK" or acc["EnablePaymentsToAccount"]):
		return _err(f"Account '{acc['Code']} {acc['Name']}' bukan akun bank dan tidak mengizinkan pembayaran (EnablePaymentsToAccount).")
	amt = flt(p.get("Amount"), 2)
	if amt <= 0:
		return _err("Payment amount must be greater than zero.")
	if amt > flt(inv["AmountDue"]) + 0.001:
		return _err(f"Payment amount exceeds the amount outstanding on this document ({inv['AmountDue']}).")
	pid = _new_id()
	pay = {
		"PaymentID": pid,
		"Date": p.get("Date") or nowdate(),
		"Amount": amt,
		"Reference": p.get("Reference") or "",
		"Status": "AUTHORISED",
		"PaymentType": "ACCRECPAYMENT" if inv["Type"] == "ACCREC" else "ACCPAYPAYMENT",
		"Account": {"AccountID": acc["AccountID"], "Code": acc["Code"]},
		"Invoice": {"InvoiceID": inv["InvoiceID"], "InvoiceNumber": inv.get("InvoiceNumber"), "Type": inv["Type"]},
		"UpdatedDateUTC": _ts(),
	}
	org["payments"][pid] = pay
	inv["Payments"].append({"PaymentID": pid, "Amount": amt, "Date": pay["Date"]})
	org["invoices"][inv["InvoiceID"]] = _invoice_from(org, {}, inv)
	return pay


def _payments(org, method, rest, params, body):
	if method == "GET":
		if rest:
			p = org["payments"].get(rest[0])
			return {"Payments": [p]} if p else {"_status": 404, "Message": "Payment tidak ditemukan"}
		return {"Payments": _page(list(org["payments"].values()), params)}
	if rest:  # POST /Payments/{id} {"Status": "DELETED"}
		p = org["payments"].get(rest[0])
		if not p:
			return _err("Payment tidak ditemukan", 404)
		if (body.get("Status") or (body.get("Payments") or [{}])[0].get("Status")) == "DELETED" and p["Status"] != "DELETED":
			p["Status"] = "DELETED"
			inv = org["invoices"].get(p["Invoice"]["InvoiceID"])
			if inv:
				inv["Payments"] = [x for x in inv["Payments"] if x["PaymentID"] != p["PaymentID"]]
				if inv["Status"] == "PAID":
					inv["Status"] = "AUTHORISED"
				org["invoices"][inv["InvoiceID"]] = _invoice_from(org, {}, inv)
		return {"Payments": [p]}
	out = []
	for p in body.get("Payments") or []:
		res = _apply_payment(org, p)
		if "_status" in res:
			return res
		out.append(res)
	return {"Payments": out}


def _bank_transfers(org, method, body):
	if method == "GET":
		return {"BankTransfers": list(org["bank_transfers"].values())}
	out = []
	for t in body.get("BankTransfers") or []:
		fr = _account(org, (t.get("FromBankAccount") or {}).get("Code") or "")
		to = _account(org, (t.get("ToBankAccount") or {}).get("Code") or "")
		if not fr or not to or fr["Type"] != "BANK" or to["Type"] != "BANK":
			return _err("Bank transfer harus dari dan ke akun bertipe BANK.")
		if fr["Code"] == to["Code"]:
			return _err("Akun asal dan tujuan bank transfer tidak boleh sama.")
		if flt(t.get("Amount")) <= 0:
			return _err("Amount harus lebih dari nol.")
		bid = _new_id()
		rec = {"BankTransferID": bid, "Date": t.get("Date"), "Amount": flt(t.get("Amount"), 2), "Reference": t.get("Reference"),
		       "FromBankAccount": {"Code": fr["Code"], "Name": fr["Name"]}, "ToBankAccount": {"Code": to["Code"], "Name": to["Name"]}}
		org["bank_transfers"][bid] = rec
		out.append(rec)
	return {"BankTransfers": out}


# ───────────────────────── Manual Journal ─────────────────────────


def _manual_journals(org, method, rest, params, body):
	if method == "GET":
		if rest:
			mj = org["manual_journals"].get(rest[0])
			return {"ManualJournals": [mj]} if mj else {"_status": 404, "Message": "Manual journal tidak ditemukan"}
		rows = sorted(org["manual_journals"].values(), key=lambda x: x.get("Date") or "", reverse=True)
		return {"ManualJournals": _page(rows, params)}
	out = []
	for data in body.get("ManualJournals") or []:
		mid = data.get("ManualJournalID") or (rest[0] if rest else None)
		cur = org["manual_journals"].get(mid) if mid else None
		if mid and not cur:
			return _err("Manual journal tidak ditemukan", 404)
		status = data.get("Status") or (cur or {}).get("Status") or "DRAFT"
		if cur and status in ("VOIDED", "DELETED"):
			if status == "DELETED" and cur["Status"] != "DRAFT":
				return _err("Hanya jurnal DRAFT yang bisa di-DELETE; jurnal POSTED harus di-VOID.")
			cur["Status"] = status
			cur["UpdatedDateUTC"] = _ts()
			out.append(cur)
			continue
		lines = data.get("JournalLines") or (cur or {}).get("JournalLines") or []
		if not data.get("Narration") and not (cur or {}).get("Narration"):
			return _err("Narration wajib diisi.")
		if len(lines) < 2:
			return _err("A manual journal must have at least two lines.")
		total = 0.0
		for n, li in enumerate(lines, 1):
			msg = _check_line_account(org, li.get("AccountCode"), f"Baris {n}") or _check_tracking(org, li.get("Tracking"))
			if msg:
				return _err(msg, element={"JournalLines": [li]})
			total += flt(li.get("LineAmount"), 2)
		if abs(total) > 0.005:
			return _err(f"The total debits ({flt(sum(max(flt(x.get('LineAmount')), 0) for x in lines), 2)}) must equal the total credits.")
		mj = dict(cur or {})
		mj.update(data)
		mj.update({"Status": status, "JournalLines": lines, "LineAmountTypes": data.get("LineAmountTypes") or "NoTax", "UpdatedDateUTC": _ts()})
		mj.setdefault("ManualJournalID", _new_id())
		mj.setdefault("Source", "API")
		org["manual_journals"][mj["ManualJournalID"]] = mj
		out.append(mj)
	return {"ManualJournals": out}


# ───────────────────────── Ringkasan untuk halaman Sandbox ─────────────────────────


def summary(company):
	state = _load()
	org = state["orgs"].get(tenant_id_for(company))
	if not org:
		return None
	inv = list(org["invoices"].values())
	return {
		"name": org["name"],
		"accounts": len(org["accounts"]),
		"contacts": len(org["contacts"]),
		"invoices": sum(1 for x in inv if x["Type"] == "ACCREC"),
		"bills": sum(1 for x in inv if x["Type"] == "ACCPAY"),
		"credit_notes": len(org["credit_notes"]),
		"payments": sum(1 for p in org["payments"].values() if p["Status"] != "DELETED"),
		"manual_journals": len(org["manual_journals"]),
		"bank_transfers": len(org["bank_transfers"]),
	}


def get_object(company, xero_type, xero_id):
	org = _load()["orgs"].get(tenant_id_for(company)) or {}
	key = {"Invoice": "invoices", "Bill": "invoices", "Credit Note": "credit_notes", "Payment": "payments", "Manual Journal": "manual_journals", "Bank Transfer": "bank_transfers"}.get(xero_type)
	return (org.get(key) or {}).get(xero_id) if key else None


# ───────────────────────── Demo satu perintah ─────────────────────────


def setup_demo(company=None, docs=1):
	"""Siapkan semuanya untuk uji tanpa akun Xero:
	sandbox aktif → org palsu terhubung → COA & kontak ditarik → COA dipetakan otomatis →
	dokumen demo ERPNext (bila perlu) → sinkron pertama.  Kembalikan ringkasan."""
	from xero_connect import demo

	return demo.setup(company=company, make_docs=int(docs))
