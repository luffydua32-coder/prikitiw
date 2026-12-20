# Modul Rangkuman Kriptografi Terapan: Sprint I sampai Week 15

Disusun untuk: Lufi Tri Arif Sudarma (2311102441049)
Cakupan: Sprint I–III (enkripsi AEAD, key management, client-side), Tugas 12 (red team), Tugas 13 (hardening), Tugas 14 (PQC, FHE, SMPC, ZKP), Tugas 15 (dokumentasi dan studi kasus berbasis bukti).

Semua contoh memakai **data sintetis**. Tidak ada klaim "100% aman". Ringkasan ini mengikuti materi dan hasil yang benar-benar dijalankan selama pengerjaan tugas; hal yang belum diuji ditandai jelas.

---

## 0. Peta Besar: satu cerita, tujuh tahap

| Tahap | Pertanyaan inti | Alat/bukti utama |
|---|---|---|
| Sprint I | Bagaimana menyimpan data agar tidak terbaca dan tidak bisa diubah diam-diam? | AES-256-GCM, AAD, uji mutasi (`InvalidTag`) |
| Sprint II | Bagaimana mengelola kunci agar bisa dirotasi, dicabut, dipulihkan? | DEK/KEK, envelope, AES key wrap, rewrap, audit |
| Sprint III | Apa yang dijamin dan tidak dijamin enkripsi di browser? | Web Crypto, non-exportable key, CSP, XSS |
| Tugas 12 | Apakah klaim keamanan benar-benar bertahan saat diserang? | Red team: nonce reuse, replay, kontrol negatif |
| Tugas 13 | Bagaimana memperbaiki temuan dan memperketat jalur input? | Hardening berlapis (`vault13.py`) |
| Tugas 14 | Apa teknologi kriptografi mutakhir dan batasnya? | ML-KEM, Paillier, secret sharing, Schnorr (toy) |
| Tugas 15 | Bagaimana mempertahankan keputusan dengan artefak yang bisa ditinjau? | Matriks klaim, manifest, tanda tangan Ed25519, runbook |

Benang merahnya: **setiap klaim harus punya bukti, setiap bukti punya batas, dan setiap angka punya satuan.**

---

## 1. Sprint I: Enkripsi Data dengan AEAD

### 1.1 Konsep
- **AEAD** (Authenticated Encryption with Associated Data) memberi **kerahasiaan + integritas + keaslian** sekaligus. Enkripsi tanpa autentikasi (mis. AES-CBC tanpa MAC) tidak mendeteksi perubahan ciphertext.
- **AES-256-GCM** (PyCA `AESGCM`):
  - key 32 byte, **nonce 12 byte** (harus unik per key), **tag 16 byte** (ikut di akhir ciphertext).
  - Panjang ciphertext = panjang plaintext + 16.
  - **AAD**: data konteks yang tidak dienkripsi tetapi diikat ke tag (mis. `owner`, `record_id`). Mengubah AAD membuat dekripsi gagal.
- **Base64 hanya pengodean**, bukan enkripsi.

### 1.2 Format envelope sederhana
```json
{"v": 1, "alg": "A256GCM", "nonce": "<b64 12 B>", "ciphertext": "<b64 ct+tag>"}
```
`v` dan `alg` memungkinkan versi/algoritma ditolak bila tidak dikenal.

### 1.3 Uji yang dilakukan (jalur gagal wajib, bukan hanya round-trip)
| Uji | Expected |
|---|---|
| U1 satu bit ciphertext diubah | `InvalidTag`, tidak ada plaintext keluar |
| U2 key berbeda | `InvalidTag` |
| U3 AAD/record_id berbeda | `InvalidTag` (ciphertext terikat ke konteks) |
| U4 enkripsi ulang pesan sama | nonce dan ciphertext berbeda, plaintext sama |

### 1.4 Pelajaran penting
- **Keberhasilan dekripsi ≠ pengguna berhak membaca.** Autentikasi data tidak menggantikan kontrol akses (ACL).
- **Threat model**: data at rest (pencurian disk/database) dicakup; kompromi backend aktif dan kompromi browser **tidak** dicakup oleh Sprint I.
- Satu uji sukses tidak cukup: uji jalur **gagal** membuktikan sistem menolak dengan benar.

---

## 2. Sprint II: Key Management

### 2.1 Envelope encryption
- **DEK** (Data Encryption Key): kunci per rekaman, mengenkripsi data.
- **KEK** (Key Encryption Key): membungkus (wrap) DEK. Disimpan terpisah dari data.
- **AES Key Wrap (RFC 3394)**: DEK 32 B menjadi wrapped DEK **40 B** (tambahan 8 byte pemeriksa integritas). Unwrap dengan KEK yang salah gagal (`InvalidUnwrap`).

### 2.2 Operasi dan akibatnya
| Operasi | Yang berubah | Yang tidak berubah | Catatan |
|---|---|---|---|
| **Rewrap** (ganti KEK) | wrapped DEK, key ID | **ciphertext data** | Murah, tapi tidak mencabut DEK yang sudah bocor |
| **Rotasi DEK** (re-encrypt) | DEK, nonce, ciphertext | — | Diperlukan bila DEK dianggap bocor; salinan lama tetap terbaca oleh DEK lama |
| **Pembaruan atomik** | — | record lama bila gagal sebelum commit | Jangan sampai record setengah diubah |

### 2.3 Kontrol operasional
- **Key ID/versi** ikut di envelope (`kek-v1`, `kek-v2`) agar penerima tahu KEK mana yang dipakai. ID tak dikenal → `UnknownKeyId`.
- **Hak minimum**: peran tanpa izin unwrap ditolak (`PermissionError`). **Audit** mencatat siapa, operasi, key ID, record, hasil, **tanpa key/DEK/payload**.
- **Kehilangan key**: rekaman yang masih memakai KEK lama menjadi tak terbaca (`UnknownKeyId`) sampai KEK dipulihkan dari **salinan terpisah**.

### 2.4 Tes negatif Sprint II
| Uji | Expected |
|---|---|
| N1 KEK baru membuka pembungkus lama | `InvalidUnwrap` |
| N2 envelope lama, hanya ID baru diizinkan | `UnknownKeyId` |
| N3 unwrap sukses, ciphertext diubah | `InvalidTag` |

Ketiganya gagal di **lapisan berbeda** (unwrap, kebijakan key ID, AEAD); membedakan lapisan membuat diagnosis jelas.

---

## 3. Sprint III: Keamanan Client-Side (Browser)

### 3.1 Web Crypto
- `crypto.subtle.generateKey({name:"AES-GCM", length:256}, **false**, ["encrypt","decrypt"])`
  - `extractable: false` → `exportKey("raw", key)` ditolak (`InvalidAccessError`).
  - `usages` dibatasi; key dengan usages hanya `encrypt` tidak bisa `decrypt` (`InvalidAccessError`).
- Kegagalan dekripsi di browser muncul sebagai `OperationError` (ciphertext/AAD/key salah).
- Hanya berjalan di **secure context** (`https` atau `http://127.0.0.1`).

### 3.2 Yang dijamin vs tidak dijamin
| Ancaman | Dijamin | Tidak dijamin |
|---|---|---|
| Pembacaan byte key | `exportKey` ditolak | Bukan TPM/HSM, bukan perisai terhadap proses yang dikompromikan |
| Pemakaian key oleh script | — | **Script di origin yang sama tetap bisa memanggil `decrypt`** |
| XSS | `textContent` mengurangi DOM XSS | Non-exportable **tidak menyembuhkan XSS** |
| Script pihak ketiga | Demo tidak memuat satu pun | Skrip CDN/analytics di origin yang sama menjadi pihak tepercaya |
| Replay | — | AEAD tidak mencegah replay paket valid |

### 3.3 Kontrol pendukung
- **CSP ketat** (`default-src 'none'; script-src 'self'; base-uri 'none'; form-action 'none'`), tanpa script inline; `default-src 'none'` juga memblokir `fetch`/XHR/WebSocket.
- Output lewat **`textContent`**, bukan `innerHTML` (sink HTML mem-parsing payload menjadi elemen; diuji pada `<template>` inert).
- Disarankan di produksi: header CSP dari server, **Trusted Types**, SRI, audit dependensi.
- Paket publik tidak boleh memuat key, plaintext, DEK, KEK, sandi, token (diperiksa dengan daftar kata terlarang).

---

## 4. Tugas 12: Red Team Vault Lokal

### 4.1 Prinsip
Yang diuji adalah **klaim aplikasi**, bukan algoritma AES. Hipotesis harus bisa salah dan punya hasil yang menggugurkannya.

### 4.2 Hipotesis dan hasil
| H | Klaim | Hasil |
|---|---|---|
| H1 | Mengubah isi/tag/key/AAD/nonce atau memotong payload → `InvalidTag` | 9 penolakan `PASS` (fail-closed benar) |
| H2 | **Nonce reuse** membocorkan relasi `m1 XOR m2` tanpa kunci | TERBUKTI |
| H3 | **Replay**: paket valid yang sama diterima dua kali | TERBUKTI (AEAD stateless) |

### 4.3 Pelajaran penting
- **Nonce reuse** pada mode stream (GCM/CTR): `c1 XOR c2 = m1 XOR m2`; kerahasiaan rusak walau tag tiap paket tetap valid.
- **Replay bukan cacat AES-GCM**, melainkan batas mekanisme: perlu *freshness* di lapisan aplikasi (seq/ID di AAD + state penerima).
- **Penolakan benar ≠ serangan berhasil.** Melaporkan penolakan `InvalidTag` sebagai "serangan berhasil" adalah salah baca.
- **Jenis exception menentukan makna.** `TypeError` (mis. AAD `str` tanpa `b""`), `ValueError`, `NameError` terjadi **sebelum** autentikasi dan bukan bukti apa pun.
- **Kontrol negatif untuk alat uji** (`kontrol_helper.py`): helper yang menelan semua exception (`except Exception: pass`) menghasilkan **PASS palsu**; helper ketat (`must_reject` hanya menangkap `InvalidTag`) memunculkan bug sebagai bug.
- Pemisahan lapisan kegagalan: format/parsing → autentikasi kriptografis → policy/protokol aplikasi.
- Tiga posisi sampel mutasi (awal, tengah, akhir tag) adalah **sampel, bukan fuzzing menyeluruh**; gunakan `lambda candidate=bytes(candidate)` untuk menghindari late binding di loop.

---

## 5. Tugas 13: Hardening

### 5.1 Perbaikan dari temuan Tugas 12
- **Nonce dibangkitkan di dalam fungsi enkripsi** (`seal()` memanggil `os.urandom(12)`), bukan parameter dari luar → menutup nonce reuse akibat caller.
- Replay ditangani dengan state penerima.

### 5.2 Urutan pertahanan satu arah (`vault13.py`)
1. Tipe input + **batas ukuran** (byte UTF-8) sebelum parsing.
2. **JSON tanpa field duplikat** (`object_pairs_hook`; `json.loads` biasa diam-diam memakai nilai terakhir).
3. **Skema tertutup** (set field persis) + **tipe eksak** (`type(v) is int`, karena `bool` subclass `int`) + allowlist algoritma (tolak downgrade).
4. **Base64 ketat** (`validate=True`) + panjang byte (nonce 12; ciphertext 16…64 KiB+16).
5. **Autentikasi AEAD**.
6. **Aturan aplikasi** (anti-replay).
7. Rilis plaintext.

### 5.3 Prinsip
- **Respons publik seragam**: `public_open` menangkap daftar eksplisit `(ValueError, TypeError, InvalidTag)` dan mengembalikan satu bentuk `{"ok": False}`; jalur internal membiarkan exception naik agar terlihat di log.
- **Anti-replay**: autentikasi **dulu**, baru periksa dan tandai state (`seen.add` hanya setelah tag valid) → pesan palsu tidak menghabiskan state.
- **Batas**: `seen` hanya satu proses, tidak durable, tanpa TTL, tidak aman dari race; seragam respons ≠ bukti waktu konstan.
- Kontrak: baseline `PASS` harus tetap lulus setelah perbaikan; jangan melonggarkan jenis exception agar tes lulus.

### 5.4 Hasil baku `week13.py`
Tiga baris `PASS` (input format/downgrade ditolak; format valid tag salah tetap ditolak; input palsu tidak menghabiskan state dan replay valid ditolak) + satu baris benchmark (median ns per ukuran).

---

## 6. Tugas 14: PQC, FHE, SMPC, ZKP

### 6.1 Post-Quantum Cryptography (ML-KEM-768, FIPS 203)
- **KEM** menghasilkan *shared secret* lewat enkapsulasi/dekapsulasi, **bukan** enkripsi pesan langsung. Secret diturunkan (HKDF) menjadi key sesi AEAD.
- Ukuran ML-KEM-768 (FIPS 203): public key 1184 B, ciphertext 1088 B, shared secret 32 B; kategori keamanan NIST 3.
- **Implicit rejection**: ciphertext KEM yang dimutasi tidak melempar error; menghasilkan secret berbeda, sehingga penolakan baru terlihat di **lapisan AEAD** (`InvalidTag`).
- **KEM tidak mengautentikasi public key.** Penyerang yang menyisipkan public key miliknya memperoleh secret pengirim (`True`) sementara penerima sah tidak (`False`). Perlu *key discovery/pinning/tanda tangan*.
- Hybrid (klasik + PQC) adalah praktik transisi (RFC 9954; draft-ietf-tls-ecdhe-mlkem). Tanda tangan PQC (FIPS 204/205) tidak diuji di sini.
- **Harvest now, decrypt later**: data yang harus rahasia jangka panjang menjadi alasan migrasi lebih awal.

### 6.2 FHE / PHE (toy Paillier)
- **PHE aditif**: `Dec(Enc(a)·Enc(b) mod n²) = a + b mod n`.
- **Wrap-around**: 300+300 pada modulus 323 → 277 (=600 mod 323). Hasil homomorfik berlaku **modulo n**.
- Perkalian ciphertext **bukan** perkalian plaintext.
- Parameter toy kecil → tidak aman; FHE produksi punya overhead besar dan standar keamanan sendiri (HomomorphicEncryption.org). Tidak dibenchmark di sini.

### 6.3 SMPC (secret sharing aditif)
- Input dipecah menjadi share acak yang berjumlah ke nilai asli (mod bidang); agregat bisa dihitung tanpa memperlihatkan input individu.
- **Kebocoran dari keluaran**: peserta mengetahui inputnya sendiri → bisa menghitung sisa (`total − input sendiri`) = jumlah input lain. **Pada kelompok dua orang, agregat membuka input lawan sepenuhnya.**
- Simulasi satu proses tidak membuktikan keamanan protokol terdistribusi (jaringan, adversary aktif).

### 6.4 ZKP (Schnorr interaktif toy)
- Tiga langkah: **commit → challenge → response**; verifikasi `g^s = R · y^c`.
- **Urutan wajib**: bila challenge diketahui **sebelum** commit, transcript palsu lolos tanpa witness (simulability).
- Grup berorde kecil → *discrete log* dicari brute-force seketika (toy tidak aman).
- SNARK vs STARK dibandingkan hanya **secara konseptual** (trusted setup, ukuran bukti, asumsi); tidak ada benchmark. Groth16 tidak dijalankan.

---

## 7. Tugas 15: Dokumentasi dan Studi Kasus Berbasis Bukti

### 7.1 Prinsip dokumentasi
- **Klaim ↔ bukti ↔ batas ↔ satuan.** Setiap klaim ditautkan ke artefak, hasil expected/actual, dan batasnya.
- Label status yang jujur: **teruji / didukung literatur / asumsi / belum diuji**; hasil yang tidak dijalankan ulang ditandai **BUKTI-LAMA** atau "belum diuji", **bukan PASS**.
- Jangan memakai hasil eksperimen berbeda untuk membuktikan klaim yang tidak diuji.
- Laporan bukan kumpulan screenshot; kode penting disajikan sebagai teks dan screenshot hanya melengkapi.

### 7.2 Matriks klaim (lima+ klaim dari sprint berbeda)
| ID | Sprint | Klaim | Bukti |
|---|---|---|---|
| K1 | II | Rewrap mempertahankan ciphertext; KEK baru tidak membuka pembungkus lama | `vault_sprint2.py` |
| K2 | III | Key non-exportable: `exportKey` ditolak | Run browser (BUKTI-LAMA) |
| K3 | 12 | Nonce reuse bocor; helper longgar PASS palsu | `week12.py`, `kontrol_helper.py` |
| K4 | 13 | Input buruk ditolak seragam; replay ditolak | `week13.py` |
| K5 | 14 | ML-KEM: mutasi ditolak di AEAD; KEM tak mengautentikasi public key | `week14.py` |
| K6 | 15 | Mutasi manifest/berkas terdeteksi | `week15.py` |

### 7.3 Manifest, tanda tangan, verifikasi
- **Manifest** = daftar **eksplisit** berkas: nama, ukuran byte, **SHA-256**, versi lingkungan, `schema`, `scope`. Tidak memuat dirinya sendiri; bukan hasil `glob`.
- **JSON kanonik**: `json.dumps(sort_keys=True, separators=(",",":"))`.
- **Ed25519**: public key mentah 32 B, signature 64 B. `verify()` mengembalikan `None` atau melempar `InvalidSignature` — **jangan** dipakai sebagai boolean.
- Tanda tangani **byte berkas manifest**; verifikator memverifikasi **byte asli**, bukan serialisasi ulang.
- **Urutan verifikasi**: signature atas byte asli → baru `json.loads` → **allowlist nama** (tolak `../`, path absolut) → cek ukuran → cek SHA-256.
- **Mutasi (di memori)**: manifest + `b" "` → `InvalidSignature`; `results.json` + `b"\n"` → sidik berubah; nama `../scope.md` pada manifest bertanda tangan sah → ditolak allowlist; tanda tangan key lain → ditolak.
- **Private key tidak dikumpulkan dan tidak ditulis ke berkas**; dibuat per sesi di memori.

### 7.4 Sumber kepercayaan dan batas tanda tangan
- Signature hanya membuktikan: **pemegang private key yang berpasangan dengan public key ini menandatangani byte tersebut.** Identitas pemegang key tidak terbukti.
- Kepercayaan datang dari **fingerprint (SHA-256 public key) yang diumumkan lewat kanal terpisah**. Public key yang ikut dalam paket yang sama tidak cukup (penyerang bisa mengganti manifest + key + signature sekaligus).
- Signature/hash **tidak membuktikan kebenaran ilmiah** isi laporan; hanya integritas byte sejak penandatanganan.
- Hash = deteksi perubahan, **bukan enkripsi**.

### 7.5 Ukuran vs bit security vs kategori (jangan dicampur)
| Objek | Ukuran | Tingkat keamanan (sumber) |
|---|---|---|
| Key AES-256 | 32 B | 256 bit klasik (NIST SP 800-57 Rev.5) |
| Ed25519 public key / signature | 32 B / 64 B | ≈128 bit klasik; **bukan pasca-kuantum** |
| Fingerprint SHA-256 | 32 B = 64 hex | collision ≈128 bit; "64 hex" bukan "64 bit" |
| ML-KEM-768 | pk 1184 / ct 1088 / ss 32 | Kategori NIST 3 (FIPS 203); label parameter, bukan jaminan mutlak |

Panjang signature tidak menunjukkan bit security. Angka byte diukur oleh skrip; bit security dan kategori **dikutip dari sumber**.

### 7.6 Runbook, reset, kehilangan key
- **Runbook dari lingkungan bersih**: folder baru → `python3 -m venv .venv` → `. .venv/bin/activate` → `pip install cryptography==50.0.2` → `python3 week15.py | tee results-week15.txt` → `python3 week15.py verify <fingerprint>`.
- **Reset**: `cd <folder> && rm -rf audit-artifacts evidence artefak/__pycache__` (**selalu sambung dengan `&&`**; `mkdir(exist_ok=True)` tidak membersihkan isi).
- **Kehilangan key tanda tangan**: paket lama tetap bisa diverifikasi dengan public key tepercaya; untuk paket baru buat key baru, tandatangani ulang, umumkan fingerprint **baru** dan catat sebagai versi baru. Bila `manifest.sig`/public key hilang → nyatakan **tidak dapat diverifikasi**.
- **Uji oleh rekan**: bila tidak ada, nyatakan **self-test dengan jujur** dan tanpa klaim bahwa ambiguitas sudah tersaring.

### 7.7 Keputusan desain, alternatif ditolak, temuan terbuka
- Setiap keputusan punya **alternatif yang DITOLAK beserta alasannya** (contoh: HMAC bersama ditolak karena verifikator bisa memalsukan; `glob` seluruh folder ditolak karena tak membatasi scope; menyimpan private key di berkas lab ditolak karena melanggar aturan pengumpulan).
- **Temuan terbuka terpenting**: public key tidak terikat identitas selama fingerprint tidak sampai lewat kanal tepercaya.
- **Bukti tambahan sebelum produksi**: distribusi/pinning key, HSM/KMS, review independen, uji lintas OS/versi, anti-replay durable dan uji konkurensi.
- **Kesiapan**: prototipe lab; **tidak ada klaim sertifikasi** (FIPS 140, Common Criteria).

### 7.8 Aturan pengumpulan yang dipegang
- PDF maks 10 MB; memuat tujuan/threat model, versi lingkungan, langkah reproduksi, kode penting sebagai teks, hasil aktual, interpretasi, keterbatasan, sumber primer.
- Data sintetis; **jangan** nama/NIM sebagai key; jangan tampilkan DEK/KEK/private key/token/sandi (cukup ukuran/status tes dan metadata publik).
- Laporkan **kegagalan yang benar-benar terjadi** beserta diagnosis; hasil yang belum dijalankan ditandai "belum diuji".
- Penilaian: konsep/threat model 20%, implementasi/reproduksi 20%, bukti pengujian 20%, analisis batas/perbaikan 20%, pelaporan/sumber 20%.

---

## 8. Ringkasan Pelajaran Lintas Tahap

1. **Uji jalur gagal dengan jenis error yang tepat.** `except Exception` membuat PASS palsu.
2. **AEAD ≠ kontrol akses ≠ anti-replay.** Tiga masalah berbeda, tiga lapisan berbeda.
3. **Nonce harus dibangkitkan di dalam fungsi enkripsi**, tidak diterima dari caller.
4. **Rewrap murah tapi tidak mencabut DEK bocor; rotasi DEK mencabut untuk data baru, bukan salinan lama.**
5. **Non-exportable bukan perisai XSS.**
6. **Autentikasi dulu, baru ubah state.**
7. **KEM menghasilkan secret, bukan mengautentikasi pihak.** Public key perlu dipercaya lewat kanal terpisah.
8. **Hasil homomorfik/SMPC bisa membocorkan lewat keluarannya sendiri** (kelompok kecil, wrap-around).
9. **Hash bukan enkripsi; signature bukan bukti kebenaran isi.**
10. **Ukuran byte ≠ bit security ≠ kategori PQC.**
11. **Bedakan: teruji / didukung literatur / asumsi / belum diuji.** Dan jangan pernah menulis "100% aman".

## 9. Kesalahan Praktik yang Pernah Terjadi (pelajaran operasional)
- Menjalankan perintah di folder yang salah (`can't open file ...`): selalu `pwd && ls` sebelum menjalankan skrip.
- Zip belum diekstrak / venv belum diaktifkan.
- Angka benchmark di teks laporan tidak cocok dengan screenshot → samakan dengan bukti.
- `grep --include=*.py` tanpa kutip di **zsh** → `no matches found`; gunakan `'--include=*.py'` dan `--exclude-dir=.venv`.
- `cd ... ; rm -rf ...` tanpa `&&` → `rm` tetap jalan di folder yang salah. Sambung dengan `&&`.
- Fingerprint berbeda tiap run karena key tanda tangan dibuat baru; gambar, tabel, dan perintah `verify` harus berasal dari run yang sama.

## 10. Sumber Rujukan
- PyCA cryptography: AEAD (AESGCM), Ed25519, ML-KEM/HKDF — https://cryptography.io/
- RFC 8032 (EdDSA), RFC 3394 (AES Key Wrap), RFC 9954 (Hybrid key exchange TLS 1.3)
- NIST SP 800-57 Part 1 Rev. 5 (Key Management); NIST SP 800-38D (GCM); FIPS 203 (ML-KEM); NIST PQC Selected Algorithms
- OWASP Cryptographic Storage Cheat Sheet
- Boneh & Shoup, *A Graduate Course in Applied Cryptography* — https://toc.cryptobook.us/
- HomomorphicEncryption.org (HE Security Standard); Groth 2016 (ePrint 2016/260); MP-SPDZ
- MDN: SubtleCrypto.generateKey, CryptoKey.extractable, Content Security Policy

> Catatan: modul ini merangkum materi dan hasil kerja selama pengerjaan tugas. Untuk rincian slide dosen yang tidak dibahas di sini (mis. materi minggu 1–8), rujuk modul resmi mata kuliah.
