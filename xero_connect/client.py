"""Klien Xero API (OAuth 2.0) — atau Xero tiruan (sandbox.py) bila Mode Sandbox aktif.

Semua panggilan lewat `request()`:
- token akses (30 menit) disegarkan otomatis; refresh token Xero berganti tiap refresh → disimpan ulang.
- HTTP 429 (batas 60 panggilan/menit) → tunggu sesuai Retry-After lalu ulangi.
- Error validasi Xero (HTTP 400, ValidationErrors) → XeroError dengan pesan yang bisa dibaca Finance.
"""

import base64
import json
import re
from datetime import datetime, timezone
import secrets
import time
from urllib.parse import urlencode

import frappe
import requests
from frappe import _
from frappe.utils import add_to_date, get_datetime, get_url, getdate, now_datetime

AUTH_URL = "https://login.xero.com/identity/connect/authorize"
TOKEN_URL = "https://identity.xero.com/connect/token"
CONNECTIONS_URL = "https://api.xero.com/connections"
API_URL = "https://api.xero.com/api.xro/2.0"
TIMEOUT = 60


class XeroError(frappe.ValidationError):
	"""Penolakan dari Xero (atau sandbox) — pesannya aman ditampilkan ke pengguna."""

	def __init__(self, message, status=None, payload=None):
		super().__init__(message)
		self.status = status
		self.payload = payload


def settings():
	return frappe.get_single("Xero Settings")


def connection(company):
	"""Xero Connection (dokumen) untuk Company — satu organisasi Xero per Company."""
	if not company or not frappe.db.exists("Xero Connection", company):
		raise XeroError(_("Company {0} belum punya Xero Connection. Buat di Xero Connect → Xero Connection.").format(company))
	return frappe.get_doc("Xero Connection", company)


def tenant_for(company):
	"""Koneksi aktif + organisasi Xero untuk Company (punya tenant_id, akun default, tracking category)."""
	c = connection(company)
	if not c.enabled:
		raise XeroError(_("Xero Connection {0} dinonaktifkan.").format(company))
	if not c.tenant_id:
		raise XeroError(_("Xero Connection {0} belum memilih organisasi Xero (Hubungkan ke Xero → Pilih Organisasi).").format(company))
	return c


def connected_companies():
	"""Company dengan koneksi aktif & organisasi terpilih, urut nama."""
	return frappe.get_all("Xero Connection", {"enabled": 1, "tenant_id": ("is", "set")}, pluck="company", order_by="company asc")


def _conn_by_tenant(tenant_id):
	name = frappe.db.get_value("Xero Connection", {"tenant_id": tenant_id}, "name") if tenant_id else None
	if not name:
		raise XeroError(_("Tenant Xero {0} tidak terhubung ke Company mana pun.").format(tenant_id))
	return frappe.get_doc("Xero Connection", name)


def is_sandbox(company):
	return bool(frappe.db.get_value("Xero Connection", company, "sandbox_mode"))


def redirect_uri():
	return get_url("/api/method/xero_connect.api.oauth_callback")


# ───────────────────────── OAuth (per Xero Connection) ─────────────────────────


def authorize_url(conn):
	if conn.sandbox_mode:
		return None
	if not conn.client_id or not conn.get_password("client_secret", raise_exception=False):
		frappe.throw(_("Isi Client ID dan Client Secret, lalu simpan."))
	state = secrets.token_urlsafe(24)
	frappe.cache.set_value(f"xero_oauth_state:{state}", {"user": frappe.session.user, "conn": conn.name}, expires_in_sec=900)
	q = {
		"response_type": "code",
		"client_id": conn.client_id,
		"redirect_uri": redirect_uri(),
		"scope": " ".join((conn.scopes or "").split()),
		"state": state,
	}
	return f"{AUTH_URL}?{urlencode(q)}"


def check_state(state):
	"""Validasi state OAuth → nama Xero Connection yang sedang dihubungkan."""
	data = frappe.cache.get_value(f"xero_oauth_state:{state}") if state else None
	if not data or data.get("user") != frappe.session.user:
		frappe.throw(_("Sesi otorisasi Xero tidak valid atau kedaluwarsa. Ulangi 'Hubungkan ke Xero'."), frappe.PermissionError)
	frappe.cache.delete_value(f"xero_oauth_state:{state}")
	return data["conn"]


def _basic(conn):
	raw = f"{conn.client_id}:{conn.get_password('client_secret')}".encode()
	return "Basic " + base64.b64encode(raw).decode()


def _save_tokens(conn, data):
	conn.access_token = data["access_token"]
	if data.get("refresh_token"):
		conn.refresh_token = data["refresh_token"]
	conn.token_expires_at = add_to_date(now_datetime(), seconds=int(data.get("expires_in") or 1800) - 60)
	conn.flags.ignore_permissions = True
	conn.save()
	frappe.db.commit()


def exchange_code(conn, code):
	r = requests.post(
		TOKEN_URL,
		data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri()},
		headers={"Authorization": _basic(conn)},
		timeout=TIMEOUT,
	)
	if r.status_code != 200:
		raise XeroError(_("Xero menolak kode otorisasi: {0}").format(r.text[:300]), r.status_code)
	_save_tokens(conn, r.json())
	conn.reload()
	conn.connection_status = "Terhubung"
	conn.connected_at = now_datetime()
	conn.connected_by = frappe.session.user
	conn.save(ignore_permissions=True)
	frappe.db.commit()


def connect_sandbox(conn):
	from xero_connect import sandbox

	sandbox.connections(conn.company)
	conn.access_token = "sandbox-token"
	conn.refresh_token = "sandbox-refresh"
	conn.token_expires_at = add_to_date(now_datetime(), days=3650)
	conn.connection_status = "Terhubung (Sandbox)"
	conn.connected_at = now_datetime()
	conn.connected_by = frappe.session.user
	conn.tenant_id = sandbox.tenant_id_for(conn.company)
	conn.save(ignore_permissions=True)
	load_organisation(conn)


def load_organisation(conn):
	org = request("GET", "/Organisation", conn.tenant_id)["Organisations"][0]
	conn.reload()
	conn.tenant_name = org.get("Name")
	conn.short_code = org.get("ShortCode")
	conn.base_currency = org.get("BaseCurrency")
	conn.save(ignore_permissions=True)
	return conn


def access_token(conn):
	tok = conn.get_password("access_token", raise_exception=False)
	if tok and conn.token_expires_at and get_datetime(conn.token_expires_at) > now_datetime():
		return tok
	return refresh(conn.name)


def refresh(conn_name):
	"""Segarkan token. Dikunci per koneksi agar dua worker tidak memakai refresh token yang sama (Xero hanya menerima sekali)."""
	lock = frappe.cache.lock(f"xero_token_refresh:{conn_name}", timeout=30) if hasattr(frappe.cache, "lock") else _nolock()
	with lock:
		conn = frappe.get_doc("Xero Connection", conn_name)
		if conn.token_expires_at and get_datetime(conn.token_expires_at) > now_datetime():
			tok = conn.get_password("access_token", raise_exception=False)
			if tok:
				return tok
		rt = conn.get_password("refresh_token", raise_exception=False)
		if not rt:
			raise XeroError(_("{0} belum terhubung ke Xero. Buka Xero Connection → Hubungkan ke Xero.").format(conn_name))
		r = requests.post(
			TOKEN_URL,
			data={"grant_type": "refresh_token", "refresh_token": rt},
			headers={"Authorization": _basic(conn)},
			timeout=TIMEOUT,
		)
		if r.status_code != 200:
			conn.connection_status = "Terputus — hubungkan ulang"
			conn.save(ignore_permissions=True)
			frappe.db.commit()
			raise XeroError(_("Token Xero {0} tidak bisa disegarkan ({1}). Hubungkan ulang.").format(conn_name, r.text[:200]), r.status_code)
		data = r.json()
		_save_tokens(conn, data)
		return data["access_token"]


class _nolock:
	def __enter__(self):
		return self

	def __exit__(self, *a):
		return False


def connections(conn):
	"""Organisasi Xero yang diizinkan untuk token koneksi ini: [{id, tenantId, tenantName, tenantType}]."""
	if conn.sandbox_mode:
		from xero_connect import sandbox

		return sandbox.connections(conn.company)
	r = requests.get(CONNECTIONS_URL, headers={"Authorization": f"Bearer {access_token(conn)}"}, timeout=TIMEOUT)
	if r.status_code != 200:
		raise XeroError(_("Gagal membaca organisasi Xero: {0}").format(r.text[:200]), r.status_code)
	return r.json()


def disconnect(conn):
	if not conn.sandbox_mode and conn.get_password("access_token", raise_exception=False):
		try:
			for c in connections(conn):
				if c.get("tenantId") == conn.tenant_id:
					requests.delete(f"{CONNECTIONS_URL}/{c['id']}", headers={"Authorization": f"Bearer {access_token(conn)}"}, timeout=TIMEOUT)
		except Exception:
			frappe.log_error(title=f"Xero: gagal memutus koneksi {conn.name} di sisi Xero")
	conn.reload()
	conn.access_token = None
	conn.refresh_token = None
	conn.token_expires_at = None
	conn.connection_status = "Tidak terhubung"
	conn.connected_at = None
	conn.save(ignore_permissions=True)


# ───────────────────────── Request ─────────────────────────


def request(method, path, tenant_id, params=None, body=None, retries=3):
	"""Panggil Xero Accounting API. `path` relatif, mis. "/Invoices". Kembalikan dict JSON.
	Token & mode sandbox diambil dari Xero Connection pemilik tenant_id."""
	conn = _conn_by_tenant(tenant_id)
	if conn.sandbox_mode:
		from xero_connect import sandbox

		res = sandbox.handle(method, path, tenant_id, params or {}, body)
		return _check(res.get("_status", 200), res)

	url = API_URL + path
	for attempt in range(retries + 1):
		headers = {
			"Authorization": f"Bearer {access_token(conn)}",
			"xero-tenant-id": tenant_id,
			"Accept": "application/json",
		}
		r = requests.request(method, url, params=params, json=body, headers=headers, timeout=TIMEOUT)
		if r.status_code == 401 and attempt == 0:
			# token dicabut/kedaluwarsa lebih cepat → paksa refresh sekali
			frappe.db.set_value("Xero Connection", conn.name, "token_expires_at", None)
			conn.token_expires_at = None
			continue
		if r.status_code == 429 and attempt < retries:
			time.sleep(min(int(r.headers.get("Retry-After") or 5), 60))
			continue
		if r.status_code >= 500 and attempt < retries:
			time.sleep(2 * (attempt + 1))
			continue
		try:
			data = r.json()
		except ValueError:
			data = {"Message": r.text[:500]}
		return _check(r.status_code, data)
	raise XeroError(_("Xero tidak merespons setelah beberapa percobaan."))


def _check(status, data):
	if status < 300:
		return data
	raise XeroError(error_text(data) or _("Xero menolak permintaan (HTTP {0}).").format(status), status, data)


def error_text(data):
	"""Ambil pesan validasi Xero yang paling berguna dari respons error."""
	if not isinstance(data, dict):
		return str(data)[:500]
	msgs = []
	for el in data.get("Elements") or []:
		for v in el.get("ValidationErrors") or []:
			msgs.append(v.get("Message"))
		for li in el.get("LineItems") or el.get("JournalLines") or []:
			for v in li.get("ValidationErrors") or []:
				msgs.append(v.get("Message"))
	if not msgs and data.get("Message"):
		msgs.append(data["Message"])
	if not msgs and data.get("Detail"):
		msgs.append(data["Detail"])
	seen, out = set(), []
	for m in msgs:
		if m and m not in seen:
			seen.add(m)
			out.append(m)
	return "; ".join(out)


def deep_link(xero_type, xero_id, short_code=None):
	"""URL untuk membuka objek di aplikasi web Xero."""
	if not xero_id:
		return None
	paths = {
		"Invoice": f"/AccountsReceivable/View.aspx?InvoiceID={xero_id}",
		"Bill": f"/AccountsPayable/View.aspx?InvoiceID={xero_id}",
		"Credit Note": f"/AccountsReceivable/ViewCreditNote.aspx?creditNoteID={xero_id}",
		"Manual Journal": f"/Journal/View.aspx?invoiceID={xero_id}",
	}
	path = paths.get(xero_type)
	if not path:
		return None
	if short_code:
		return f"https://go.xero.com/organisationlogin/default.aspx?shortcode={short_code}&redirecturl={path}"
	return "https://go.xero.com" + path


def xdate(value):
	"""Tanggal dari JSON Xero → date. Xero memakai "/Date(1734134400000+0000)/" (atau ISO pada *DateString)."""
	if not value:
		return None
	v = str(value)
	m = re.match(r"^/Date\((-?\d+)([+-]\d{4})?\)/$", v)
	if m:
		return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc).date()
	return getdate(v[:10])


def dumps(obj):
	return json.dumps(obj, sort_keys=True, default=str, separators=(",", ":"))
