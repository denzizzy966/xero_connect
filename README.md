# Xero Connect

App Frappe/ERPNext v16 yang mengirim transaksi ERPNext ke **Xero**: Sales Invoice → Invoice, Purchase Invoice → Bill, Payment Entry → Payment / Bank Transfer, Journal Entry → Manual Journal.
Dilengkapi mapping COA, mapping kontak, jejak per dokumen, sinkron terjadwal (cron) dan sinkron ulang terfilter, serta dashboard sinkron & AR/AP.

PRD lengkap: [docs/PRD.md](docs/PRD.md).

## Pasang

```bash
bench get-app <repo-url>
bench --site <site> install-app xero_connect
bench --site <site> migrate
```

## Coba tanpa akun Xero (Sandbox + data dummy)

```bash
bench --site <site> execute xero_connect.sandbox.setup_demo
# atau untuk satu company tertentu:
bench --site <site> execute xero_connect.sandbox.setup_demo --kwargs "{'company': 'Nama Company'}"
```

Lalu buka `/app/xero-dashboard`.

## Menghubungkan ke Xero asli

1. developer.xero.com → **New app** (Web app). Isi Redirect URI dari **Xero Settings → Redirect URI**.
2. Xero Settings: matikan **Mode Sandbox**, isi Client ID & Client Secret, simpan, klik **Hubungkan ke Xero**.
3. Klik **Muat Organisasi Xero** → pasangkan setiap Company dengan organisasi Xero.
4. **Tarik COA & Kontak** → buka **Xero COA Mapping** → *Saran otomatis* → periksa → simpan.
5. Atur modul, tanggal mulai, jadwal cron → **Sinkron Sekarang**.
