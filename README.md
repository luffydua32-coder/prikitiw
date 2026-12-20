# Prikitiw — Sionik AI Automation

Otomasi pengerjaan soal Sionik (`com.umkt.mobile_ujian_online` / Web) melalui ADB (USB atau Wireless via Tailscale) dengan dukungan Pilihan Ganda & Essay.

## Fitur
- **Menu Cepat 2 Pengguna (`--menu` / `mulai.sh` / `mulai.bat`):** Simpan profil IP:Port HP masing-masing dengan auto-connect Wireless ADB.
- **Mode Hemat Token (`--hemat`):** Membaca teks soal langsung dari UIAutomator (0 token gambar), otomatis fallback ke Vision AI hanya jika soal bergambar.
- **Mode Standby (`--watch`):** Memantau layar HP secara lokal (0 token saat menunggu) dan otomatis mengerjakan saat soal muncul.
- **Multi-AI Provider:** Mendukung Gemini, Claude, Groq, dan OpenAI.

## Setup Cepat
1. Install dependensi:
   ```bash
   pip install -r requirements.txt
   ```
2. Salin `.env.example` menjadi `.env` lalu isi API key Anda (`GEMINI_API_KEYS` / `ANTHROPIC_API_KEY`).
3. Jalankan:
   - Linux/Mac: `./mulai.sh`
   - Windows: klik 2x `mulai.bat`
