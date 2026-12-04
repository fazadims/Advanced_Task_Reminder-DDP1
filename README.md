# Advanced Task Reminder (ATR) — Proyek Kelompok DDP1

Aplikasi web Django untuk membantu mahasiswa Fasilkom UI mengelola BRP, menyinkronkan kalender akademik, memecah tugas menjadi checkpoint terukur, menjaga fokus dengan Pomodoro Studio, menerima pengingat pintar, serta memantau beban kerja & rekomendasi jadwal belajar.

## Modul & Pembagian Tim

1. **BRP, Bobot Penilaian & Sinkronisasi Eksternal (`brp/`, `core/`) — Izzan Raihan**
   - Manajemen Mata Kuliah & Komponen Penilaian BRP (`Course`, `GradingComponent`) + validasi total bobot 100%.
   - Auto-ekstrak komponen bobot dari PDF / teks BRP (`pypdf`), preset Fasilkom Semester 1, serta export/import JSON.
   - Sinkronisasi kalender SCELE / EMAS2 (`.ics`) dengan pemetaan otomatis ke komponen BRP.
   - Google Calendar Two-Way Sync (OAuth 2.0 + `syncToken`).
2. **Manajemen Tugas, Checkpoint, AI, Focus Studio & Pengingat Pintar (`tasks/`, `templates/`, `static/`) — Christbinea Pasman**
   - CRUD Tugas dengan skala kesulitan 1–5 yang jelas, preset durasi/bobot/tenggat, Quick Add Course, dan mesin prioritas 0–100.
   - Checkpoint otomatis (aturan fase) & Saran Sub-tugas AI (Gemini + fallback template), inline edit HTMX, dan Riwayat + perbandingan estimasi vs aktual.
   - Focus Studio (cincin progres SVG, Pomodoro 25/5 & Deep Work 50/10, timer istirahat, pintasan `Space`/`R`).
   - Pengingat bertingkat (L1 H-3 hari, L2 H-1 hari, L3 H-3 jam / Anti-Tunda), AI Coaching, Ringkasan Harian, Toast & Web Notifications, serta Bot Telegram.
3. **Analitik Prioritas, Crunch Week & Rekomendasi Slot Belajar (`analytics/`) — Faza**
   - Dashboard **Fokus Hari Ini** (`/`): peringkat tugas, peringatan minggu padat (*crunch week*), daftar checkpoint hari ini, dan grafik beban kerja 14 hari (Chart.js).
   - Mesin estimasi jam (`analytics/services.py`) dengan rumus prioritas analitik `0.4*bobot + 0.2*(2*jam) + 0.4*(40/hari_tersisa)`.
   - Rekomendasi slot waktu belajar otomatis berdasarkan jadwal sibuk (`WeeklyClassBlock` atau contoh jadwal kuliah).

## Cara Menjalankan Lokal

```bash
# 1. Aktifkan virtual environment
# macOS / Linux:
python3 -m venv .venv && source .venv/bin/activate
# Windows PowerShell:
# python -m venv .venv; .\.venv\Scripts\Activate.ps1

# 2. Instal dependensi
pip install -r requirements.txt

# 3. (Opsional) Salin .env.example menjadi .env untuk kunci Gemini, Telegram, & Google Calendar
cp .env.example .env

# 4. Jalankan migrasi & muat data demo (akun demo / DemoDDP123!)
python manage.py migrate
python manage.py seed_demo

# 5. Jalankan server pengembangan
python manage.py runserver
```

### Konfigurasi Google Calendar OAuth 2.0 (Opsional)

Jika `GOOGLE_CLIENT_ID` dan `GOOGLE_CLIENT_SECRET` belum diisi di `.env`, halaman `/brp/` otomatis menyediakan **Mode Demo Google Calendar** agar sinkronisasi dua arah tetap bisa dicoba tanpa error. Untuk memakai akun Google Calendar asli:

1. Aktifkan **Google Calendar API** di Google Cloud Console dan buat kredensial **OAuth 2.0 Client ID (Web application)**.
2. Tambahkan *Authorized redirect URI*: `http://127.0.0.1:8000/integrations/gcal/callback/`.
3. Isi variabel berikut di `.env` lalu restart `runserver`:
   ```env
   GOOGLE_CLIENT_ID=...
   GOOGLE_CLIENT_SECRET=...
   GOOGLE_REDIRECT_URI=http://127.0.0.1:8000/integrations/gcal/callback/
   ```

## Pengujian Otomatis

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test -v 1
```
