"""Webhook Xero → ERPNext.

Xero mengirim POST ke Delivery URL setiap kali invoice/bill/credit note/kontak berubah di organisasi yang
terhubung (mis. invoice dibayar lewat bank feed Xero). Aturan Xero:
- header `x-xero-signature` = base64(HMAC-SHA256(body mentah, Webhook Key)); salah → wajib balas 401;
- balas 200 dengan body kosong dalam 5 detik → pekerjaan berat dilempar ke antrean;
- "Intent to receive": saat webhook disimpan di developer.xero.com, Xero mengirim payload tanpa event,
  sebagian dengan tanda tangan salah — endpoint lulus bila menjawab 200/401 dengan benar.

Satu Delivery URL untuk semua Xero Connection: tanda tangan dicocokkan dengan Webhook Key tiap koneksi,
lalu tiap event diarahkan ke koneksi yang tenant_id-nya sama.
"""

import base64
import hashlib
import hmac
import json
import secrets

import frappe
from frappe import _
from frappe.utils import cint, get_url, now_datetime
from frappe.utils.password import get_decrypted_password
from werkzeug.wrappers import Response


def delivery_url():
	return get_url("/api/method/xero_connect.webhook.receive")


def sign(body: bytes, key: str) -> str:
	return base64.b64encode(hmac.new(key.encode(), body, hashlib.sha256).digest()).decode()


@frappe.whitelist(allow_guest=True, methods=["POST"])
def receive():
	status = handle(frappe.request.get_data() or b"", frappe.request.headers.get("x-xero-signature") or "")
	return Response(status=status)


def _keys():
	"""[(nama koneksi, tenant_id, webhook key)] untuk koneksi yang menerima webhook."""
	out = []
	for c in frappe.get_all("Xero Connection", {"enabled": 1, "webhook_enabled": 1}, ["name", "tenant_id"]):
		key = get_decrypted_password("Xero Connection", c.name, "webhook_key", raise_exception=False)
		if key:
			out.append((c.name, c.tenant_id, key))
	return out


def handle(body: bytes, signature: str) -> int:
	"""Verifikasi & catat. Kembalikan kode HTTP (200 / 401). Pemrosesan event dilakukan di antrean."""
	matched = [(name, tid) for name, tid, key in _keys() if signature and hmac.compare_digest(sign(body, key), signature)]
	if not matched:
		return 401
	try:
		payload = json.loads(body or b"{}")
	except ValueError:
		return 400
	events = payload.get("events") or []
	now = now_datetime()
	if not events:
		for name, _tid in matched:
			_mark(name, now, _("Intent to receive OK — webhook terverifikasi."))
		frappe.db.commit()
		return 200
	if not cint(frappe.db.get_single_value("Xero Settings", "enabled")):
		for name, _tid in matched:
			_mark(name, now, _("{0} event diabaikan — sinkron dimatikan di Xero Settings.").format(len(events)))
		frappe.db.commit()
		return 200
	for name, tid in matched:
		mine = [e for e in events if e.get("tenantId") == tid]
		if not mine:
			continue
		log = frappe.get_doc(
			{
				"doctype": "Xero Webhook Log",
				"connection": name,
				"received_at": now,
				"status": "Diterima",
				"events": len(mine),
				"payload": json.dumps({"events": mine}, indent=1),
			}
		).insert(ignore_permissions=True)
		_mark(name, now, _("{0} event diterima ({1}).").format(len(mine), log.name))
		frappe.enqueue("xero_connect.webhook.process", queue="short", enqueue_after_commit=True, log_name=log.name)
	frappe.db.commit()
	return 200


def _mark(conn, at, msg):
	frappe.db.set_value("Xero Connection", conn, {"webhook_last_at": at, "webhook_last_status": msg}, update_modified=False)


def process(log_name):
	"""Perbarui dokumen ERPNext dari event webhook: status, sisa tagihan & pembayaran invoice/bill/credit note."""
	from xero_connect import sync

	# Permintaan webhook datang tanpa login (Guest); pekerjaan antrean ini berjalan sebagai pengguna sistem.
	frappe.set_user("Administrator")
	log = frappe.get_doc("Xero Webhook Log", log_name)
	company = frappe.db.get_value("Xero Connection", log.connection, "company")
	events = json.loads(log.payload or "{}").get("events") or []
	ids = {e.get("resourceId") for e in events if (e.get("eventCategory") or "").upper() in ("INVOICE", "CREDITNOTE", "CREDIT_NOTE")}
	contacts = {e.get("resourceId") for e in events if (e.get("eventCategory") or "").upper() == "CONTACT"}
	try:
		recs = frappe.get_all("Xero Sync Record", {"company": company, "xero_id": ("in", list(ids) or [""])}, pluck="name")
		stats = {}
		n = sync.refresh_records(names=recs, stats=stats) if recs else 0
		outside = len(ids) - len(recs)
		frappe.cache.delete_value(f"xero_arap:{company}")
		parts = [_("{0} dokumen ERPNext diperbarui").format(n)]
		if stats.get("payments"):
			parts.append(_("{0} Payment Entry dibuat dari pembayaran Xero").format(stats["payments"]))
		if stats.get("payment_errors"):
			parts.append(_("gagal impor pembayaran: {0}").format("; ".join(stats["payment_errors"])[:300]))
		if outside > 0:
			parts.append(_("{0} dokumen dibuat langsung di Xero (masuk AR/AP saja)").format(outside))
		if contacts:
			parts.append(_("{0} kontak berubah").format(len(contacts)))
		log.db_set({"status": "Diproses", "updated": n, "message": "; ".join(parts)})
		_mark(log.connection, log.received_at, f"{log.name}: " + "; ".join(parts))
	except Exception as e:
		log.db_set({"status": "Gagal", "message": str(e)[:500]})
		frappe.log_error(title=f"Xero webhook {log_name} gagal")
	frappe.db.commit()
	return log.name


# ───────────────────────── Uji (sandbox) ─────────────────────────


@frappe.whitelist(methods=["POST"])
def send_test(connection):
	"""Sandbox: bayar satu invoice langsung 'di Xero', lalu kirim webhook bertanda tangan seperti Xero sungguhan."""
	from xero_connect import client
	from xero_connect.api import _require

	_require({"System Manager", "Xero Manager"})
	conn = frappe.get_doc("Xero Connection", connection)
	if not conn.sandbox_mode:
		frappe.throw(_("Event uji hanya untuk Mode Sandbox. Untuk Xero asli, ubah sebuah invoice di Xero."))
	key = conn.get_password("webhook_key", raise_exception=False)
	if not key:
		key = secrets.token_urlsafe(48)
		conn.webhook_key = key
		conn.webhook_enabled = 1
		conn.save(ignore_permissions=True)
	rec = frappe.db.get_value(
		"Xero Sync Record",
		{"company": conn.company, "status": "Synced", "xero_type": "Invoice", "amount_due": (">", 0)},
		["name", "reference_name", "xero_id", "amount_due"],
		as_dict=True,
		order_by="posting_date asc",
	)
	if not rec:
		frappe.throw(_("Tidak ada invoice tersinkron yang belum lunas untuk diuji."))
	client.request(
		"PUT",
		"/Payments",
		conn.tenant_id,
		body={"Payments": [{"Invoice": {"InvoiceID": rec.xero_id}, "Account": {"Code": conn.default_bank_account or "090"}, "Date": str(now_datetime().date()), "Amount": rec.amount_due, "Reference": "Bayar di Xero (uji webhook)"}]},
	)
	body = json.dumps(
		{
			"events": [
				{
					"resourceUrl": f"https://api.xero.com/api.xro/2.0/Invoices/{rec.xero_id}",
					"resourceId": rec.xero_id,
					"eventDateUtc": now_datetime().strftime("%Y-%m-%dT%H:%M:%S.000"),
					"eventType": "UPDATE",
					"eventCategory": "INVOICE",
					"tenantId": conn.tenant_id,
					"tenantType": "ORGANISATION",
				}
			],
			"firstEventSequence": 1,
			"lastEventSequence": 1,
			"entropy": secrets.token_hex(10).upper(),
		}
	).encode()
	status = handle(body, sign(body, key))
	log = frappe.db.get_value("Xero Webhook Log", {"connection": conn.name}, "name", order_by="creation desc")
	if status == 200 and log:
		process(log)
	pe = frappe.db.get_value("Payment Entry", {"xero_origin": ("is", "set"), "docstatus": ("<", 2), "company": conn.company}, "name", order_by="creation desc")
	return {
		"status": status,
		"invoice": rec.reference_name,
		"log": log,
		"xero_status": frappe.db.get_value("Xero Sync Record", rec.name, "xero_status"),
		"payment_owner": conn.payment_owner,
		"payment_entry": pe if conn.payment_owner == "Xero" else None,
		"message": frappe.db.get_value("Xero Webhook Log", log, "message") if log else None,
	}
