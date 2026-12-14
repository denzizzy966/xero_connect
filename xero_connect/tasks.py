"""Penjadwal: cron Frappe tiap 5 menit → jalankan sinkron bila "Ekspresi Cron" di Xero Settings jatuh tempo."""

import frappe
from croniter import croniter
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime


def validate_cron(expr):
	expr = (expr or "").strip()
	if len(expr.split()) != 5 or not croniter.is_valid(expr):
		frappe.throw(_("Ekspresi cron tidak valid: {0}. Contoh: */30 * * * *").format(expr))
	return expr


def next_runs(expr, count=5, base=None):
	it = croniter(validate_cron(expr), get_datetime(base or now_datetime()))
	return [it.get_next(type(now_datetime())) for _ in range(count)]


def due(expr, last_run, now=None):
	"""Apakah jadwal sudah jatuh tempo sejak run terakhir?"""
	now = get_datetime(now or now_datetime())
	if not last_run:
		return True
	nxt = croniter(expr, get_datetime(last_run)).get_next(type(now))
	return nxt <= now


def tick():
	s = frappe.get_cached_doc("Xero Settings")
	if not cint(s.enabled) or not cint(s.auto_sync) or not s.sync_cron or not frappe.db.exists("Xero Connection", {"enabled": 1}):
		return
	try:
		validate_cron(s.sync_cron)
	except frappe.ValidationError:
		return
	if due(s.sync_cron, s.last_run):
		from xero_connect.sync import enqueue_run

		enqueue_run(trigger="Cron", user="Administrator")


def keep_alive():
	"""Refresh token Xero hangus bila 60 hari tidak dipakai — segarkan tiap koneksi sekali sehari."""
	from xero_connect.client import refresh

	for c in frappe.get_all("Xero Connection", {"enabled": 1, "sandbox_mode": 0}, ["name", "token_expires_at"]):
		from frappe.utils.password import get_decrypted_password

		if not get_decrypted_password("Xero Connection", c.name, "refresh_token", raise_exception=False):
			continue
		if c.token_expires_at and get_datetime(c.token_expires_at) > add_to_date(now_datetime(), minutes=5):
			continue
		try:
			refresh(c.name)
		except Exception:
			frappe.log_error(title=f"Xero: gagal menyegarkan token harian {c.name}")
