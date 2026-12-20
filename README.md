# Prikitiw — Sionik AI Automation

Otomasi pengerjaan soal Sionik (`com.umkt.mobile_ujian_online` / Web) melalui ADB (USB atau Wireless via Tailscale) dengan dukungan Pilihan Ganda & Essay.

## Fitur Otomatis (Zero-Config)
Saat dijalankan langsung (`./mulai.sh`, `mulai.bat`, atau `python3 sionik-automation.py`), semua fitur langsung aktif otomatis tanpa menu pilihan:
- **Mode Standby (`--watch`):** Memantau layar HP secara lokal (**0 token saat menunggu**) dan otomatis mengerjakan begitu soal muncul.
- **Mode Hemat Token (`--hemat`):** Membaca teks soal langsung dari UIAutomator, otomatis fallback ke Vision AI hanya jika soal bergambar.
- **Auto-Scroll & Stop-on-Submit:** Scroll otomatis jika tombol Next belum terlihat dan berhenti sebelum tombol Submit untuk review manual.
- **Multi-AI Provider:** Mendukung Gemini, Claude, Groq, dan OpenAI.

## Setup Cepat
1. Install dependensi:
   ```bash
   pip install -r requirements.txt
   ```
2. Salin `.env.example` menjadi `.env` lalu isi API key Anda (`GEMINI_API_KEYS` / `ANTHROPIC_API_KEY`) dan opsional `ADB_TARGET`.
3. Jalankan:
   - Linux/Mac: `./mulai.sh`
   - Windows: klik 2x `mulai.bat`
