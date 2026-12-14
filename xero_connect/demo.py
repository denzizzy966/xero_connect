"""Demo satu perintah (Mode Sandbox): bench --site <site> execute xero_connect.sandbox.setup_demo

1. Xero Settings → sandbox aktif, modul aktif, terhubung ke org palsu.
2. Company dipasangkan ke org sandbox; COA & kontak ditarik; COA dipetakan otomatis.
3. Akun ERPNext yang dipakai transaksi tapi belum cocok → dipetakan ke akun Xero yang paling masuk akal
   menurut tipenya (Sumber Auto, skor rendah → mudah ditinjau di Xero COA Mapping).
4. Dokumen demo ERPNext (judul/keterangan "Xero Demo"): 3 SI (1 dengan PPN), 1 retur, 2 PI (1 dengan PPh 23
   dipotong), 2 Payment Entry, 1 transfer kas→bank, 1 jurnal akrual, dan 1 jurnal ke akun piutang (contoh error
   yang memang ditolak Xero).
5. Sinkron pertama + tarik status AR/AP.
"""

import frappe
from frappe import _
from frappe.utils import add_days, flt, nowdate

from xero_connect import client, mapping, sandbox, sync

MARK = "Xero Demo"


def setup(company=None, make_docs=1):
	frappe.set_user("Administrator")
	company = company or _pick_company()
	log = []
	s = frappe.get_single("Xero Settings")
	s.update(
		{
			"enabled": 1,
			"sync_sales_invoice": 1,
			"sync_purchase_invoice": 1,
			"sync_payment_entry": 1,
			"sync_journal_entry": 1,
			"send_cost_center": 1,
			"invoice_status": "AUTHORISED",
			"journal_status": "POSTED",
			"sync_cron": s.sync_cron or "*/30 * * * *",
			"sync_from_date": s.sync_from_date or add_days(nowdate(), -30),
		}
	)
	s.save(ignore_permissions=True)
	if frappe.db.exists("Xero Connection", company):
		conn = frappe.get_doc("Xero Connection", company)
	else:
		conn = frappe.get_doc({"doctype": "Xero Connection", "company": company}).insert(ignore_permissions=True)
	if not conn.sandbox_mode:
		frappe.throw(_("Xero Connection {0} memakai Xero asli — demo sandbox dibatalkan.").format(company))
	conn.enabled = 1
	conn.save(ignore_permissions=True)
	client.connect_sandbox(conn)
	frappe.db.commit()
	conn.reload()
	log.append(f"Xero Connection {company} terhubung ke org sandbox '{conn.tenant_name}'")

	if int(make_docs):
		log += make_demo_docs(company)
		frappe.db.commit()

	n_acc = mapping.pull_accounts(company)
	n_con = mapping.pull_contacts(company)
	n_auto = mapping.automap(company)
	n_fill = fill_by_type(company)
	mapping.pull_tracking(company)
	cc = mapping.automap_cc(company)
	frappe.db.commit()
	log.append(f"COA Xero: {n_acc} akun, kontak cocok: {n_con}, mapping otomatis: {n_auto}, mapping menurut tipe: {n_fill}")
	log.append(f"Cost Center → Tracking 'Cost Center': {cc['mapped']} dipetakan, {cc['created']} opsi baru dibuat di Xero")

	log_name = sync.run(trigger="Demo", company=company, user="Administrator")
	sync.refresh_records(company=company)
	frappe.db.commit()
	res = frappe.get_doc("Xero Sync Log", log_name)
	log.append(f"Sinkron pertama ({log_name}): {res.message}")
	for line in log:
		print(line)
	return {"company": company, "log": log, "sync_log": log_name}


def reset(company=None, keep_mapping=1):
	"""Kosongkan hasil sinkron demo: record, log, peta kontak, org sandbox (COA mapping disimpan).
	bench --site <site> execute xero_connect.demo.reset"""
	frappe.set_user("Administrator")
	company = company or _pick_company()
	for dt in ("Sales Invoice", "Purchase Invoice", "Payment Entry", "Journal Entry"):
		frappe.db.sql(
			f"""update `tab{dt}` set xero_sync_status=null, xero_id=null, xero_number=null, xero_status=null, xero_synced_at=null
			where company=%s""",
			company,
		)
	frappe.db.delete("Xero Sync Record", {"company": company})
	frappe.db.delete("Xero Sync Log")
	frappe.db.delete("Xero Contact Map", {"company": company})
	frappe.db.delete("Xero Cost Center Map", {"company": company})
	frappe.db.delete("Xero Tracking Option", {"company": company})
	if not int(keep_mapping):
		frappe.db.delete("Xero Account Map", {"company": company})
		frappe.db.delete("Xero Account", {"company": company})
	sandbox.reset(company)
	frappe.cache.delete_value(f"xero_arap:{company}")
	frappe.db.commit()
	return "ok"


def _pick_company():
	default = frappe.defaults.get_global_default("company")
	rows = frappe.db.sql(
		"select company, count(*) n from `tabSales Invoice` where docstatus=1 group by company order by n desc"
	)
	if default and any(r[0] == default for r in rows):
		return default
	if rows:
		return rows[0][0]
	if default:
		return default
	return frappe.get_all("Company", pluck="name", limit=1)[0]


# ───────────────────────── Mapping menurut tipe ─────────────────────────


def _guess_code(a):
	name = (a.account_name or "").lower()
	at, root = a.account_type or "", a.root_type or ""
	if at in ("Bank", "Cash"):
		return "092" if at == "Cash" or "cash" in name or "kas" in name else "090"
	if at == "Receivable":
		return "610"
	if at == "Payable":
		return "800"
	if at == "Tax":
		if "pph 21" in name or "pph21" in name or "personal income" in name:
			return "821"
		if "pph" in name or "withholding" in name or "23" in name:
			return "822"
		return "626" if root == "Asset" else "825"
	if at in ("Stock", "Stock Adjustment") and root == "Asset":
		return "630"
	if at == "Fixed Asset":
		return "710"
	if at == "Accumulated Depreciation":
		return "711"
	if at == "Depreciation":
		return "500"
	if at == "Round Off":
		return "860"
	if at == "Cost of Goods Sold":
		return "310"
	if root == "Income":
		return "270" if "interest" in name or "bunga" in name else "200"
	if root == "Expense":
		for key, code in (("listrik", "445"), ("electric", "445"), ("internet", "446"), ("telep", "447"), ("laundry", "420"), ("bank", "404"), ("salar", "477"), ("gaji", "477"), ("rent", "469"), ("sewa", "469"), ("repair", "473"), ("office", "453")):
			if key in name:
				return code
		return "429"
	if root == "Equity":
		return "970"
	if root == "Liability":
		return "835"
	if root == "Asset":
		return "620"
	return None


def fill_by_type(company):
	"""Akun yang dipakai di GL (sejak tanggal mulai sinkron) tapi belum dipetakan → tebak menurut tipe."""
	s = frappe.get_cached_doc("Xero Settings")
	used = frappe.db.sql_list(
		"select distinct account from `tabGL Entry` where company=%s and is_cancelled=0 and posting_date >= %s",
		(company, s.sync_from_date or "1900-01-01"),
	)
	# akun item/pajak di dokumen yang belum ter-post GL juga ikut (mis. income_account item)
	accounts = frappe.get_all(
		"Account",
		{"company": company, "is_group": 0, "name": ("in", used or [""])},
		["name", "account_name", "account_type", "root_type"],
	)
	n = 0
	banks_seen = {}
	for a in accounts:
		cur = frappe.db.get_value("Xero Account Map", a.name, "xero_account")
		if cur:
			continue
		code = _guess_code(a)
		if code == "090":
			# rekening bank kedua dst. → akun bank Xero berbeda agar transfer antar bank valid
			code = ["090", "091", "092"][min(banks_seen.setdefault("bank", 0), 2)]
			banks_seen["bank"] += 1
		x = code and frappe.db.get_value("Xero Account", {"company": company, "code": code}, "name")
		if x:
			mapping.set_map(company, a.name, x, source="Auto", score=0.3)
			n += 1
	return n


# ───────────────────────── Dokumen demo ERPNext ─────────────────────────


def make_demo_docs(company):
	if frappe.db.exists("Sales Invoice", {"company": company, "remarks": ("like", f"{MARK}%"), "docstatus": 1}):
		return ["Dokumen demo sudah ada — tidak dibuat ulang."]
	out = []
	cur = frappe.get_cached_value("Company", company, "default_currency")
	cc = frappe.get_cached_value("Company", company, "cost_center")

	def step(label, fn):
		try:
			name = fn()
			out.append(f"✓ {label}: {name}")
			frappe.db.commit()
			return name
		except Exception as e:
			frappe.db.rollback()
			out.append(f"✗ {label}: {e}")
			return None

	cust_ota = _party("Customer", "PT Wisata Nusantara Travel")
	cust_new = _party("Customer", "Tamu Korporat Demo")
	sup_old = _party("Supplier", "CV Laundry Bersih Bali")
	sup_new = _party("Supplier", "Toko Perlengkapan Demo")
	room = _item("XERO-DEMO-ROOM", "Room Charge (demo)", sales=True)
	svc = _item("XERO-DEMO-SVC", "Laundry Service (demo)", sales=False)
	vat = _account(company, "Tax", "Liability", prefer=("ppn", "vat", "output", "keluaran"))
	pph = _account(company, "Tax", "Liability", prefer=("pph 23", "pph23", "withholding", "pph"))

	def si(customer, days, nights, rate, with_vat=False, remark=""):
		doc = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": company,
				"customer": customer,
				"currency": cur,
				"set_posting_time": 1,
				"posting_date": add_days(nowdate(), -days),
				"due_date": add_days(nowdate(), -days + 14),
				"cost_center": cc,
				"remarks": f"{MARK}: {remark}",
				"items": [{"item_code": room, "qty": nights, "rate": rate, "cost_center": cc}],
			}
		)
		if with_vat and vat:
			doc.append("taxes", {"charge_type": "On Net Total", "account_head": vat, "description": "PPN 11%", "rate": 11, "cost_center": cc})
		doc.insert(ignore_permissions=True)
		doc.submit()
		return doc.name

	si1 = step("Sales Invoice (OTA)", lambda: si(cust_ota, 20, 3, 1250000, remark="reservasi grup 3 malam"))
	si2 = step("Sales Invoice (PPN 11%)", lambda: si(cust_new, 10, 2, 1500000, with_vat=True, remark="meeting package"))
	step("Sales Invoice", lambda: si(cust_new, 3, 1, 1750000, remark="extra night"))
	if si1:
		def ret():
			from erpnext.controllers.sales_and_purchase_return import make_return_doc

			r = make_return_doc("Sales Invoice", si1)
			r.posting_date = add_days(nowdate(), -18)
			r.set_posting_time = 1
			for it in r.items:
				it.qty = -1
			r.remarks = f"{MARK}: retur 1 malam"
			r.insert(ignore_permissions=True)
			r.submit()
			return r.name

		step("Retur Sales Invoice → Credit Note", ret)

	def pi(supplier, days, qty, rate, bill_no, with_pph=False):
		doc = frappe.get_doc(
			{
				"doctype": "Purchase Invoice",
				"company": company,
				"supplier": supplier,
				"currency": cur,
				"set_posting_time": 1,
				"posting_date": add_days(nowdate(), -days),
				"bill_no": bill_no,
				"bill_date": add_days(nowdate(), -days),
				"due_date": add_days(nowdate(), -days + 30),
				"cost_center": cc,
				"remarks": f"{MARK}: tagihan pemasok",
				"items": [{"item_code": svc, "qty": qty, "rate": rate, "cost_center": cc}],
			}
		)
		if with_pph and pph:
			doc.append(
				"taxes",
				{"category": "Total", "add_deduct_tax": "Deduct", "charge_type": "On Net Total", "account_head": pph, "description": "PPh 23 2% dipotong", "rate": 2, "cost_center": cc},
			)
		doc.insert(ignore_permissions=True)
		doc.submit()
		return doc.name

	pi1 = step("Purchase Invoice (PPh 23 dipotong)", lambda: pi(sup_old, 15, 40, 35000, "LB-DEMO-001", with_pph=True))
	step("Purchase Invoice", lambda: pi(sup_new, 6, 10, 125000, "TPD-DEMO-77"))

	def pay(dt, name, days, partial=None):
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

		pe = get_payment_entry(dt, name)
		pe.posting_date = add_days(nowdate(), -days)
		pe.reference_no = f"DEMO-{name[-5:]}"
		pe.reference_date = pe.posting_date
		pe.remarks = f"{MARK}: pembayaran {name}"
		if partial:
			pe.paid_amount = pe.received_amount = partial
			pe.references[0].allocated_amount = partial
		pe.insert(ignore_permissions=True)
		pe.submit()
		return pe.name

	if si2:
		step("Payment Entry (terima, lunas)", lambda: pay("Sales Invoice", si2, 8))
	if pi1:
		step("Payment Entry (bayar sebagian)", lambda: pay("Purchase Invoice", pi1, 5, partial=500000))

	cash = _account(company, "Cash", "Asset")
	bank = _account(company, "Bank", "Asset")
	if cash and bank:

		def transfer():
			pe = frappe.get_doc(
				{
					"doctype": "Payment Entry",
					"payment_type": "Internal Transfer",
					"company": company,
					"posting_date": add_days(nowdate(), -4),
					"paid_from": cash,
					"paid_to": bank,
					"paid_amount": 2000000,
					"received_amount": 2000000,
					"source_exchange_rate": 1,
					"target_exchange_rate": 1,
					"reference_no": "SETOR-DEMO",
					"reference_date": add_days(nowdate(), -4),
					"remarks": f"{MARK}: setor kas ke bank",
				}
			)
			pe.insert(ignore_permissions=True)
			pe.submit()
			return pe.name

		step("Transfer kas → bank", transfer)

	expense = _account(company, "", "Expense", prefer=("utilit", "electric", "listrik", "office", "miscellaneous"))
	accrued = _account(company, "", "Liability", prefer=("accrued", "akrual", "provision"), exclude_types=("Payable", "Tax", "Receivable"))
	if expense and accrued:
		step("Journal Entry (akrual)", lambda: _je(company, add_days(nowdate(), -2), "Akrual biaya listrik", [(expense, 3200000, 0, None, None), (accrued, 0, 3200000, None, None)], cc))
	recv = _account(company, "Receivable", "Asset")
	if expense and recv:
		step(
			"Journal Entry ke akun piutang (contoh error)",
			lambda: _je(company, add_days(nowdate(), -1), "Hapus piutang kecil — contoh: Xero menolak jurnal ke akun AR", [(expense, 150000, 0, None, None), (recv, 0, 150000, "Customer", cust_new)], cc),
		)
	return out


def _je(company, date, remark, lines, cc):
	je = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": company,
			"posting_date": date,
			"user_remark": f"{MARK}: {remark}",
			"accounts": [
				{"account": acc, "debit_in_account_currency": dr, "credit_in_account_currency": cr, "party_type": pt, "party": p, "cost_center": cc}
				for acc, dr, cr, pt, p in lines
			],
		}
	)
	je.insert(ignore_permissions=True)
	je.submit()
	return je.name


def _party(doctype, name):
	if frappe.db.exists(doctype, name):
		return name
	field = "customer_name" if doctype == "Customer" else "supplier_name"
	existing = frappe.db.get_value(doctype, {field: name}, "name")
	if existing:
		return existing
	d = {"doctype": doctype, field: name}
	if doctype == "Customer":
		d["customer_group"] = frappe.db.get_value("Customer Group", {"is_group": 0}, "name") or "All Customer Groups"
		d["territory"] = frappe.db.get_value("Territory", {"is_group": 0}, "name") or "All Territories"
		d["customer_type"] = "Company"
	else:
		d["supplier_group"] = frappe.db.get_value("Supplier Group", {"is_group": 0}, "name") or "All Supplier Groups"
	return frappe.get_doc(d).insert(ignore_permissions=True).name


def _item(code, name, sales=True):
	if frappe.db.exists("Item", code):
		return code
	grp = frappe.db.get_value("Item Group", {"name": "Services"}, "name") or frappe.db.get_value("Item Group", {"is_group": 0}, "name")
	uom = frappe.db.get_value("UOM", {"name": ("in", ("Nos", "Unit"))}, "name") or frappe.db.get_value("UOM", {}, "name")
	return frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": code,
			"item_name": name,
			"item_group": grp,
			"stock_uom": uom,
			"is_stock_item": 0,
			"is_sales_item": 1 if sales else 0,
			"is_purchase_item": 0 if sales else 1,
			"include_item_in_manufacturing": 0,
		}
	).insert(ignore_permissions=True).name


def _account(company, account_type, root_type, prefer=(), exclude_types=()):
	f = {"company": company, "is_group": 0, "disabled": 0, "root_type": root_type}
	if account_type:
		f["account_type"] = account_type
	rows = frappe.get_all("Account", f, ["name", "account_name", "account_type"], order_by="lft asc")
	rows = [r for r in rows if r.account_type not in exclude_types]
	for p in prefer:
		for r in rows:
			if p in (r.account_name or "").lower():
				return r.name
	return rows[0].name if rows else None
