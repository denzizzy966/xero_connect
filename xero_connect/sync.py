"""Mesin sinkron ERPNext → Xero.

Satu dokumen = satu Xero Sync Record (nama: SI-/PI-/PE-/JE-<nama dokumen>):
  Sales Invoice    → Invoice ACCREC   (retur → Credit Note ACCRECCREDIT + alokasi ke invoice asal)
  Purchase Invoice → Bill ACCPAY      (retur → Credit Note ACCPAYCREDIT + alokasi)
  Payment Entry    → Payment per baris referensi invoice; Internal Transfer → Bank Transfer
  Journal Entry    → Manual Journal
Dokumen di-cancel → objek Xero di-VOID / DELETE. Payload disimpan sebagai hash → kirim ulang hanya bila berubah.
"""

import hashlib
import json

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, now_datetime

from xero_connect import client, mapping
from xero_connect.client import XeroError
from xero_connect.mapping import MapError
from xero_connect.xero_connect.doctype.xero_sync_record.xero_sync_record import record_name

MODULES = {
	"Sales Invoice": "sync_sales_invoice",
	"Purchase Invoice": "sync_purchase_invoice",
	"Payment Entry": "sync_payment_entry",
	"Journal Entry": "sync_journal_entry",
}
MODULE_LABEL = {"Sales Invoice": "Penjualan", "Purchase Invoice": "Pembelian", "Payment Entry": "Pembayaran", "Journal Entry": "Jurnal"}


class Skip(Exception):
	"""Dokumen sengaja tidak dikirim (alasan ditampilkan sebagai status Skipped)."""


def _settings():
	return frappe.get_cached_doc("Xero Settings")


def _hash(body):
	return hashlib.md5(client.dumps(body).encode()).hexdigest()


def get_record(doctype, name, create=True):
	rn = record_name(doctype, name)
	if frappe.db.exists("Xero Sync Record", rn):
		return frappe.get_doc("Xero Sync Record", rn)
	if not create:
		return None
	rec = frappe.new_doc("Xero Sync Record")
	rec.reference_doctype = doctype
	rec.reference_name = name
	rec.status = "Pending"
	return rec


def _save_record(rec, doc=None):
	if doc is not None:
		rec.company = doc.company
		rec.posting_date = doc.posting_date
		rec.party = doc.get("customer") or doc.get("supplier") or doc.get("party") or ""
		rec.currency = doc.get("currency") or doc.get("paid_from_account_currency") or frappe.get_cached_value("Company", doc.company, "default_currency")
	rec.flags.ignore_permissions = True
	rec.save() if not rec.is_new() else rec.insert()
	frappe.db.set_value(
		rec.reference_doctype,
		rec.reference_name,
		{
			"xero_sync_status": rec.status,
			"xero_id": rec.xero_id,
			"xero_number": rec.xero_number,
			"xero_status": rec.xero_status,
			"xero_synced_at": rec.last_synced_at,
		},
		update_modified=False,
	)


# ───────────────────────── Payload ─────────────────────────


def _total_target(doc):
	if doc.get("rounded_total") and not cint(doc.get("disable_rounded_total")):
		return flt(doc.rounded_total)
	return flt(doc.grand_total)


def _rounding_code(doc, t, company):
	acc = frappe.get_cached_value("Company", company, "round_off_account")
	if acc:
		try:
			return mapping.xero_code(company, acc)[0]
		except MapError:
			pass
	return t.rounding_account or "860"


def _line(desc, qty, amount, code, tracking=None):
	"""Baris Xero yang LineAmount-nya pasti = amount (Xero membulatkan qty × unit ke 2 desimal)."""
	qty = flt(qty) or 1
	unit = flt(amount / qty, 2)
	if abs(flt(qty * unit, 2) - flt(amount, 2)) > 0.001:
		desc = f"{desc} ({qty:g} × {flt(amount / qty, 4):g})"
		qty, unit = 1, flt(amount, 2)
	line = {"Description": (desc or "-")[:4000], "Quantity": qty, "UnitAmount": unit, "AccountCode": code, "TaxType": "NONE"}
	if tracking:
		line["Tracking"] = tracking
	return line


def build_invoice(doc, t, s):
	is_sales = doc.doctype == "Sales Invoice"
	company = doc.company
	ret = cint(doc.is_return)
	sign = -1 if ret else 1
	party_type, party = ("Customer", doc.customer) if is_sales else ("Supplier", doc.supplier)
	fallback = None
	if cint(s.use_default_accounts):
		fallback = t.default_sales_account if is_sales else t.default_purchase_account
	lines = []
	for it in doc.items:
		acc = it.income_account if is_sales else it.expense_account
		code = mapping.xero_code(company, acc, fallback)[0]
		desc = it.item_name if (not it.description or it.description == it.item_name) else f"{it.item_name} — {frappe.utils.strip_html(it.description)[:300]}"
		cc = it.get("cost_center") or doc.get("cost_center")
		lines.append(_line(desc, abs(flt(it.qty)), flt(it.net_amount) * sign, code, mapping.tracking_for(company, cc)))
	for tx in doc.get("taxes") or []:
		if not is_sales and tx.category == "Valuation":
			continue  # pajak valuasi masuk ke nilai stok, bukan total tagihan
		amt = flt(tx.tax_amount_after_discount_amount)
		if not is_sales and tx.add_deduct_tax == "Deduct":
			amt = -amt
		amt *= sign
		if not amt:
			continue
		code = mapping.xero_code(company, tx.account_head)[0]
		cc = tx.get("cost_center") or doc.get("cost_center")
		lines.append(_line(tx.description or tx.account_head, 1, amt, code, mapping.tracking_for(company, cc)))
	target = flt(_total_target(doc) * sign, 2)
	diff = flt(target - sum(flt(li["Quantity"] * li["UnitAmount"], 2) for li in lines), 2)
	if abs(diff) >= 0.01:
		lines.append(_line(_("Pembulatan"), 1, diff, _rounding_code(doc, t, company)))
	body = {
		"Contact": {"ContactID": mapping.contact_id(company, party_type, party)},
		"Date": str(doc.posting_date),
		"LineAmountTypes": "Exclusive",
		"LineItems": lines,
		"Status": s.invoice_status or "AUTHORISED",
		"CurrencyCode": doc.currency,
	}
	if t.base_currency and doc.currency != t.base_currency:
		body["CurrencyRate"] = flt(doc.conversion_rate, 6)
	if ret:
		xero_type = "Credit Note"
		body["Type"] = "ACCRECCREDIT" if is_sales else "ACCPAYCREDIT"
		body["CreditNoteNumber"] = doc.name if is_sales else (doc.bill_no or doc.name)
		body["Reference"] = doc.return_against or ""
	else:
		xero_type = "Invoice" if is_sales else "Bill"
		body["Type"] = "ACCREC" if is_sales else "ACCPAY"
		body["DueDate"] = str(doc.due_date or doc.posting_date)
		if is_sales:
			body["InvoiceNumber"] = doc.name
			body["Reference"] = doc.get("po_no") or ""
		else:
			body["InvoiceNumber"] = doc.bill_no or doc.name
			body["Reference"] = doc.name
	return xero_type, body


def build_journal(doc, t, s):
	company = doc.company
	lines = []
	for a in doc.accounts:
		amount = flt(flt(a.debit) - flt(a.credit), 2)
		if not amount:
			continue
		code, x = mapping.xero_code(company, a.account)
		if x.system_account in mapping.SYSTEM_BLOCKED:
			raise MapError(
				_("Akun {0} dipetakan ke akun sistem Xero {1} ({2}) — Xero tidak mengizinkan akun ini di jurnal manual. Catat lewat Invoice/Bill/Credit Note, atau petakan ke akun lain.").format(
					a.account, code, x.system_account
				),
				a.account,
			)
		desc = a.get("user_remark") or (f"{a.party_type}: {a.party}" if a.party else "") or doc.get("user_remark") or doc.name
		line = {"AccountCode": code, "LineAmount": amount, "Description": desc[:4000]}
		tracking = mapping.tracking_for(company, a.get("cost_center"))
		if tracking:
			line["Tracking"] = tracking
		lines.append(line)
	if len(lines) < 2:
		raise Skip(_("Jurnal tidak punya minimal dua baris bernilai."))
	narration = f"{doc.name} — {doc.get('user_remark') or doc.get('title') or doc.voucher_type}"
	return "Manual Journal", {
		"Narration": narration[:4000],
		"Date": str(doc.posting_date),
		"Status": s.journal_status or "POSTED",
		"LineAmountTypes": "NoTax",
		"JournalLines": lines,
	}


def _bank_code(company, account, what):
	code, x = mapping.xero_code(company, account)
	if not (x.account_type == "BANK" or cint(x.enable_payments)):
		raise MapError(
			_("{0}: akun {1} dipetakan ke {2} ({3}) yang bukan akun bank Xero dan tidak mengizinkan pembayaran.").format(what, account, code, x.account_name),
			account,
		)
	return code


def build_payment(doc, t, s):
	company = doc.company
	if doc.get("xero_origin"):
		raise Skip(_("Pembayaran ini dibuat dari Xero (Payment ID {0}) — tidak dikirim balik.").format(doc.xero_origin))
	if (t.get("payment_owner") or "ERPNext") == "Xero":
		raise Skip(_("Pembayaran untuk {0} dicatat di Xero (Xero Connection → Pembayaran dicatat di) — Payment Entry ERPNext tidak dikirim.").format(company))
	if doc.payment_type == "Internal Transfer":
		fr = _bank_code(company, doc.paid_from, _("Akun asal"))
		to = _bank_code(company, doc.paid_to, _("Akun tujuan"))
		return "Bank Transfer", {
			"BankTransfers": [
				{
					"FromBankAccount": {"Code": fr},
					"ToBankAccount": {"Code": to},
					"Amount": flt(doc.paid_amount, 2),
					"Date": str(doc.posting_date),
					"Reference": doc.name,
				}
			]
		}
	if doc.get("deductions"):
		raise Skip(_("Payment Entry dengan potongan (deductions) belum didukung — catat manual di Xero (Fase 2)."))
	refs = [r for r in doc.references if r.reference_doctype in ("Sales Invoice", "Purchase Invoice") and flt(r.allocated_amount)]
	if not refs:
		raise Skip(_("Uang muka / pembayaran tanpa invoice belum didukung (Fase 2)."))
	bank = _bank_code(company, doc.paid_to if doc.payment_type == "Receive" else doc.paid_from, _("Akun bank"))
	payments = []
	for r in refs:
		inv_rec = get_record(r.reference_doctype, r.reference_name, create=False)
		if not inv_rec or inv_rec.status != "Synced" or not inv_rec.xero_id:
			res = push(r.reference_doctype, r.reference_name)
			inv_rec = get_record(r.reference_doctype, r.reference_name, create=False)
			if not inv_rec or inv_rec.status != "Synced":
				raise XeroError(_("{0} {1} belum berhasil dikirim ke Xero: {2}").format(r.reference_doctype, r.reference_name, (res or {}).get("message") or ""))
		if inv_rec.xero_type == "Credit Note":
			raise Skip(_("Pembayaran atas retur/credit note belum didukung (Fase 2)."))
		payments.append(
			{
				"Invoice": {"InvoiceID": inv_rec.xero_id},
				"Account": {"Code": bank},
				"Date": str(doc.posting_date),
				"Amount": flt(abs(flt(r.allocated_amount)), 2),
				"Reference": f"{doc.name}{' / ' + doc.reference_no if doc.get('reference_no') else ''}"[:255],
			}
		)
	return "Payment", {"Payments": payments}


def build(doc):
	s = _settings()
	t = client.tenant_for(doc.company)
	if doc.doctype in ("Sales Invoice", "Purchase Invoice"):
		return build_invoice(doc, t, s)
	if doc.doctype == "Journal Entry":
		return build_journal(doc, t, s)
	if doc.doctype == "Payment Entry":
		return build_payment(doc, t, s)
	raise Skip(_("Tipe dokumen {0} tidak disinkron.").format(doc.doctype))


# ───────────────────────── Kirim ─────────────────────────


def push(doctype, name, mode="changed"):
	"""Kirim satu dokumen. mode: "pending" (lewati yang sudah Synced), "changed" (kirim bila payload
	berubah), "force" (kirim ulang walau sama). Kembalikan {"status", "message", "xero_id"}."""
	doc = frappe.get_doc(doctype, name)
	if doc.docstatus == 2:
		return void(doctype, name)
	if doc.docstatus != 1:
		return {"status": "Skipped", "message": _("Dokumen belum di-submit.")}
	rec = get_record(doctype, name)
	if mode == "pending" and rec.status == "Synced":
		return {"status": "Unchanged", "message": "", "xero_id": rec.xero_id}
	t = None
	try:
		t = client.tenant_for(doc.company)
		xero_type, body = build(doc)
		h = _hash(body)
		if rec.status == "Synced" and rec.payload_hash == h and mode != "force":
			return {"status": "Unchanged", "message": "", "xero_id": rec.xero_id}
		res = _send(rec, xero_type, body, t)
		rec.update(res)
		rec.xero_type = xero_type
		rec.payload_hash = h
		rec.status = "Synced"
		rec.last_error = ""
	except Skip as e:
		rec.status = "Skipped"
		rec.last_error = str(e)
	except (XeroError, MapError, frappe.ValidationError) as e:
		rec.status = "Error"
		rec.last_error = str(e)[:2000] or e.__class__.__name__
	except Exception as e:
		rec.status = "Error"
		rec.last_error = f"{e.__class__.__name__}: {e}"[:2000]
		frappe.log_error(title=f"Xero: gagal sinkron {doctype} {name}")
	rec.attempts = cint(rec.attempts) + 1
	rec.last_synced_at = now_datetime()
	_save_record(rec, doc)
	return {"status": rec.status, "message": rec.last_error or "", "xero_id": rec.xero_id}


def _send(rec, xero_type, body, t):
	tid = t.tenant_id
	if xero_type in ("Invoice", "Bill"):
		if rec.xero_id and rec.xero_type in ("Invoice", "Bill"):
			body = dict(body, InvoiceID=rec.xero_id)
		inv = client.request("POST", "/Invoices", tid, body={"Invoices": [body]})["Invoices"][0]
		return {
			"xero_id": inv["InvoiceID"],
			"xero_number": inv.get("InvoiceNumber"),
			"xero_status": inv.get("Status"),
			"total": inv.get("Total"),
			"amount_due": inv.get("AmountDue"),
			"amount_paid": inv.get("AmountPaid"),
			"xero_refs": "",
		}
	if xero_type == "Credit Note":
		if rec.xero_id and rec.xero_type == "Credit Note":
			body = dict(body, CreditNoteID=rec.xero_id)
		cn = client.request("POST", "/CreditNotes", tid, body={"CreditNotes": [body]})["CreditNotes"][0]
		out = {
			"xero_id": cn["CreditNoteID"],
			"xero_number": cn.get("CreditNoteNumber"),
			"xero_status": cn.get("Status"),
			"total": cn.get("Total"),
			"amount_due": cn.get("RemainingCredit"),
			"amount_paid": 0,
		}
		_allocate_credit(rec, cn, tid)
		return out
	if xero_type == "Manual Journal":
		if rec.xero_id and rec.xero_type == "Manual Journal":
			body = dict(body, ManualJournalID=rec.xero_id)
		mj = client.request("POST", "/ManualJournals", tid, body={"ManualJournals": [body]})["ManualJournals"][0]
		total = sum(flt(li["LineAmount"]) for li in body["JournalLines"] if flt(li["LineAmount"]) > 0)
		return {"xero_id": mj["ManualJournalID"], "xero_number": "", "xero_status": mj.get("Status"), "total": total, "amount_due": 0, "amount_paid": 0}
	if xero_type == "Bank Transfer":
		if rec.xero_id:
			raise XeroError(_("Bank transfer sudah ada di Xero ({0}) dan tidak bisa diubah lewat API — hapus manual di Xero lalu kirim ulang.").format(rec.xero_id))
		bt = client.request("PUT", "/BankTransfers", tid, body=body)["BankTransfers"][0]
		return {"xero_id": bt["BankTransferID"], "xero_number": "", "xero_status": "AUTHORISED", "total": bt.get("Amount"), "amount_due": 0, "amount_paid": 0}
	if xero_type == "Payment":
		# Payment Xero tidak bisa diubah → hapus yang lama dulu, lalu buat ulang.
		for p in json.loads(rec.xero_refs or "[]"):
			try:
				client.request("POST", f"/Payments/{p['PaymentID']}", tid, body={"Status": "DELETED"})
			except XeroError:
				pass
		res = client.request("PUT", "/Payments", tid, body=body)["Payments"]
		refs = [{"PaymentID": p["PaymentID"], "InvoiceID": p["Invoice"]["InvoiceID"], "Amount": p["Amount"]} for p in res]
		return {
			"xero_id": refs[0]["PaymentID"] if refs else "",
			"xero_number": "",
			"xero_status": "AUTHORISED",
			"total": sum(flt(p["Amount"]) for p in refs),
			"amount_due": 0,
			"amount_paid": 0,
			"xero_refs": json.dumps(refs),
		}
	raise XeroError(_("Objek Xero tidak dikenal: {0}").format(xero_type))


def _allocate_credit(rec, cn, tid):
	"""Retur: alokasikan credit note ke invoice asal (bila asal sudah di Xero & masih ada sisa tagihan)."""
	if cn.get("Status") != "AUTHORISED" or flt(cn.get("RemainingCredit")) <= 0:
		return
	doc = frappe.get_doc(rec.reference_doctype, rec.reference_name)
	if not doc.return_against:
		return
	orig = get_record(doc.doctype, doc.return_against, create=False)
	if not orig or not orig.xero_id or orig.xero_type == "Credit Note":
		return
	inv = client.request("GET", f"/Invoices/{orig.xero_id}", tid)["Invoices"][0]
	amt = min(flt(cn["RemainingCredit"]), flt(inv.get("AmountDue")))
	if inv.get("Status") != "AUTHORISED" or amt <= 0:
		return
	client.request(
		"PUT",
		f"/CreditNotes/{cn['CreditNoteID']}/Allocations",
		tid,
		body={"Allocations": [{"Invoice": {"InvoiceID": orig.xero_id}, "Amount": flt(amt, 2), "Date": str(doc.posting_date)}]},
	)
	cn["RemainingCredit"] = flt(cn["RemainingCredit"]) - amt
	refresh_records([orig.name])


def void(doctype, name):
	"""Dokumen di-cancel → batalkan objek Xero-nya."""
	rec = get_record(doctype, name, create=False)
	if not rec or not rec.xero_id or rec.status == "Voided":
		return {"status": "Skipped", "message": _("Tidak ada objek Xero untuk dibatalkan.")}
	doc = frappe.get_doc(doctype, name)
	try:
		tid = client.tenant_for(doc.company).tenant_id
		if rec.xero_type in ("Invoice", "Bill"):
			status = "DELETED" if rec.xero_status == "DRAFT" else "VOIDED"
			inv = client.request("POST", f"/Invoices/{rec.xero_id}", tid, body={"Invoices": [{"InvoiceID": rec.xero_id, "Status": status}]})["Invoices"][0]
			rec.xero_status = inv.get("Status")
		elif rec.xero_type == "Credit Note":
			status = "DELETED" if rec.xero_status == "DRAFT" else "VOIDED"
			cn = client.request("POST", f"/CreditNotes/{rec.xero_id}", tid, body={"CreditNotes": [{"CreditNoteID": rec.xero_id, "Status": status}]})["CreditNotes"][0]
			rec.xero_status = cn.get("Status")
		elif rec.xero_type == "Manual Journal":
			status = "DELETED" if rec.xero_status == "DRAFT" else "VOIDED"
			mj = client.request("POST", f"/ManualJournals/{rec.xero_id}", tid, body={"ManualJournals": [{"ManualJournalID": rec.xero_id, "Status": status}]})["ManualJournals"][0]
			rec.xero_status = mj.get("Status")
		elif rec.xero_type == "Payment":
			for p in json.loads(rec.xero_refs or "[]"):
				client.request("POST", f"/Payments/{p['PaymentID']}", tid, body={"Status": "DELETED"})
			rec.xero_status = "DELETED"
		else:
			raise XeroError(_("{0} tidak bisa dibatalkan lewat API — hapus manual di Xero.").format(rec.xero_type))
		rec.status = "Voided"
		rec.amount_due = 0
		rec.last_error = ""
	except (XeroError, frappe.ValidationError) as e:
		rec.status = "Error"
		rec.last_error = _("Gagal membatalkan di Xero: {0}").format(e)
	rec.last_synced_at = now_datetime()
	rec.attempts = cint(rec.attempts) + 1
	_save_record(rec, doc)
	return {"status": rec.status, "message": rec.last_error or "", "xero_id": rec.xero_id}


# ───────────────────────── Proses sinkron (batch) ─────────────────────────


def candidates(doctype, company, from_date=None, to_date=None, accounts=None, mode="pending"):
	filters = {"company": company, "docstatus": 1}
	if from_date and to_date:
		filters["posting_date"] = ("between", (from_date, to_date))
	elif from_date:
		filters["posting_date"] = (">=", from_date)
	elif to_date:
		filters["posting_date"] = ("<=", to_date)
	if accounts:
		gl = {"voucher_type": doctype, "account": ("in", accounts), "company": company, "is_cancelled": 0}
		if "posting_date" in filters:
			gl["posting_date"] = filters["posting_date"]
		names = frappe.get_all("GL Entry", gl, pluck="voucher_no", distinct=True)
		if not names:
			return []
		filters["name"] = ("in", list(set(names)))
	if doctype == "Journal Entry":
		# Jurnal yang dibuat sistem untuk dokumen lain (mis. Exchange Gain/Loss) tetap dikirim; JE "Opening Entry" juga.
		pass
	names = frappe.get_all(doctype, filters, pluck="name", order_by="posting_date asc, creation asc")
	if mode == "pending" and names:
		done = set(
			frappe.get_all(
				"Xero Sync Record",
				{"reference_doctype": doctype, "reference_name": ("in", names), "status": ("in", ("Synced", "Skipped"))},
				pluck="reference_name",
			)
		)
		names = [n for n in names if n not in done]
	# dokumen yang sudah di-cancel tapi masih hidup di Xero → batalkan
	cancelled = frappe.get_all(
		"Xero Sync Record",
		{"reference_doctype": doctype, "company": company, "status": "Synced"},
		pluck="reference_name",
	)
	if cancelled:
		cancelled = frappe.get_all(doctype, {"name": ("in", cancelled), "docstatus": 2}, pluck="name")
	return names + [n for n in cancelled if n not in names]


def run(trigger="Manual", company=None, modules=None, from_date=None, to_date=None, accounts=None, mode=None, user=None):
	"""Sinkron batch. modules: list nama DocType; accounts: list akun ERPNext (COA khusus)."""
	s = _settings()
	if isinstance(modules, str):
		modules = json.loads(modules) if modules.startswith("[") else [m.strip() for m in modules.split(",") if m.strip()]
	if isinstance(accounts, str):
		accounts = json.loads(accounts) if accounts.startswith("[") else [a.strip() for a in accounts.split(",") if a.strip()]
	mode = mode or ("pending" if trigger in ("Cron", "Manual", "Demo") else "changed")
	enabled = [dt for dt, f in MODULES.items() if cint(s.get(f))]
	modules = [m for m in (modules or enabled) if m in MODULES]
	if trigger == "Cron":
		modules = [m for m in modules if m in enabled]
	companies = [company] if company else client.connected_companies()
	if not from_date and s.sync_from_date:
		# "Sinkron mulai tanggal" adalah batas bawah untuk semua proses (juga sinkron ulang tanpa tanggal).
		from_date = s.sync_from_date
	log = frappe.get_doc(
		{
			"doctype": "Xero Sync Log",
			"trigger": trigger,
			"status": "Running",
			"user": user or frappe.session.user,
			"started_at": now_datetime(),
			"company": company,
			"modules": ", ".join(MODULE_LABEL.get(m, m) for m in modules),
			"from_date": from_date,
			"to_date": to_date,
			"accounts": "\n".join(accounts or []),
			"force": 1 if mode == "force" else 0,
		}
	).insert(ignore_permissions=True)
	frappe.db.commit()
	counts = {"ok": 0, "errors": 0, "skipped": 0, "total": 0}
	details = []
	try:
		for comp in companies:
			for dt in modules:
				for name in candidates(dt, comp, from_date, to_date, accounts, mode):
					res = push(dt, name, mode=mode if mode != "pending" else "changed")
					counts["total"] += 1
					st = res["status"]
					if st in ("Synced", "Voided"):
						counts["ok"] += 1
					elif st == "Error":
						counts["errors"] += 1
					else:
						counts["skipped"] += 1
					details.append({"doctype": dt, "name": name, "status": st, "message": res.get("message") or ""})
					frappe.db.commit()
		status = "Done with errors" if counts["errors"] else "Done"
		msg = _("{0} dokumen: {1} sukses, {2} gagal, {3} dilewati.").format(counts["total"], counts["ok"], counts["errors"], counts["skipped"])
	except Exception as e:
		frappe.db.rollback()
		status, msg = "Failed", f"{e.__class__.__name__}: {e}"[:1000]
		frappe.log_error(title="Xero: proses sinkron gagal")
	log.reload()
	log.update({"status": status, "finished_at": now_datetime(), "message": msg, "details": json.dumps(details, ensure_ascii=False, indent=1), **counts})
	log.save(ignore_permissions=True)
	frappe.db.set_single_value("Xero Settings", {"last_run": now_datetime(), "last_run_status": f"{status}: {msg}"})
	frappe.db.commit()
	return log.name


def enqueue_run(**kwargs):
	kwargs.setdefault("user", frappe.session.user)
	frappe.enqueue(
		"xero_connect.sync.run",
		queue="long",
		timeout=3600,
		job_id="xero_connect_sync",
		deduplicate=True,
		enqueue_after_commit=True,
		**kwargs,
	)


# ───────────────────────── Status dari Xero (AR/AP) ─────────────────────────


def refresh_records(names=None, company=None, stats=None):
	"""Tarik Status/AmountDue/AmountPaid invoice, bill & credit note yang sudah dikirim.
	Koneksi dengan "Pembayaran dicatat di = Xero": pembayaran Xero yang belum ada → Payment Entry ERPNext.
	`stats` (dict, opsional) diisi {"payments": n, "payment_errors": [...]}."""
	from xero_connect import payments

	stats = stats if stats is not None else {}
	stats.setdefault("payments", 0)
	stats.setdefault("payment_errors", [])
	filters = {"status": "Synced", "xero_type": ("in", ("Invoice", "Bill", "Credit Note"))}
	if names:
		filters["name"] = ("in", names)
	if company:
		filters["company"] = company
	recs = frappe.get_all("Xero Sync Record", filters, ["name", "company", "xero_id", "xero_type"])
	by_company = {}
	for r in recs:
		by_company.setdefault(r.company, []).append(r)
	n = 0
	for comp, rows in by_company.items():
		tid = client.tenant_for(comp).tenant_id
		xero_pays = payments.owner(comp) == "Xero"
		inv_rows = [r for r in rows if r.xero_type != "Credit Note"]
		for i in range(0, len(inv_rows), 50):
			chunk = inv_rows[i : i + 50]
			got = client.request("GET", "/Invoices", tid, params={"IDs": ",".join(r.xero_id for r in chunk)}).get("Invoices") or []
			by_id = {x["InvoiceID"]: x for x in got}
			for r in chunk:
				x = by_id.get(r.xero_id)
				if x:
					_apply_status(r.name, x.get("Status"), x.get("AmountDue"), x.get("AmountPaid"))
					n += 1
					if xero_pays and flt(x.get("AmountPaid")) > 0:
						dt, dn = frappe.db.get_value("Xero Sync Record", r.name, ["reference_doctype", "reference_name"])
						if payments.pending_in_xero(dt, dn, x.get("AmountDue")):
							made, err = payments.import_for(r.name)
							stats["payments"] += made
							if err:
								stats["payment_errors"].append(err)
		for r in rows:
			if r.xero_type == "Credit Note":
				x = (client.request("GET", f"/CreditNotes/{r.xero_id}", tid).get("CreditNotes") or [None])[0]
				if x:
					_apply_status(r.name, x.get("Status"), x.get("RemainingCredit"), 0)
					n += 1
	frappe.db.commit()
	return n


def _apply_status(rec_name, status, due, paid):
	frappe.db.set_value("Xero Sync Record", rec_name, {"xero_status": status, "amount_due": flt(due), "amount_paid": flt(paid)}, update_modified=False)
	dt, name = frappe.db.get_value("Xero Sync Record", rec_name, ["reference_doctype", "reference_name"])
	frappe.db.set_value(dt, name, "xero_status", status, update_modified=False)


# ───────────────────────── Hook dokumen ─────────────────────────


def _wanted(doc):
	s = _settings()
	if not cint(s.enabled) or not cint(s.get(MODULES.get(doc.doctype, ""))):
		return False
	if doc.company not in client.connected_companies():
		return False
	if s.sync_from_date and getdate(doc.posting_date) < getdate(s.sync_from_date):
		return False
	return True


def on_submit(doc, method=None):
	if doc.flags.get("from_xero") or doc.get("xero_origin"):
		return
	s = _settings()
	if cint(s.sync_on_submit) and _wanted(doc):
		frappe.enqueue(
			"xero_connect.sync.push_job",
			queue="short",
			enqueue_after_commit=True,
			job_id=f"xero:{doc.doctype}:{doc.name}",
			deduplicate=True,
			doctype=doc.doctype,
			name=doc.name,
		)


def on_cancel(doc, method=None):
	if not cint(_settings().enabled):
		return
	if frappe.db.get_value("Xero Sync Record", record_name(doc.doctype, doc.name), "status") == "Synced":
		frappe.enqueue(
			"xero_connect.sync.push_job",
			queue="short",
			enqueue_after_commit=True,
			job_id=f"xero:{doc.doctype}:{doc.name}",
			deduplicate=True,
			doctype=doc.doctype,
			name=doc.name,
		)


def push_job(doctype, name):
	push(doctype, name)
	frappe.db.commit()
