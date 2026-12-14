# PRD — Xero Connect (ERPNext ↔ Xero)

Versi 0.1 · Desember 2026 · Status: dibangun dan diuji di lokal (mode sandbox). Uji berikutnya di halosocia dengan akun test Xero.

## 1. Latar belakang

- RMI dan grup Magick memakai ERPNext v16 sebagai sistem operasional: penjualan, pembelian, stok, Request to Pay dan Booking Ops.
- Pembukuan grup (MG) masih memakai **Xero**.
- Selama ini perpindahan data dilakukan manual. Alat `MG GL XERO` (FastAPI, xero.halosocia.my.id) membaca ekspor *General Ledger Detail* Xero, memetakan COA, lalu mendorongnya ke ERPNext. Arahnya **Xero → ERPNext**, berbasis file, dan dijalankan satu per satu.

Yang dibutuhkan sekarang adalah konektor resmi lewat **Xero API**:

- transaksi ERPNext otomatis masuk ke Xero (invoice penjualan, tagihan pembelian, pembayaran, jurnal);
- setiap dokumen ERPNext tahu pasangannya di Xero;
- pemetaan COA mudah dikelola;
- ada dashboard untuk memantau sinkron, AR/AP dan jurnal.

## 2. Tujuan

| # | Tujuan | Ukuran berhasil |
|---|---|---|
| G1 | Dokumen ERPNext yang di-submit masuk ke Xero tanpa input ulang | ≥ 95% dokumen tersinkron otomatis per hari, sisanya muncul sebagai Error yang bisa diperbaiki |
| G2 | Setiap SI/PI/PE/JE punya jejak ke objek Xero | Field "Xero" di form: ID, nomor, status, tautan buka di Xero |
| G3 | Finance bisa mengatur semua tanpa developer | Settings: API Xero, jadwal cron, modul, tanggal mulai, mapping COA, sinkron ulang |
| G4 | Saldo AR/AP ERPNext vs Xero bisa dibandingkan | Dashboard AR/AP per company, aging, selisih |
| G5 | Bisa dicoba tanpa akun Xero | Mode **Sandbox** + data dummy, satu perintah |

## 3. Bukan cakupan (Fase 1)

- Sinkron stok / item inventory ke Xero (Xero bukan sistem stok grup).
- Payroll Xero.
- Rekonsiliasi bank di Xero. Itu tetap dikerjakan di Xero.
- Impor transaksi Xero → ERPNext. Arah ini sudah ditangani `MG GL XERO`; Fase 3 menggabungkannya.
- Uang muka tanpa invoice dan Payment Entry dengan potongan (deductions). Keduanya ditandai *Skipped* dengan alasan jelas (Fase 2).

## 4. Pengguna & peran

| Peran | Kebutuhan |
|---|---|
| **Xero Manager** (Finance lead) | Menghubungkan Xero, mengatur jadwal, modul, mapping COA, sinkron ulang |
| Accounts Manager / Accounts User | Melihat dashboard, status per dokumen, mencoba ulang dokumen gagal |
| System Manager | Semua |

## 5. Alur utama

```
Submit SI/PI/PE/JE ──(opsional: langsung)──┐
Cron "Jadwal Sinkron" (mis. tiap 30 menit) ──┼─► Mesin sinkron ─► Xero API (atau Sandbox)
Tombol "Sinkron sekarang"/"Sinkron ulang" ───┘          │
                                                        ├─► Xero Sync Record (1 per dokumen)
                                                        ├─► Field Xero di dokumen ERPNext
                                                        └─► Xero Sync Log (1 per proses)
Cancel dokumen ─► Void/Delete di Xero
Tarik status ─► AmountDue/Status Xero ─► Dashboard AR/AP
```

### 5.1 Pemetaan objek

| ERPNext | Xero | Catatan |
|---|---|---|
| Sales Invoice | Invoice `ACCREC` | Nomor = nama SI. Retur → Credit Note `ACCRECCREDIT` + alokasi ke invoice asal |
| Purchase Invoice | Bill `ACCPAY` | Nomor = Supplier Invoice No (bill_no) atau nama PI. Retur → `ACCPAYCREDIT` |
| Payment Entry (Receive/Pay, dengan referensi invoice) | Payment | 1 Payment per baris referensi. Invoice belum tersinkron → disinkron dulu |
| Payment Entry (Internal Transfer) | Bank Transfer | Antar akun bank Xero |
| Journal Entry | Manual Journal | Tidak boleh menyentuh akun sistem Xero (AR/AP/bank). Ditolak dengan pesan jelas |
| Customer / Supplier | Contact | Dicari berdasarkan nama, dibuat bila belum ada. Disimpan di Xero Contact Map |
| Account (leaf) | Account (Code) | Xero Account Map per company |
| Company | Organisation (tenant) | Satu company ↔ satu tenant Xero |

### 5.2 Aturan baris & pajak

- **Baris item**: `UnitAmount = net_amount / qty`, sehingga diskon dokumen sudah termasuk. Akun = map(akun income/expense item). Satu baris Xero per baris item.
- **Pajak (mode default "Baris pajak terpisah")**:
  - Setiap baris pajak ERPNext menjadi baris Xero dengan akun = map(account_head) dan `TaxType = NONE`.
  - Pajak *Deduct*, mis. PPh 23 dipotong pada PI, menjadi baris **negatif**.
  - Total Xero selalu sama dengan grand total ERPNext.
- **Pembulatan**: selisih `rounded_total − grand_total` masuk akun Rounding (default per tenant).
- **Mata uang**: `CurrencyCode` mengikuti dokumen, `CurrencyRate` mengikuti `conversion_rate` bila beda dengan mata uang dasar org.
- **Status invoice**: mengikuti setelan, `AUTHORISED` (default; wajib agar bisa dibayar) atau `DRAFT`.

### 5.3 Idempotensi & pembaruan

- Setiap dokumen punya satu **Xero Sync Record**: xero_id, nomor, status, hash payload, error, jumlah percobaan.
- Payload sama dan sudah Synced → dilewati (*Unchanged*). Payload berbeda (mis. mapping COA diubah) → objek Xero yang sama diperbarui, bukan dibuat ganda.
- Dokumen di-cancel: invoice/bill **VOIDED** (AUTHORISED) atau **DELETED** (DRAFT), payment **DELETED**, manual journal **VOIDED**.
- Dokumen amend punya nama baru, jadi dibuat sebagai objek Xero baru.

## 6. Koneksi & Settings

### 6.1 Xero Connection (DocType biasa, satu record per Company)

Satu organisasi Xero = satu Company. Kredensial disimpan per record (bukan hardcode, bukan Single), jadi tiap Company boleh memakai app Xero sendiri atau berbagi satu app.

| Bagian | Isi |
|---|---|
| Koneksi | Company (unik, jadi nama record), Aktif, **Mode Sandbox**, status koneksi, terhubung sejak/oleh |
| Xero App (API) | Client ID, Client Secret (terenkripsi), Scopes, Redirect URI (otomatis, tombol Salin), **Hubungkan ke Xero** (OAuth 2.0; `state` membawa nama koneksi) / Putuskan. Token akses & refresh disimpan terenkripsi per koneksi, disegarkan dengan kunci per koneksi |
| Organisasi Xero | **Pilih Organisasi Xero** dari daftar yang diizinkan token; satu organisasi tidak boleh dipakai dua Company; ganti organisasi ditolak bila sudah ada dokumen tersinkron. Tenant ID, nama, short code, mata uang dasar |
| Webhook | Terima Webhook, **Webhook Key** (terenkripsi), **Delivery URL** `/api/method/xero_connect.webhook.receive` (tombol Salin), webhook terakhir & hasilnya, tombol **Kirim Event Uji** (sandbox) |
| Akun default & cost center | Kode akun default penjualan/pembelian/bank/pembulatan, Tracking Category untuk Cost Center, buat opsi tracking otomatis |

### 6.2 Webhook Xero → ERPNext

- Daftarkan Delivery URL di developer.xero.com → app → Webhooks, centang **Invoices** (dan Contacts), salin Webhook Key ke Xero Connection.
- Tiap POST diverifikasi: `x-xero-signature` = base64(HMAC-SHA256(body, Webhook Key)). Salah/kosong → **401**; benar → **200 body kosong** < 5 detik (syarat "Intent to receive").
- Satu Delivery URL untuk semua koneksi: tanda tangan dicocokkan ke key tiap koneksi, lalu event diarahkan menurut `tenantId`. Event tenant lain diabaikan.
- Event dicatat di **Xero Webhook Log**, diproses di antrean `short`: invoice/bill/credit note yang berasal dari ERPNext → status, sisa tagihan & pembayaran diperbarui (mis. dibayar lewat bank feed Xero → `PAID`); dokumen yang dibuat langsung di Xero cukup dihitung (masuk AR/AP dashboard); cache AR/AP dibersihkan.
- Saklar utama di Xero Settings mati → webhook tetap dijawab 200 tetapi diabaikan.
- Webhook bukan pengganti jadwal: *Tarik status AR/AP* terjadwal tetap jalan sebagai jaring pengaman (event Xero bisa terlambat atau hilang).

### 6.2b Pembayaran dicatat di (per Xero Connection)

Satu sistem saja yang mencatat pembayaran, agar invoice tidak terbayar dua kali.

| Pilihan | Alur |
|---|---|
| **ERPNext** (default) | Payment Entry dibuat di ERPNext → dikirim ke Xero sebagai Payment / Bank Transfer. Pembayaran yang dicatat di Xero hanya memperbarui status & sisa tagihan di ERPNext. |
| **Xero** | Pembayaran direkonsiliasi di Xero (bank feed). Webhook / tarik status menemukan invoice yang sisa tagihannya di ERPNext lebih besar daripada di Xero → Payment Entry ERPNext dibuat otomatis (Receive untuk SI, Pay untuk PI), dialokasikan ke invoice, di-submit (atau Draft bila "Submit otomatis" dimatikan). Payment Entry ERPNext tidak dikirim ke Xero. |

- Akun bank: akun bank Xero pada pembayaran dipetakan balik lewat Xero Account Map (kode Xero → akun Kas/Bank ERPNext); cadangan **Akun Kas/Bank ERPNext Cadangan**; tidak ada keduanya → error jelas di log, tidak ada PE.
- Anti-dobel: PaymentID Xero disimpan di field `xero_origin` Payment Entry; pembayaran yang dulu dikirim dari ERPNext (xero_refs) tidak diimpor balik; PE ber-`xero_origin` tidak pernah dikirim ke Xero walau mode dikembalikan ke ERPNext.
- Pindah dari ERPNext → Xero: pembayaran di Xero yang belum tercatat di ERPNext ikut diimpor pada tarik status berikutnya.
- Belum didukung (dicatat di log): pembayaran valuta asing, pembayaran atas credit note.

### 6.3 Xero Settings (Single — aturan sinkron untuk semua Company)

| Bagian | Isi |
|---|---|
| Umum | Saklar utama sinkron, daftar Xero Connection + tombol Tambah Koneksi |
| Jadwal | Sinkron otomatis (on/off), **Ekspresi cron** (mis. `*/30 * * * *`) + pratinjau 5 jadwal berikutnya, sinkron saat submit, terakhir jalan/hasil |
| Modul | Sales Invoice, Purchase Invoice, Payment Entry, Journal Entry (centang masing-masing), tanggal mulai sinkron, status invoice Xero, mode pajak, pakai akun default bila COA belum dipetakan, kirim cost center, cost center wajib dipetakan |
| Aksi | Tarik master Xero (COA, kontak), Peta COA otomatis, Tarik & peta cost center, Tarik status AR/AP, Sinkron sekarang |

## 7. Mapping

1. **Mapping COA** (halaman *Xero COA Mapping*)
   - Tabel akun ERPNext (leaf) per company, berdampingan dengan pilihan akun Xero (kode, nama, tipe).
   - Tombol **Saran otomatis** mencocokkan berdasarkan nomor akun = kode Xero, kemiripan nama (tanpa nomor & singkatan company), dan kecocokan tipe (Bank ↔ BANK, Income ↔ REVENUE, dst.). Setiap saran menampilkan skor keyakinan.
   - Ada filter: belum dipetakan / dipakai transaksi / semua.
   - Disimpan di DocType **Xero Account Map** (bisa diekspor/impor lewat Data Import).
2. **Mapping kontak**: otomatis, bisa dikoreksi di **Xero Contact Map**.
3. **Mapping per dokumen**: bagian "Xero" di SI/PI/PE/JE memuat Xero ID, nomor, status, terakhir sinkron, dan tombol *Sinkron ke Xero* / *Lihat di Xero*. Record lengkap ada di **Xero Sync Record**.

### 7.3 Cost Center → Tracking Category Xero

- Xero tidak punya "cost center"; padanannya **Tracking Category** (maks. 2 kategori aktif per organisasi, opsi tak terbatas). Konektor memakai satu kategori per organisasi — nama di tabel *Organisasi* kolom **Tracking Category untuk Cost Center** (default `Cost Center`).
- Setiap baris yang dikirim membawa `Tracking: [{"Name": "<kategori>", "Option": "<cost center>"}]`:
  - baris item invoice/bill/credit note → `cost_center` baris item (cadangan: cost center header);
  - baris pajak → `cost_center` baris pajak;
  - baris jurnal manual → `cost_center` baris akun JE.
  - Payment & Bank Transfer tidak punya tracking di Xero.
- Mapping disimpan di **Xero Cost Center Map** (Cost Center → *Xero Tracking Option*). Opsi Xero di-cache di **Xero Tracking Option**.
- Halaman *Xero COA Mapping* tab **Cost Center → Tracking**: pilih opsi per cost center, saran nama mirip, tombol **Buat opsi di Xero**.
- **Buat Opsi Tracking Otomatis** (per organisasi, default hidup): cost center yang belum ada → opsi baru dibuat di Xero (nama tanpa akhiran singkatan company), lalu dipetakan otomatis.
- **Cost Center Wajib Dipetakan** (Settings, default mati): hidup = dokumen *Error* bila cost center belum punya opsi; mati = baris dikirim tanpa tracking.
- **Kirim Cost Center sebagai Tracking Category** (Settings) mematikan seluruh fitur ini.
- Ubah mapping cost center → jalankan *Sinkron ulang* mode **Kirim yang berubah** agar objek Xero yang sama diperbarui.
- Laporan Xero (P&L by tracking) otomatis bisa difilter per cost center ERPNext.

## 8. Sinkron ulang (resync)

Dialog **Sinkron ulang** di dashboard:

- Company (wajib) dan rentang tanggal (posting date).
- Modul: Penjualan, Pembelian, Pembayaran, Jurnal (pilih satu atau lebih).
- **COA khusus** (opsional): hanya dokumen yang punya GL Entry di akun-akun itu.
- Mode:
  - *Hanya yang gagal/belum*;
  - *Paksa kirim ulang*, yaitu update objek Xero yang sudah ada.
- Dijalankan sebagai background job, hasilnya ada di **Xero Sync Log**: total, sukses, gagal, dilewati, beserta detail per dokumen.

## 9. Dashboard (halaman *Xero Dashboard*)

1. **Status**: koneksi dan org per company, badge Sandbox, sinkron terakhir, jadwal berikutnya. Tombol: Sinkron sekarang, Sinkron ulang, Tarik status, Settings, Mapping COA.
2. **Ringkasan sinkron per modul**: Synced / Pending / Error / Skipped, plus dokumen ERPNext yang belum punya record.
3. **Grafik** jumlah dokumen tersinkron per hari, 14 hari terakhir.
4. **AR / AP**: piutang & utang outstanding ERPNext vs AmountDue Xero per company, selisihnya, aging 0–30 / 31–60 / 61–90 / >90 hari dari Xero, dan 10 kontak teratas.
5. **Jurnal**: manual journal terbaru di Xero, baik dari ERPNext maupun yang dibuat langsung di Xero.
6. **Error**: daftar dokumen gagal dengan pesan Xero, tombol *Coba lagi* dan *Buka dokumen*.
7. **Log**: 20 proses sinkron terakhir.

## 10. Teknis

- **App Frappe** `xero_connect` (required: erpnext), repo terpisah.
- **Auth**: OAuth 2.0 *authorization code*.
  - Access token berlaku 30 menit dan di-refresh otomatis.
  - Refresh token berganti setiap refresh dan disimpan terenkripsi (Password field).
  - Endpoint: `login.xero.com/identity/connect/authorize`, `identity.xero.com/connect/token`, `api.xero.com/connections`.
- **Scopes**: bisa diubah di Settings. Defaultnya scope granular untuk app Xero baru (invoices, payments, manualjournals, contacts, settings, banktransactions, reports.read, offline_access).
  - Untuk app Xero lama, ganti ke `accounting.transactions`.
- **Batas API Xero**: 60 panggilan/menit, 5.000/hari per tenant, 5 bersamaan.
  - Klien menangani HTTP 429 dengan `Retry-After`.
  - Sinkron berjalan berurutan di queue `long`, dengan job id unik sehingga tidak dobel.
- **Cron**: scheduler Frappe tiap 5 menit memanggil `tasks.tick`. Sinkron dijalankan bila ekspresi cron di Settings sudah jatuh tempo sejak run terakhir (croniter).
  - Di server dengan scheduler mati (halosocia), sinkron otomatis tidak jalan. Pakai tombol manual atau aktifkan scheduler.
- **Sandbox**: `xero_connect/sandbox.py` meniru Xero API di dalam proses.
  - Endpoint: Organisation, Connections, Accounts, Contacts, Invoices, CreditNotes, Payments, BankTransfers, ManualJournals, TaxRates.
  - Validasi meniru Xero: kode akun harus aktif, akun sistem tidak boleh di baris/jurnal, jurnal harus seimbang, pembayaran ≤ AmountDue, pembayaran hanya ke invoice AUTHORISED, akun bayar harus BANK.
  - State disimpan di `sites/<site>/private/xero_sandbox.json`.
  - Isi awal: COA hotel/hospitality (pola COA RMI di Xero), kontak, serta invoice/bill/jurnal yang "dibuat langsung di Xero" untuk mengisi AR/AP dan jurnal.
- **Data dummy**: `bench --site <site> execute xero_connect.sandbox.setup_demo` menyalakan sandbox, menghubungkan org palsu per company, menarik COA, memetakan COA otomatis, membuat beberapa SI/PI/PE/JE demo bila belum ada, lalu menjalankan sinkron pertama.

## 11. Keamanan

- Client Secret dan token disimpan di field Password (terenkripsi) dan tidak pernah dikirim ke browser.
- Callback OAuth memakai parameter `state` acak yang dicek (CSRF).
- Hanya Xero Manager / System Manager yang bisa mengubah Settings, mapping, dan menjalankan sinkron ulang.

## 12. Rencana uji

1. Lokal (WSL, `erp.localhost`) dengan Sandbox.
   - Tes backend: SI, PI dengan PPh dipotong, retur → credit note, PE → payment, transfer, JE, JE ke akun AR ditolak, cancel → void, resync COA khusus, idempotensi, cron jatuh tempo.
   - Lalu cek UI di browser.
2. halosocia (sandbox) → deploy dan cek UI.
3. halosocia + **akun test Xero (Demo Company)**:
   - buat app di developer.xero.com;
   - isi Client ID/Secret, Redirect URI dari Settings;
   - Hubungkan, petakan tenant, tarik COA, mapping, lalu sinkron.

## 13. Fase berikutnya

- **Fase 2**:
  - Payment Entry dengan potongan (deduction lines → baris di Xero atau jurnal);
  - uang muka sebagai Bank Transaction / Prepayment;
  - Tracking Category dari Cost Center;
  - TaxType Xero per template pajak;
  - lampiran PDF invoice ke Xero.
- **Fase 3**: arah Xero → ERPNext (mengganti alat `MG GL XERO`): impor invoice/bill/jurnal yang dibuat di Xero, dengan mapping COA yang sama.
