"""Pembayaran dicatat di Xero → Payment Entry ERPNext (Xero Connection.payment_owner = "Xero").

Dipanggil dari refresh_records (webhook & tarik status terjadwal) untuk invoice/bill yang sisa tagihannya di
ERPNext lebih besar daripada di Xero — artinya ada pembayaran di Xero yang belum tercatat di ERPNext.

Anti-dobel:
- Payment Entry hasil impor menyimpan PaymentID Xero di field `xero_origin` (unik per pembayaran);
- PaymentID yang dulu dikirim DARI ERPNext (tercatat di xero_refs Xero Sync Record) tidak diimpor balik;
- Payment Entry ber-`xero_origin` tidak pernah dikirim ke Xero (sync.build_payment).
"""

import json

import frappe
from frappe import _
from frappe.utils import flt

from xero_connect import client


def owner(company):
	return frappe.db.get_value("Xero Connection", company, "payment_owner") or "ERPNext"


def pending_in_xero(doctype, name, xero_amount_due):
	"""True bila ERPNext masih mencatat sisa tagihan lebih besar dari Xero."""
	outstanding = flt(frappe.db.get_value(doctype, name, "outstanding_amount"))
	return outstanding - flt(xero_amount_due) > 0.01


def _known_ids(company):
	ids = set(frappe.get_all("Payment Entry", {"company": company, "xero_origin": ("is", "set"), "docstatus": ("<", 2)}, pluck="xero_origin"))
	for refs in frappe.get_all("Xero Sync Record", {"company": company, "xero_type": "Payment", "xero_refs": ("is", "set")}, pluck="xero_refs"):
		for r in json.loads(refs or "[]"):
			if r.get("PaymentID"):
				ids.add(r["PaymentID"])
	return ids


def _bank_account(conn, code):
	"""Akun bank Xero (kode) → akun Kas/Bank ERPNext lewat Xero Account Map, cadangan: setelan koneksi."""
	if code:
		for acc in frappe.get_all("Xero Account Map", {"company": conn.company, "xero_code": code}, pluck="erp_account"):
			if frappe.get_cached_value("Account", acc, "account_type") in ("Bank", "Cash"):
				return acc
	if conn.payment_bank_account:
		return conn.payment_bank_account
	raise frappe.ValidationError(
		_("Akun bank Xero {0} belum dipetakan ke akun Kas/Bank ERPNext. Petakan di Xero COA Mapping atau isi 'Akun Kas/Bank ERPNext Cadangan' di Xero Connection {1}.").format(code or "?", conn.company)
	)


def import_for(rec_name):
	"""Buat Payment Entry untuk pembayaran Xero yang belum ada di ERPNext. Kembalikan (jumlah dibuat, pesan error)."""
	from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

	rec = frappe.db.get_value("Xero Sync Record", rec_name, ["company", "reference_doctype", "reference_name", "xero_id", "xero_type"], as_dict=True)
	if rec.xero_type not in ("Invoice", "Bill"):
		return 0, None
	conn = client.tenant_for(rec.company)
	inv = (client.request("GET", f"/Invoices/{rec.xero_id}", conn.tenant_id).get("Invoices") or [None])[0]
	if not inv:
		return 0, None
	doc_currency = frappe.db.get_value(rec.reference_doctype, rec.reference_name, "currency")
	company_currency = frappe.get_cached_value("Company", rec.company, "default_currency")
	if doc_currency != company_currency:
		return 0, _("{0}: pembayaran valuta asing dari Xero belum didukung — catat manual.").format(rec.reference_name)
	known = _known_ids(rec.company)
	made, errors = 0, []
	for p in sorted(inv.get("Payments") or [], key=lambda x: str(x.get("Date"))):
		pid = p.get("PaymentID")
		if not pid or pid in known or (p.get("Status") or "AUTHORISED") == "DELETED":
			continue
		frappe.db.savepoint("xero_pe")
		try:
			full = (client.request("GET", f"/Payments/{pid}", conn.tenant_id).get("Payments") or [p])[0]
			if (full.get("Status") or "AUTHORISED") == "DELETED":
				continue
			amount = flt(full.get("Amount") or p.get("Amount"), 2)
			outstanding = flt(frappe.db.get_value(rec.reference_doctype, rec.reference_name, "outstanding_amount"))
			if amount <= 0 or outstanding <= 0:
				continue
			amount = min(amount, outstanding)
			bank = _bank_account(conn, (full.get("Account") or {}).get("Code"))
			date = client.xdate(full.get("Date") or p.get("Date"))
			pe = get_payment_entry(rec.reference_doctype, rec.reference_name, party_amount=amount, bank_account=bank)
			pe.posting_date = date
			pe.reference_date = date
			pe.reference_no = (full.get("Reference") or f"Xero {pid[:8]}")[:140]
			pe.paid_amount = amount
			pe.received_amount = amount
			for r in pe.references:
				r.allocated_amount = amount
			pe.remarks = _("Dibayar di Xero (Payment ID {0}) — dibuat otomatis oleh Xero Connect.").format(pid)
			pe.xero_origin = pid
			pe.xero_sync_status = "Dari Xero"
			pe.xero_id = pid
			pe.flags.from_xero = True
			pe.flags.ignore_permissions = True
			pe.insert()
			if conn.submit_xero_payments:
				pe.submit()
			known.add(pid)
			made += 1
		except Exception as e:
			# hanya batalkan PE ini — status invoice yang baru ditarik tetap tersimpan
			frappe.db.rollback(save_point="xero_pe")
			errors.append(f"{rec.reference_name}: {str(e) or type(e).__name__}")
			frappe.log_error(title=f"Xero: gagal membuat Payment Entry dari Xero untuk {rec.reference_name}")
	frappe.db.commit()
	return made, "; ".join(errors) or None
