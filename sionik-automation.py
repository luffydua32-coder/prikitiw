#!/usr/bin/env python3
"""
Sionik AI Automation - Otomatis mengerjakan soal di Aplikasi maupun Website.
Menggunakan Vision AI (adaptif layout App/Web) + UIAutomator + OCR + ADB.
"""

import argparse
import base64
import hashlib
import json
import os
import random
import re
import shlex
import subprocess
import sys
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

try:
    from PIL import Image, ImageEnhance, ImageOps
except ImportError:
    Image = None  # type: ignore[assignment]
    ImageEnhance = None  # type: ignore[assignment]
    ImageOps = None  # type: ignore[assignment]

try:
    import pytesseract
except ImportError:
    pytesseract = None  # type: ignore[assignment]

# ============= KONSTANTA & REFERENSI =============
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SCREENSHOT_PATH = BASE_DIR / "screenshot.png"
DEFAULT_DEVICE_ID = "GI65FIX8PFQC4H4D"

PACKAGE_MOCKUP = "com.sionik.sionik_mock"
PACKAGE_ASLI = "com.umkt.mobile_ujian_online"

# Resolusi referensi untuk fallback aplikasi Sionik: 720x1600
REF_WIDTH, REF_HEIGHT = 720, 1600
REF_ANSWER_POSITIONS: Dict[str, Tuple[int, int]] = {
    "A": (360, 430),
    "B": (360, 520),
    "C": (360, 700),
    "D": (360, 880),
}
REF_NEXT_BUTTON: Tuple[int, int] = (360, 1500)

VALID_ANSWERS = ("A", "B", "C", "D")
NEXT_KEYWORDS = ("next", "lanjut", "berikutnya", "selanjutnya")
SUBMIT_KEYWORDS = ("submit", "kirim", "selesai", "finish", "kumpul")
FINISH_KEYWORDS = ("hasil ujian", "nilai akhir", "skor anda", "ujian selesai", "selesai ujian", "quiz completed")

VISION_PROMPT = """Lihat screenshot halaman soal ini (bisa berupa aplikasi atau website).
Tugasmu:
1. Tentukan apakah ini sudah halaman hasil/selesai (is_finished: true/false).
2. Tentukan jenis soal: "mcq" (pilihan ganda A/B/C/D) atau "essay" (isian/uraian dengan kotak teks).
3. Jika "mcq":
   - Pilih jawaban paling benar: "A", "B", "C", atau "D" (hitung urutan dari atas ke bawah jika opsi berupa radio button/kotak tanpa huruf).
   - Berikan titik tengah opsi jawaban dalam koordinat ternormalisasi [x, y] skala 0-1000.
4. Jika "essay":
   - Tulis jawaban singkat, jelas, dan tepat dalam 1-3 kalimat polos (tanpa newline/markdown) pada field "answer".
   - Berikan titik tengah kotak input jawaban pada "answer_xy" dalam koordinat [x, y] skala 0-1000.
5. Berikan titik tengah tombol Next/Lanjut/Submit pada "next_xy" dalam koordinat [x, y] skala 0-1000, atau null jika tidak terlihat.

Balas HANYA dengan JSON valid tanpa markdown.
Contoh jika pilihan ganda:
{"question_type": "mcq", "answer": "B", "answer_xy": [500, 450], "next_xy": [500, 920], "is_finished": false}
Contoh jika essay/uraian:
{"question_type": "essay", "answer": "Jawaban singkat dan jelas.", "answer_xy": [500, 450], "next_xy": [500, 920], "is_finished": false}"""


# ============= ENV & UTILITAS =============
def load_dotenv_file(env_path: Optional[Path] = None) -> None:
    """Muat variabel dari file .env jika ada (tanpa dependency tambahan)."""
    candidates = [env_path] if env_path else [Path.cwd() / ".env", BASE_DIR / ".env"]
    for path in candidates:
        if not path or not path.is_file():
            continue
        for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


def scale_point(point: Tuple[int, int], screen_size: Tuple[int, int]) -> Tuple[int, int]:
    """Skalakan koordinat referensi (720x1600) ke resolusi layar aktual."""
    w, h = screen_size
    return (int(point[0] * w / REF_WIDTH), int(point[1] * h / REF_HEIGHT))


def norm_to_pixel(xy: Any, screen_size: Tuple[int, int]) -> Optional[Tuple[int, int]]:
    """Konversi koordinat ternormalisasi [0..1000, 0..1000] ke piksel layar."""
    if not isinstance(xy, (list, tuple)) or len(xy) != 2:
        return None
    try:
        nx, ny = float(xy[0]), float(xy[1])
    except (TypeError, ValueError):
        return None
    if not (0 <= nx <= 1000 and 0 <= ny <= 1000):
        return None
    w, h = screen_size
    return (int(nx * w / 1000), int(ny * h / 1000))


def file_md5(path: Path) -> str:
    """Hitung MD5 file untuk mendeteksi apakah layar berubah."""
    return hashlib.md5(path.read_bytes()).hexdigest()


# ============= FUNGSI ADB =============
def run_adb(args: list, device_id: Optional[str] = None, binary: bool = False):
    """Jalankan perintah ADB dan kembalikan (returncode, stdout, stderr)."""
    cmd = ["adb"]
    if device_id:
        cmd.extend(["-s", device_id])
    cmd.extend(args)
    result = subprocess.run(cmd, capture_output=True, text=not binary)
    if binary:
        return result.returncode, result.stdout, result.stderr.decode(errors="ignore").strip()
    return result.returncode, result.stdout.strip(), result.stderr.strip()


def list_connected_devices() -> list:
    """Kembalikan daftar serial device ADB yang berstatus 'device'."""
    rc, stdout, _ = run_adb(["devices"])
    if rc != 0:
        return []
    devices = []
    for line in stdout.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devices.append(parts[0])
    return devices


def parse_target_spec(raw: str) -> Tuple[str, Optional[str]]:
    """Pisahkan 'IP_OR_SERIAL|folder_modul' menjadi (serial, modul_dir)."""
    if "|" in raw:
        serial_part, modul_part = raw.split("|", 1)
        return serial_part.strip(), modul_part.strip() or None
    return raw.strip(), None


def normalize_serial(raw: str) -> str:
    """Normalisasi serial/IP ADB: tambahkan :5555 jika hanya berupa IPv4 tanpa port."""
    val = raw.strip()
    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", val):
        return f"{val}:5555"
    return val


def get_device_screenshot_path(device_id: str, configured_path: str) -> Path:
    """Gunakan folder sesi terisolasi per device agar multi-HP tidak saling menimpa file."""
    target = Path(configured_path).expanduser().resolve()
    if target == DEFAULT_SCREENSHOT_PATH.resolve():
        safe_id = re.sub(r"[^a-zA-Z0-9._-]", "_", device_id)
        session_dir = BASE_DIR / "sessions" / safe_id
        session_dir.mkdir(parents=True, exist_ok=True)
        return session_dir / "screenshot.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def resolve_device_id(requested_serial: Optional[str]) -> Optional[str]:
    """Tentukan device serial: pakai argumen user (auto-connect jika IP:port), atau auto-detect."""
    connected = list_connected_devices()
    if requested_serial:
        requested_serial = normalize_serial(requested_serial)
        if requested_serial not in connected and ":" in requested_serial:
            print(f"📡 Menyambungkan Wireless ADB ke {requested_serial}...")
            run_adb(["connect", requested_serial])
            connected = list_connected_devices()
        if requested_serial in connected:
            return requested_serial
        print(f"❌ Device '{requested_serial}' tidak ditemukan. Terhubung: {connected or 'tidak ada'}")
        return None
    if DEFAULT_DEVICE_ID in connected:
        return DEFAULT_DEVICE_ID
    if connected:
        print(f"ℹ️ Auto-detect device: {connected[0]}")
        return connected[0]
    print("❌ Tidak ada device ADB yang terhubung! Pastikan USB/Wireless Debugging aktif.")
    return None


def get_screen_size(device_id: str) -> Tuple[int, int]:
    """Dapatkan resolusi layar HP (width, height), fallback ke 720x1600."""
    rc, output, _ = run_adb(["shell", "wm", "size"], device_id=device_id)
    if rc == 0 and "x" in output:
        match = re.search(r"(\d+)\s*x\s*(\d+)", output)
        if match:
            return int(match.group(1)), int(match.group(2))
    return REF_WIDTH, REF_HEIGHT


def take_screenshot(device_id: str, output_path: Path) -> Path:
    """Ambil screenshot langsung via exec-out (cepat), fallback ke /sdcard + pull."""
    print("📸 Mengambil screenshot...")
    rc, raw_bytes, _ = run_adb(["exec-out", "screencap", "-p"], device_id=device_id, binary=True)
    if rc == 0 and raw_bytes.startswith(b"\x89PNG"):
        output_path.write_bytes(raw_bytes)
        print(f"✅ Screenshot saved: {output_path}")
        return output_path

    run_adb(["shell", "screencap", "-p", "/sdcard/sionik_tmp.png"], device_id=device_id)
    run_adb(["pull", "/sdcard/sionik_tmp.png", str(output_path)], device_id=device_id)
    print(f"✅ Screenshot saved (via pull): {output_path}")
    return output_path


def tap(device_id: str, x: int, y: int, delay: float = 0.4) -> None:
    """Tap pada koordinat (x, y)."""
    print(f"👆 Tap pada ({x}, {y})")
    run_adb(["shell", "input", "tap", str(x), str(y)], device_id=device_id)
    if delay > 0:
        time.sleep(delay)


def scroll_down(device_id: str, screen_size: Tuple[int, int]) -> None:
    """Scroll halaman ke bawah (berguna di website jika tombol Next belum terlihat)."""
    w, h = screen_size
    x = w // 2
    y_start, y_end = int(h * 0.72), int(h * 0.28)
    print("📜 Scroll ke bawah mencari tombol Next...")
    run_adb(["shell", "input", "swipe", str(x), str(y_start), str(x), str(y_end), "300"], device_id=device_id)
    time.sleep(0.5)


def _to_adb_ascii(text: str) -> str:
    """Normalisasi teks ke ASCII satu baris agar aman diketik via ADB input text."""
    replacements = {
        "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
        "\u2013": "-", "\u2014": "-", "\u2026": "...",
    }
    for k, v in replacements.items():
        text = text.replace(k, v)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return " ".join(text.split())


def input_text(device_id: str, text: str) -> None:
    """Ketik teks ke field aktif di HP melalui ADB."""
    clean = _to_adb_ascii(text)
    if not clean:
        return
    encoded = shlex.quote(clean.replace(" ", "%s"))
    run_adb(["shell", f"input text {encoded}"], device_id=device_id)
    time.sleep(0.4)


def hide_keyboard_if_open(device_id: str) -> None:
    """Tutup keyboard virtual jika masih terbuka agar tombol Next/Submit terlihat."""
    rc, stdout, _ = run_adb(["shell", "dumpsys", "input_method"], device_id=device_id)
    if rc == 0 and "mInputShown=true" in stdout:
        run_adb(["shell", "input", "keyevent", "4"], device_id=device_id)
        time.sleep(0.4)


def start_app(device_id: str, package_name: str) -> None:
    """Buka aplikasi target di perangkat."""
    print(f"🚀 Membuka aplikasi {package_name}...")
    run_adb(
        ["shell", "monkey", "-p", package_name, "-c", "android.intent.category.LAUNCHER", "1"],
        device_id=device_id,
    )
    time.sleep(3)


# ============= DETEKSI POSISI TOMBOL =============
def extract_uiautomator_snapshot(device_id: str, screen_size: Tuple[int, int]) -> Dict[str, Any]:
    """Ambil posisi tombol, teks layar, dan deteksi gambar/esai dalam 1x UIAutomator dump."""
    snapshot: Dict[str, Any] = {
        "positions": {},
        "text": "",
        "has_image": False,
        "is_essay": False,
        "is_finished": False,
    }
    rc, _, _ = run_adb(["shell", "uiautomator", "dump", "/sdcard/sionik_ui.xml"], device_id=device_id)
    if rc != 0:
        return snapshot
    rc, xml_text, _ = run_adb(["shell", "cat", "/sdcard/sionik_ui.xml"], device_id=device_id)
    if rc != 0 or not xml_text.strip().startswith("<"):
        return snapshot

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return snapshot

    w, h = screen_size
    bounds_re = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
    opt_re = re.compile(r"^([ABCD])(?:[.)\s]|$)", re.IGNORECASE)
    positions: Dict[str, Any] = {}
    text_lines: List[str] = []

    for node in root.iter("node"):
        label = (node.attrib.get("text") or node.attrib.get("content-desc") or "").strip()
        cls = (node.attrib.get("class") or "").lower()
        is_input = "edittext" in cls or node.attrib.get("editable") == "true"
        bounds = node.attrib.get("bounds", "")
        m_bounds = bounds_re.match(bounds)
        if not m_bounds:
            continue
        x1, y1, x2, y2 = map(int, m_bounds.groups())
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2

        if is_input:
            positions.setdefault("INPUT", (cx, cy))
            snapshot["is_essay"] = True

        # Deteksi elemen gambar besar di area soal (bukan ikon kecil/navbar)
        if "imageview" in cls and not label and (x2 - x1) >= 80 and (y2 - y1) >= 80 and int(h * 0.12) <= y1 <= int(h * 0.85):
            snapshot["has_image"] = True

        if not label:
            continue

        if int(h * 0.08) <= cy <= int(h * 0.92) and label not in text_lines:
            text_lines.append(label)

        label_lower = label.lower()
        m_opt = opt_re.match(label)
        if m_opt:
            positions.setdefault(m_opt.group(1).upper(), (cx, cy))
        elif any(k in label_lower for k in NEXT_KEYWORDS):
            positions.setdefault("NEXT", (cx, cy))
        elif any(k in label_lower for k in SUBMIT_KEYWORDS):
            positions.setdefault("NEXT", (cx, cy))
            positions["IS_SUBMIT"] = True

    full_text = "\n".join(text_lines)
    snapshot["positions"] = positions
    snapshot["text"] = full_text
    snapshot["is_finished"] = any(kw in full_text.lower() for kw in FINISH_KEYWORDS)
    return snapshot


def find_positions_uiautomator(device_id: str) -> Dict[str, Any]:
    """Cari koordinat opsi A/B/C/D dan tombol Next/Submit lewat UIAutomator XML dump."""
    return extract_uiautomator_snapshot(device_id, (REF_WIDTH, REF_HEIGHT))["positions"]


def find_positions_ocr(screenshot_path: Path) -> Dict[str, Tuple[int, int]]:
    """Cari posisi opsi A/B/C/D dan tombol Next/Submit menggunakan OCR bounding boxes."""
    positions: Dict[str, Tuple[int, int]] = {}
    if Image is None or pytesseract is None:
        return positions
    try:
        img = Image.open(screenshot_path)
        data = pytesseract.image_to_data(img, lang="ind+eng", output_type=pytesseract.Output.DICT)
        opt_re = re.compile(r"^([ABCD])[.)]?$", re.IGNORECASE)

        for i, raw_text in enumerate(data["text"]):
            text = raw_text.strip()
            if not text:
                continue
            top = data["top"][i]
            if top < img.height * 0.12 or top > img.height * 0.96:
                continue
            x = data["left"][i] + data["width"][i] // 2
            y = top + data["height"][i] // 2
            text_lower = text.lower()

            m = opt_re.match(text) or re.match(r"^([ABCD])\.", text, re.IGNORECASE)
            if m and top < img.height * 0.88:
                positions.setdefault(m.group(1).upper(), (x, y))
            elif any(k == text_lower for k in NEXT_KEYWORDS + SUBMIT_KEYWORDS):
                positions.setdefault("NEXT", (x, y))
    except Exception as e:
        print(f"⚠️ OCR position error: {e}")

    return positions


def resolve_positions(
    device_id: Optional[str],
    screenshot_path: Path,
    screen_size: Tuple[int, int],
    answer: str,
    vision_result: Optional[Dict[str, Any]],
    is_essay: bool = False,
    ui_pos: Optional[Dict[str, Any]] = None,
) -> Tuple[Tuple[int, int], Optional[Tuple[int, int]], bool]:
    """
    Tentukan koordinat (answer_xy, next_xy, is_submit).
    Prioritas: UIAutomator -> Vision AI -> OCR -> Scaled Default.
    """
    if ui_pos is None:
        ui_pos = find_positions_uiautomator(device_id) if device_id else {}
    target_key = "INPUT" if is_essay else answer
    need_ocr = screenshot_path.is_file() and (target_key not in ui_pos or "NEXT" not in ui_pos)
    ocr_pos = find_positions_ocr(screenshot_path) if need_ocr else {}

    vision_ans_xy = norm_to_pixel(vision_result.get("answer_xy"), screen_size) if vision_result else None
    vision_next_xy = norm_to_pixel(vision_result.get("next_xy"), screen_size) if vision_result else None

    if is_essay:
        answer_xy = ui_pos.get("INPUT") or vision_ans_xy or (screen_size[0] // 2, int(screen_size[1] * 0.48))
    else:
        answer_xy = (
            ui_pos.get(answer)
            or vision_ans_xy
            or ocr_pos.get(answer)
            or scale_point(REF_ANSWER_POSITIONS.get(answer, REF_ANSWER_POSITIONS["A"]), screen_size)
        )

    next_xy = ui_pos.get("NEXT") or vision_next_xy or ocr_pos.get("NEXT")
    if next_xy is None and vision_result is None:
        # Mode non-vision: pakai fallback default aplikasi Sionik
        next_xy = scale_point(REF_NEXT_BUTTON, screen_size)

    return answer_xy, next_xy, bool(ui_pos.get("IS_SUBMIT", False))


# ============= OCR & AI =============
def preprocess_for_ocr(img: Any) -> Any:
    """Crop area soal+opsi lalu tingkatkan kontras untuk akurasi Tesseract."""
    w, h = img.size
    cropped = img.crop((0, int(h * 0.08), w, int(h * 0.90)))
    gray = ImageOps.grayscale(cropped)
    upscaled = gray.resize((gray.width * 2, gray.height * 2), Image.Resampling.LANCZOS)
    return ImageEnhance.Contrast(upscaled).enhance(1.8)


def extract_question_from_screenshot(screenshot_path: Path) -> str:
    """Ekstrak teks soal beserta opsi dari screenshot menggunakan OCR (jika tersedia)."""
    if Image is None or pytesseract is None:
        return ""
    try:
        print("🔍 OCR: Membaca teks dari screenshot...")
        img = Image.open(screenshot_path)
        prepared = preprocess_for_ocr(img)
        text = pytesseract.image_to_string(prepared, lang="ind+eng", config="--psm 6").strip()
        preview = text.replace("\n", " ")[:120]
        print(f"📝 OCR terdeteksi: {preview}...")
        return text
    except Exception as e:
        print(f"⚠️ OCR Error: {e}")
        return ""


def parse_question_and_options(ocr_text: str) -> Tuple[str, Dict[str, str]]:
    """Pisahkan teks pertanyaan dan opsi A/B/C/D dari hasil OCR."""
    options: Dict[str, str] = {}
    question_lines = []
    opt_re = re.compile(r"^([ABCD])[.)\s]+(.*)$", re.IGNORECASE)

    for raw_line in ocr_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = opt_re.match(line)
        if m:
            options[m.group(1).upper()] = m.group(2).strip()
        elif not options:
            question_lines.append(line)

    return " ".join(question_lines).strip(), options


def full_image_base64(screenshot_path: Path) -> str:
    """Encode screenshot penuh ke base64 PNG agar koordinat Vision [0..1000] akurat."""
    return base64.b64encode(screenshot_path.read_bytes()).decode("ascii")


def parse_answer_letter(raw_response: str) -> Optional[str]:
    """Ambil huruf jawaban valid (A/B/C/D) dari respons teks AI (prioritaskan format JAWABAN: X)."""
    cleaned = raw_response.strip().upper()
    if cleaned in VALID_ANSWERS:
        return cleaned
    tagged = re.search(r"JAWABAN\s*[:=]\s*([ABCD])\b", cleaned)
    if tagged:
        return tagged.group(1)
    matches = re.findall(r"\b([ABCD])\b", cleaned)
    if matches:
        return matches[-1]
    match = re.search(r"([ABCD])", cleaned)
    return match.group(1) if match else None


def parse_vision_json(raw_response: str, expect_essay: bool = False) -> Optional[Dict[str, Any]]:
    """Parse JSON dari Vision AI untuk soal pilihan ganda maupun esai."""
    text = re.sub(r"```(?:json)?\s*|\s*```", "", raw_response).strip()
    json_match = re.search(r"\{.*\}", text, re.DOTALL)
    if json_match:
        try:
            data = json.loads(json_match.group(0))
            if data.get("is_finished"):
                return data
            qtype = str(data.get("question_type", "mcq")).strip().lower()
            raw_ans = str(data.get("answer", "")).strip()
            if (qtype == "essay" or expect_essay) and raw_ans:
                if expect_essay and len(raw_ans) <= 2 and raw_ans.upper() in VALID_ANSWERS:
                    return None
                data["question_type"] = "essay"
                data["answer"] = raw_ans
                return data
            if not expect_essay:
                ans = parse_answer_letter(raw_ans)
                if ans:
                    data["question_type"] = "mcq"
                    data["answer"] = ans
                    return data
        except json.JSONDecodeError:
            pass
    if expect_essay:
        return None
    ans = parse_answer_letter(text)
    if ans:
        return {"question_type": "mcq", "answer": ans, "answer_xy": None, "next_xy": None, "is_finished": False}
    return None


def get_api_keys(single_var: str, multi_var: str = "") -> List[str]:
    """Ambil daftar API key dari env var tunggal atau dipisahkan koma."""
    keys: List[str] = []
    for var in (single_var, multi_var):
        if not var:
            continue
        raw = os.environ.get(var, "")
        for item in raw.split(","):
            k = item.strip()
            if k and k not in keys:
                keys.append(k)
    return keys


def is_essay_ocr(ocr_text: str) -> bool:
    """Deteksi apakah teks OCR merupakan soal essay/uraian."""
    if not ocr_text:
        return False
    _, options = parse_question_and_options(ocr_text)
    lower = ocr_text.lower()
    return ("essay" in lower or "uraian" in lower) and len(options) < 2


MODUL_DIR = BASE_DIR / "modul"
_MODUL_CHUNKS: Optional[List[Dict[str, Any]]] = None
_STOPWORDS = {
    "yang", "dan", "atau", "dari", "pada", "untuk", "dengan", "adalah", "dalam", "ini",
    "itu", "apa", "siapa", "manakah", "berikut", "soal", "pilihan", "ganda", "essay",
    "cara", "kerja", "jelaskan", "perbedaan", "sebutkan", "bagaimana", "apakah", "fungsi",
    "tujuan", "contoh", "secara", "singkat", "dimaksud", "antara", "yaitu", "merupakan",
    "the", "and", "for", "with", "that", "this", "what", "which", "from", "are", "how",
}


def _extract_pdf_text(pdf_path: Path) -> str:
    """Ekstrak teks PDF via pdftotext (cepat), fallback ke pypdf jika tersedia."""
    try:
        res = subprocess.run(["pdftotext", str(pdf_path), "-"], capture_output=True, text=True, timeout=20)
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout
    except Exception:
        pass
    try:
        import pypdf  # type: ignore
        reader = pypdf.PdfReader(str(pdf_path))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception:
        return ""


def load_modul_chunks() -> List[Dict[str, Any]]:
    """Muat dan indeks seluruh file modul (.pdf, .md, .txt) di folder modul/ secara lokal."""
    global _MODUL_CHUNKS
    if _MODUL_CHUNKS is not None:
        return _MODUL_CHUNKS

    chunks: List[Dict[str, Any]] = []
    if not MODUL_DIR.is_dir():
        _MODUL_CHUNKS = chunks
        return chunks

    file_count = 0
    for path in sorted(MODUL_DIR.rglob("*")):
        if not path.is_file():
            continue
        ext = path.suffix.lower()
        if ext in (".md", ".txt"):
            raw = path.read_text(encoding="utf-8", errors="ignore")
        elif ext == ".pdf":
            raw = _extract_pdf_text(path)
        else:
            continue

        clean = " ".join(raw.split())
        if not clean:
            continue
        file_count += 1
        step, size = 550, 650
        for start in range(0, len(clean), step):
            piece = clean[start : start + size]
            if len(piece) < 40:
                continue
            words = {w for w in re.findall(r"[a-z0-9]{3,}", piece.lower()) if w not in _STOPWORDS}
            chunks.append({"source": path.name, "text": piece, "words": words})

    _MODUL_CHUNKS = chunks
    if chunks:
        print(f"📚 Modul dimuat: {file_count} file ({len(chunks)} bagian referensi siap dipakai)")
    return chunks


def search_modul_context(query_text: str, max_chunks: int = 5, max_chars: int = 2500) -> str:
    """Cari potongan modul yang paling relevan dengan pertanyaan (0 token)."""
    chunks = load_modul_chunks()
    if not chunks or not query_text:
        return ""

    q_words = {w for w in re.findall(r"[a-z0-9]{3,}", query_text.lower()) if w not in _STOPWORDS}
    if not q_words:
        return ""

    scored: List[Tuple[int, Dict[str, Any]]] = []
    for ch in chunks:
        overlap = len(q_words & ch["words"])
        if overlap >= 2:
            scored.append((overlap, ch))

    if not scored:
        return ""

    scored.sort(key=lambda item: item[0], reverse=True)
    selected: List[str] = []
    total = 0
    for _, ch in scored[:max_chunks]:
        entry = f"[{ch['source']}] {ch['text']}"
        if total + len(entry) > max_chars:
            break
        selected.append(entry)
        total += len(entry)

    return "\n".join(selected)


def build_text_prompt(ocr_text: str, is_essay: bool) -> str:
    """Bangun prompt teks untuk soal pilihan ganda atau essay (plus referensi modul + penalaran singkat)."""
    modul_ctx = search_modul_context(ocr_text)
    ref_block = f"Referensi Modul Kuliah (utamakan jika relevan):\n{modul_ctx}\n\n" if modul_ctx else ""

    if is_essay:
        return (
            f"{ref_block}Soal Essay:\n{ocr_text}\n\n"
            "Pikirkan inti jawabannya secara akurat, lalu tulis jawaban yang jelas, lengkap, dan tepat "
            "dalam 1-3 kalimat polos tanpa markdown."
        )
    question, options = parse_question_and_options(ocr_text)
    if len(options) >= 2:
        options_block = "\n".join(f"{k}. {v}" for k, v in sorted(options.items()))
        soal_block = f"Soal:\n{question or ocr_text}\n\nPilihan:\n{options_block}"
    else:
        soal_block = f"Teks Soal & Pilihan Lengkap:\n{ocr_text}"
    return (
        f"{ref_block}{soal_block}\n\n"
        "Analisis singkat dalam 1-2 kalimat polos tanpa markdown/bullet untuk menentukan jawaban paling tepat, "
        "lalu akhiri di baris baru dengan format persis: JAWABAN: X (X = A, B, C, atau D)."
    )


def ask_openai_vision(screenshot_path: Path, api_key: str, model: str, base_url: str) -> Optional[Dict[str, Any]]:
    """Kirim screenshot penuh ke OpenAI-compatible Vision API."""
    b64_img = full_image_base64(screenshot_path)
    payload = {
        "model": model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": VISION_PROMPT},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64_img}", "detail": "high"}},
                ],
            }
        ],
        "max_tokens": 400,
        "temperature": 0,
    }
    resp = requests.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=30,
    )
    if resp.status_code == 200:
        return parse_vision_json(resp.json()["choices"][0]["message"]["content"])
    print(f"⚠️ OpenAI Vision HTTP {resp.status_code}: {resp.text[:150]}")
    return None


def ask_openai_text(
    ocr_text: str,
    api_key: str,
    model: str,
    base_url: str,
    is_essay: bool = False,
    label: str = "OpenAI",
) -> Optional[str]:
    """Kirim teks soal ke OpenAI-compatible Chat API (OpenAI / Groq)."""
    prompt = build_text_prompt(ocr_text, is_essay=is_essay)
    resp = requests.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 350 if is_essay else 220,
            "temperature": 0,
        },
        timeout=45,
    )
    if resp.status_code == 200:
        content = resp.json()["choices"][0]["message"]["content"].strip()
        if not is_essay:
            reason = content.replace("\n", " ")[:120]
            print(f"💡 Penalaran AI: {reason}")
        return content if is_essay else parse_answer_letter(content)
    print(f"⚠️ {label} Text HTTP {resp.status_code}: {resp.text[:150]}")
    return None


def ask_gemini_text(ocr_text: str, api_key: str, model: str, is_essay: bool = False) -> Optional[str]:
    """Kirim teks soal ke Google Gemini API."""
    prompt = build_text_prompt(ocr_text, is_essay=is_essay)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 600 if is_essay else 1024},
    }
    resp = requests.post(url, json=payload, timeout=45)
    if resp.status_code == 200:
        content = resp.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        if not is_essay:
            reason = content.replace("\n", " ")[:180]
            print(f"💡 Penalaran AI: {reason}")
        return content if is_essay else parse_answer_letter(content)
    print(f"⚠️ Gemini Text HTTP {resp.status_code}: {resp.text[:150]}")
    return None


def ask_gemini_vision(screenshot_path: Path, api_key: str, model: str) -> Optional[Dict[str, Any]]:
    """Kirim screenshot penuh ke Google Gemini Vision API."""
    b64_img = full_image_base64(screenshot_path)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [
            {
                "parts": [
                    {"text": VISION_PROMPT},
                    {"inline_data": {"mime_type": "image/png", "data": b64_img}},
                ]
            }
        ],
        "generationConfig": {"temperature": 0, "maxOutputTokens": 400},
    }
    resp = requests.post(url, json=payload, timeout=30)
    if resp.status_code == 200:
        text = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
        return parse_vision_json(text)
    print(f"⚠️ Gemini HTTP {resp.status_code}: {resp.text[:150]}")
    return None


def ask_claude_vision(screenshot_path: Path, api_key: str, model: str) -> Optional[Dict[str, Any]]:
    """Kirim screenshot penuh ke Anthropic Claude Vision API."""
    b64_img = full_image_base64(screenshot_path)
    payload = {
        "model": model,
        "max_tokens": 120,
        "temperature": 0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "base64", "media_type": "image/png", "data": b64_img},
                    },
                    {"type": "text", "text": VISION_PROMPT},
                ],
            }
        ],
    }
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json=payload,
        timeout=30,
    )
    if resp.status_code == 200:
        text = resp.json()["content"][0]["text"]
        return parse_vision_json(text)
    print(f"⚠️ Claude HTTP {resp.status_code}: {resp.text[:150]}")
    return None


def ask_claude_text(ocr_text: str, api_key: str, model: str, is_essay: bool = False) -> Optional[str]:
    """Kirim teks soal ke Anthropic Claude API (mode hemat token)."""
    prompt = build_text_prompt(ocr_text, is_essay=is_essay)
    resp = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": model,
            "max_tokens": 350 if is_essay else 220,
            "temperature": 0,
            "messages": [{"role": "user", "content": prompt}],
        },
        timeout=45,
    )
    if resp.status_code == 200:
        content = resp.json()["content"][0]["text"].strip()
        return content if is_essay else parse_answer_letter(content)
    print(f"⚠️ Claude Text HTTP {resp.status_code}: {resp.text[:150]}")
    return None


def fallback_answer(ocr_text: str) -> str:
    """Fallback offline sederhana jika tidak ada API key atau API gagal."""
    text_lower = ocr_text.lower()
    _, options = parse_question_and_options(ocr_text)

    math_match = re.search(r"(\d+)\s*([+\-*])\s*(\d+)", text_lower)
    if math_match and options:
        a, op, b = int(math_match.group(1)), math_match.group(2), int(math_match.group(3))
        expected = a + b if op == "+" else (a - b if op == "-" else a * b)
        for key, val in options.items():
            if str(expected) in val:
                return key

    keyword_rules = [
        (("ibu kota", "indonesia"), "jakarta"),
        (("makan tumbuhan", "herbivora"), "herbivora"),
        (("air mendidih",), "100"),
    ]
    for keywords, target in keyword_rules:
        if all(kw in text_lower for kw in keywords):
            for key, val in options.items():
                if target in val.lower():
                    return key

    if "ibu kota" in text_lower and "indonesia" in text_lower:
        return "A"
    if "5 + 7" in text_lower or "5+7" in text_lower or "5475" in text_lower:
        return "C"

    if is_essay_ocr(ocr_text):
        print("🤖 Fallback: Soal essay tidak dikenal, isi jawaban default.")
        return "Jawaban belum tersedia karena API AI sedang tidak aktif."

    print("🤖 Fallback: Soal tidak dikenal, menjawab acak")
    return random.choice(VALID_ANSWERS)


def get_ai_decision(
    screenshot_path: Path,
    ocr_text: str,
    provider: str = "auto",
    ocr_only: bool = False,
) -> Tuple[str, Optional[Dict[str, Any]]]:
    """Dapatkan jawaban dan info layout dari Vision AI, Text AI, atau fallback offline."""
    openai_keys = get_api_keys("OPENAI_API_KEY", "OPENAI_API_KEYS")
    gemini_keys = get_api_keys("GEMINI_API_KEY", "GEMINI_API_KEYS")
    groq_keys = get_api_keys("GROQ_API_KEY", "GROQ_API_KEYS")
    claude_key = os.environ.get("ANTHROPIC_API_KEY")

    openai_base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    openai_model = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")
    gemini_model = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash")
    groq_model = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile")
    claude_model = os.environ.get("CLAUDE_MODEL", "claude-3-5-haiku-latest")
    essay_mode = is_essay_ocr(ocr_text)

    try:
        if provider in ("auto", "gemini") and gemini_keys:
            for idx, gkey in enumerate(gemini_keys, 1):
                if not ocr_only:
                    print(f"🤖 Mengirim gambar ke Gemini ({gemini_model}, key #{idx})...")
                    res = ask_gemini_vision(screenshot_path, gkey, gemini_model)
                    if res and res.get("is_finished"):
                        return res.get("answer") or "A", res
                    if res and res.get("answer"):
                        if essay_mode and len(str(res["answer"]).strip()) <= 2 and str(res["answer"]).strip().upper() in VALID_ANSWERS:
                            res = None
                        else:
                            return res["answer"], res
                if ocr_text:
                    print(f"🤖 Mengirim teks OCR ke Gemini ({gemini_model}, key #{idx})...")
                    ans = ask_gemini_text(ocr_text, gkey, gemini_model, is_essay=essay_mode)
                    if ans:
                        return ans, {"question_type": "essay" if essay_mode else "mcq", "answer": ans}

        if provider in ("auto", "groq") and groq_keys and ocr_text:
            for idx, qkey in enumerate(groq_keys, 1):
                print(f"🤖 Mengirim teks OCR ke Groq ({groq_model}, key #{idx})...")
                ans = ask_openai_text(
                    ocr_text,
                    qkey,
                    groq_model,
                    "https://api.groq.com/openai/v1",
                    is_essay=essay_mode,
                    label="Groq",
                )
                if ans:
                    return ans, {"question_type": "essay" if essay_mode else "mcq", "answer": ans}

        if provider in ("auto", "claude") and claude_key:
            if not ocr_only:
                print(f"🤖 Mengirim gambar ke Claude ({claude_model})...")
                res = ask_claude_vision(screenshot_path, claude_key, claude_model)
                if res and (res.get("answer") or res.get("is_finished")):
                    return res.get("answer") or "A", res
            if ocr_text:
                print(f"🤖 Mengirim teks ke Claude ({claude_model})...")
                ans = ask_claude_text(ocr_text, claude_key, claude_model, is_essay=essay_mode)
                if ans:
                    return ans, {"question_type": "essay" if essay_mode else "mcq", "answer": ans}

        if provider in ("auto", "openai") and openai_keys:
            for idx, okey in enumerate(openai_keys, 1):
                if not ocr_only:
                    print(f"🤖 Mengirim gambar ke OpenAI Vision ({openai_model}, key #{idx})...")
                    res = ask_openai_vision(screenshot_path, okey, openai_model, openai_base)
                    if res and (res.get("answer") or res.get("is_finished")):
                        return res.get("answer") or "A", res
                if ocr_text:
                    print(f"🤖 Mengirim teks OCR ke OpenAI ({openai_model}, key #{idx})...")
                    ans = ask_openai_text(ocr_text, okey, openai_model, openai_base, is_essay=essay_mode)
                    if ans:
                        return ans, {"question_type": "essay" if essay_mode else "mcq", "answer": ans}
    except Exception as e:
        print(f"⚠️ AI Error: {e}")

    if not openai_keys and not gemini_keys and not groq_keys and not claude_key:
        print("ℹ️ Tidak ada API key aktif, pakai fallback offline.")
    return fallback_answer(ocr_text), None


# ============= MAIN AUTOMATION =============
def solve_question(
    device_id: Optional[str],
    screenshot_path: Path,
    screen_size: Tuple[int, int],
    args: argparse.Namespace,
    pre_snapshot: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    """Kerjakan satu soal. Returns: (lanjut_kuis, jawaban)."""
    print("\n" + "=" * 50)
    print("📝 Mengerjakan soal...")
    print("=" * 50)

    ui_snapshot: Optional[Dict[str, Any]] = pre_snapshot
    ocr_text = ""
    use_text_only = args.ocr_only

    if args.hemat and device_id:
        if ui_snapshot is None:
            print("⚡ Mode Hemat Token: membaca teks langsung dari UIAutomator...")
            ui_snapshot = extract_uiautomator_snapshot(device_id, screen_size)
        if ui_snapshot["is_finished"]:
            print("🏁 Halaman hasil/selesai terdeteksi, menghentikan automasi.")
            return False, "-"
        if not ui_snapshot["has_image"] and len(ui_snapshot["text"]) >= 20:
            ocr_text = ui_snapshot["text"]
            use_text_only = True
            preview = ocr_text.replace("\n", " ")[:120]
            print(f"📝 Teks UI terdeteksi (0 token gambar): {preview}...")
        else:
            reason = "ada gambar soal" if ui_snapshot["has_image"] else "teks UI kosong"
            print(f"🖼️ Fallback ke Vision ({reason})...")

    if not use_text_only:
        if device_id and not args.dry_run:
            take_screenshot(device_id, screenshot_path)
        elif device_id and args.dry_run and not screenshot_path.exists():
            take_screenshot(device_id, screenshot_path)

        ocr_text = extract_question_from_screenshot(screenshot_path)
        if ocr_text and any(kw in ocr_text.lower() for kw in FINISH_KEYWORDS):
            print("🏁 Halaman hasil/selesai terdeteksi, menghentikan automasi.")
            return False, "-"

    answer, vision_res = get_ai_decision(
        screenshot_path, ocr_text, provider=args.provider, ocr_only=use_text_only
    )
    if vision_res and vision_res.get("is_finished"):
        print("🏁 Vision AI mendeteksi kuis sudah selesai.")
        return False, "-"

    is_essay = bool(
        (ui_snapshot and ui_snapshot.get("is_essay"))
        or (vision_res and vision_res.get("question_type") == "essay")
        or is_essay_ocr(ocr_text)
    )
    ans_xy, next_xy, is_submit = resolve_positions(
        device_id if not args.dry_run else None,
        screenshot_path,
        screen_size,
        answer,
        vision_res,
        is_essay=is_essay,
        ui_pos=ui_snapshot["positions"] if ui_snapshot else None,
    )

    preview_ans = (answer[:45] + "...") if len(answer) > 45 else answer
    print(f"🤖 AI menjawab ({'Essay' if is_essay else 'PG'}): {preview_ans} | tap_target={ans_xy} | tap_next={next_xy}")

    if args.dry_run or not device_id:
        print("🧪 Dry-run: melewati tap layar.")
        return True, answer

    tap(device_id, ans_xy[0], ans_xy[1])
    if is_essay:
        print("⌨️ Mengetik jawaban essay ke kolom input...")
        input_text(device_id, answer)
        hide_keyboard_if_open(device_id)

    # Jika di website tombol Next belum terlihat di layar, coba scroll ke bawah sekali
    if next_xy is None and args.auto_scroll:
        scroll_down(device_id, screen_size)
        take_screenshot(device_id, screenshot_path)
        _, next_xy, is_submit = resolve_positions(device_id, screenshot_path, screen_size, answer, None)

    if is_submit and args.stop_on_submit:
        print("🛑 Tombol Submit terdeteksi dan --stop-on-submit aktif. Berhenti untuk review manual.")
        return False, answer

    if next_xy:
        tap(device_id, next_xy[0], next_xy[1])
    else:
        print("⚠️ Tombol Next tidak ditemukan di layar, lewati tap Next.")

    return True, answer


def run_automation(args: argparse.Namespace) -> None:
    """Jalankan alur automasi penuh atau dry-run pada gambar lokal."""
    global MODUL_DIR, _MODUL_CHUNKS
    if getattr(args, "modul_dir", None):
        mpath = Path(args.modul_dir).expanduser()
        MODUL_DIR = mpath if mpath.is_absolute() else (BASE_DIR / mpath)
        _MODUL_CHUNKS = None
        print(f"📂 Folder modul khusus: {MODUL_DIR}")

    print("🤖 PRIKITIW AI Starting...")
    load_modul_chunks()

    if args.image:
        img_path = Path(args.image).expanduser().resolve()
        if not img_path.is_file():
            print(f"❌ File gambar tidak ditemukan: {img_path}")
            return
        if Image is not None:
            with Image.open(img_path) as im:
                screen_size = im.size
        else:
            screen_size = (REF_WIDTH, REF_HEIGHT)
        solve_question(device_id=None, screenshot_path=img_path, screen_size=screen_size, args=args)
        return

    device_id = resolve_device_id(args.serial)
    if not device_id and args.watch:
        print(f"⏳ Menunggu device '{args.serial or 'ADB'}' online (retry tiap 5 detik, Ctrl+C untuk batal)...")
        try:
            while not device_id:
                time.sleep(5.0)
                device_id = resolve_device_id(args.serial)
        except KeyboardInterrupt:
            print("\n👋 Batal menunggu koneksi device.")
            return
    if not device_id:
        return

    screen_size = get_screen_size(device_id)
    print(f"✅ Device: {device_id} | Resolusi: {screen_size[0]}x{screen_size[1]}")

    if not args.no_launch and not args.web and not args.dry_run:
        package = PACKAGE_ASLI if args.asli else PACKAGE_MOCKUP
        start_app(device_id, package)
        print("⏳ Menunggu app siap...")
        deadline = time.time() + max(args.launch_wait, 6.0)
        while time.time() < deadline:
            time.sleep(1.5)
            snap = extract_uiautomator_snapshot(device_id, screen_size)
            if is_active_quiz_snapshot(snap):
                break

    screenshot_path = get_device_screenshot_path(device_id, args.screenshot)
    if args.watch:
        run_watch_mode(device_id, screenshot_path, screen_size, args)
        return

    prev_hash = None
    results = []

    for i in range(args.questions):
        print(f"\n📋 Soal {i + 1}/{args.questions}")
        should_continue, ans = solve_question(
            device_id=device_id,
            screenshot_path=screenshot_path,
            screen_size=screen_size,
            args=args,
        )
        results.append(ans)
        if not should_continue:
            break

        if not args.dry_run and screenshot_path.is_file():
            curr_hash = file_md5(screenshot_path)
            if prev_hash == curr_hash:
                print("⚠️ Layar tidak berubah dari soal sebelumnya.")
            prev_hash = curr_hash

        time.sleep(args.delay)

    print(f"\n✅ Selesai! Ringkasan jawaban: {results}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="PRIKITIW AI Automation (App & Website)")
    parser.add_argument("--questions", "-n", type=int, default=5, help="Jumlah soal (default: 5)")
    parser.add_argument("--asli", "-a", action="store_true", help="Gunakan app ujian asli")
    parser.add_argument("--web", action="store_true", help="Mode Website/Browser (otomatis --no-launch)")
    parser.add_argument("--serial", "--ip", "-s", dest="serial", type=str, default=None, help="Device serial ID / IP[:port] (pisahkan koma untuk paralel)")
    parser.add_argument(
        "--provider",
        choices=["auto", "gemini", "groq", "claude", "openai"],
        default="auto",
        help="Provider AI (default: auto)",
    )
    parser.add_argument("--ocr-only", action="store_true", help="Paksa mode OCR teks (tanpa Vision)")
    parser.add_argument("--hemat", action="store_true", help="Mode hemat token (UIAutomator teks dulu, Vision hanya jika ada gambar)")
    parser.add_argument("--dry-run", action="store_true", help="Analisis tanpa tap layar HP")
    parser.add_argument("--image", "-i", type=str, default=None, help="Tes langsung pada file gambar lokal")
    parser.add_argument(
        "--screenshot",
        type=str,
        default=str(DEFAULT_SCREENSHOT_PATH),
        help="Lokasi simpan screenshot sementara",
    )
    parser.add_argument("--no-launch", action="store_true", help="Jangan buka ulang app (app sudah terbuka)")
    parser.add_argument("--auto-scroll", action="store_true", help="Scroll ke bawah jika tombol Next belum terlihat")
    parser.add_argument("--stop-on-submit", action="store_true", help="Berhenti sebelum tap tombol Submit/Selesai")
    parser.add_argument("--watch", "-w", action="store_true", help="Mode standby: pantau layar terus-menerus (0 token saat menunggu)")
    parser.add_argument("--menu", "-m", action="store_true", help="Buka menu interaktif sederhana (2 pengguna)")
    parser.add_argument("--modul-dir", type=str, default=None, help="Folder modul khusus untuk device ini (default: modul/)")
    parser.add_argument("--delay", type=float, default=1.5, help="Jeda antar soal dalam detik (default: 1.5)")
    parser.add_argument("--launch-wait", type=float, default=4.0, help="Tunggu setelah buka app (default: 4.0)")
    return parser


PROFILES_PATH = BASE_DIR / "profiles.json"
DEFAULT_PROFILES = [
    {"name": "Pengguna 1 (Saya)", "serial": "100.100.95.24:5555"},
    {"name": "Pengguna 2 (Pasangan)", "serial": ""},
]


def load_profiles() -> List[Dict[str, str]]:
    """Muat daftar pengguna dari profiles.json."""
    if PROFILES_PATH.is_file():
        try:
            data = json.loads(PROFILES_PATH.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return data
        except Exception:
            pass
    return [dict(p) for p in DEFAULT_PROFILES]


def save_profiles(profiles: List[Dict[str, str]]) -> None:
    """Simpan daftar pengguna ke profiles.json."""
    PROFILES_PATH.write_text(json.dumps(profiles, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def add_or_connect_user_menu(profiles: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Tambah pengguna baru dengan IP HP lalu otomatis tes koneksi ADB."""
    print("\n➕ Tambah / Hubungkan HP Baru")
    print("   Pastikan di HP sudah aktif: Mode Pengembang -> Wireless Debugging / ADB.")
    name = input("Nama pengguna (misal: Pacar): ").strip()
    if not name:
        print("⚠️ Nama tidak boleh kosong.")
        return profiles
    raw_ip = input("IP HP (misal: 100.xx.xx.xx atau 192.168.1.15:5555): ").strip()
    if not raw_ip:
        print("⚠️ IP HP tidak boleh kosong.")
        return profiles

    serial = normalize_serial(raw_ip)
    print(f"📡 Menghubungkan ke {serial}...")
    rc, out, err = run_adb(["connect", serial])
    if serial in list_connected_devices():
        print(f"✅ Berhasil terhubung ke {serial}!")
    else:
        print(f"⚠️ Belum terhubung ({out or err}). Profil tetap disimpan agar bisa dicoba lagi.")

    for prof in profiles:
        if prof["name"].lower() == name.lower():
            prof["serial"] = serial
            break
    else:
        profiles.append({"name": name, "serial": serial})

    save_profiles(profiles)
    print(f"💾 Profil '{name}' ({serial}) tersimpan di {PROFILES_PATH.name}\n")
    return profiles


def run_parallel_devices(targets: List[Tuple[str, str, Optional[str]]], args: argparse.Namespace) -> None:
    """Jalankan beberapa HP secara paralel di proses & folder sesi terpisah (anti-bentrok)."""
    print(f"\n🚀 Menjalankan {len(targets)} HP secara paralel (terisolasi per device)...")
    print("ℹ️  Tekan Ctrl+C untuk menghentikan semua device.\n")

    procs: List[Tuple[str, subprocess.Popen]] = []
    print_lock = threading.Lock()

    def stream_output(label: str, pipe: Any) -> None:
        for line in iter(pipe.readline, ""):
            with print_lock:
                print(f"[{label}] {line}", end="", flush=True)
        pipe.close()

    threads: List[threading.Thread] = []
    try:
        for label, raw_serial, modul_dir in targets:
            serial = normalize_serial(raw_serial)
            cmd = [
                sys.executable,
                "-u",
                str(Path(__file__).resolve()),
                "--serial",
                serial,
                "--provider",
                args.provider,
                "--delay",
                str(args.delay),
            ]
            if modul_dir:
                cmd.extend(["--modul-dir", modul_dir])
            if args.web:
                cmd.append("--web")
            if args.ocr_only:
                cmd.append("--ocr-only")
            if args.dry_run:
                cmd.append("--dry-run")

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            procs.append((label, proc))
            t = threading.Thread(target=stream_output, args=(label, proc.stdout), daemon=True)
            t.start()
            threads.append(t)

        for _, proc in procs:
            proc.wait()
    except KeyboardInterrupt:
        print("\n🛑 Menghentikan semua device...")
        for _, proc in procs:
            if proc.poll() is None:
                proc.terminate()
        for _, proc in procs:
            proc.wait()
    finally:
        for t in threads:
            t.join(timeout=1.0)


NON_QUIZ_SCREEN_KEYWORDS = (
    "silahkan masuk",
    "username",
    "password",
    "sso umkt",
    "masukkan token",
    "input token",
    "kode token",
    "token ujian",
    "validasi token",
    "verifikasi token",
    "pilih ujian",
    "daftar ujian",
    "jadwal ujian",
    "konfirmasi ujian",
    "mulai ujian",
)


def is_active_quiz_snapshot(snap: Dict[str, Any]) -> bool:
    """Pastikan layar saat ini benar-benar halaman soal aktif (bukan login/pilih ujian/token/selesai)."""
    if snap.get("is_finished"):
        return False
    text_lower = snap.get("text", "").lower()
    if not text_lower or any(k in text_lower for k in NON_QUIZ_SCREEN_KEYWORDS):
        return False
    pos = snap.get("positions", {})
    has_options = "A" in pos and "B" in pos
    has_question_num = bool(re.search(r"\bsoal\s*(?:ke\s*|nomor\s*|no\.?\s*)?\d+", text_lower))
    has_quiz_markers = any(k in text_lower for k in ("pilihan ganda", "dijawab", "ragu"))
    if "token" in text_lower and not (has_options or has_question_num or has_quiz_markers):
        return False
    has_essay_markers = bool(
        snap.get("is_essay")
        and (has_question_num or has_quiz_markers or any(k in text_lower for k in ("essay", "uraian")))
    )
    return has_options or has_question_num or has_quiz_markers or has_essay_markers


def run_watch_mode(
    device_id: str,
    screenshot_path: Path,
    screen_size: Tuple[int, int],
    args: argparse.Namespace,
) -> None:
    """Mode standby: pantau layar HP secara lokal (0 token) dan kerjakan saat soal muncul."""
    print("👀 Mode Standby (--watch) aktif! Menunggu halaman soal muncul di HP...")
    print("ℹ️  Selama menunggu, pemakaian token AI = 0. Tekan Ctrl+C untuk berhenti.")
    last_sig = ""
    solved_count = 0

    try:
        while True:
            snap = extract_uiautomator_snapshot(device_id, screen_size)
            if snap.get("is_finished"):
                print("🏁 Halaman selesai terdeteksi. Menunggu sesi berikutnya...")
                last_sig = ""
                time.sleep(3.0)
                continue

            if not is_active_quiz_snapshot(snap):
                time.sleep(2.5)
                continue

            sig = hashlib.md5(snap["text"].encode("utf-8", errors="ignore")).hexdigest()
            if sig == last_sig:
                time.sleep(2.0)
                continue

            solved_count += 1
            print(f"\n🔔 Soal baru terdeteksi (#{solved_count})!")
            should_continue, _ = solve_question(
                device_id=device_id,
                screenshot_path=screenshot_path,
                screen_size=screen_size,
                args=args,
                pre_snapshot=snap if args.hemat else None,
            )
            last_sig = sig
            if not should_continue:
                print("🛑 Standby berhenti (halaman selesai / tombol Submit terdeteksi).")
                break
            time.sleep(args.delay)
    except KeyboardInterrupt:
        print(f"\n👋 Mode Standby dihentikan. Total soal dikerjakan: {solved_count}")


def run_interactive_menu(args: argparse.Namespace) -> Optional[argparse.Namespace]:
    """Menu cepat: pilih pengguna, tambah IP HP baru, atau jalankan paralel semua HP."""
    profiles = load_profiles()
    while True:
        print("\n" + "=" * 50)
        print("🤖 PRIKITIW AI - MENU CEPAT & MULTI-HP")
        print("=" * 50)
        for idx, prof in enumerate(profiles, 1):
            target = prof.get("serial") or "auto-detect"
            print(f"  [{idx}] Jalankan: {prof['name']} ({target})")
        print("  [A] Tambah / Hubungkan HP Baru (masukkan IP)")
        print("  [P] Jalankan SEMUA HP Sekaligus (Paralel & Terisolasi)")
        print("  [0] Keluar")

        choice = input("\nPilih [1/A/P/0] (default 1): ").strip().upper() or "1"
        if choice == "0":
            return None
        if choice == "A":
            profiles = add_or_connect_user_menu(profiles)
            continue
        if choice == "P":
            targets = [(p["name"], p["serial"], p.get("modul_dir")) for p in profiles if p.get("serial")]
            if not targets:
                print("⚠️ Belum ada IP HP tersimpan. Pilih [A] untuk menambahkan IP HP dulu.")
                continue
            run_parallel_devices(targets, args)
            return None
        if choice.isdigit() and 1 <= int(choice) <= len(profiles):
            selected = profiles[int(choice) - 1]
            break
        print("⚠️ Pilihan tidak valid.")

    args = apply_zero_config_defaults(args)
    args.serial = selected.get("serial") or None
    if selected.get("modul_dir") and not args.modul_dir:
        args.modul_dir = selected.get("modul_dir")
    print(f"\n👤 Pengguna: {selected['name']} ({args.serial or 'auto-detect'})")
    print("👀 Mode Standby + Hemat Token + Stop-on-Submit aktif!")
    return args


def list_modul_subdirs() -> List[Path]:
    """Scan otomatis seluruh sub-folder di dalam modul/ setiap kali skrip dijalankan."""
    modul_root = BASE_DIR / "modul"
    if not modul_root.is_dir():
        return []
    return sorted(
        (p for p in modul_root.iterdir() if p.is_dir() and not p.name.startswith(".")),
        key=lambda p: p.name.lower(),
    )


def prompt_choose_modul(owner_label: str) -> Optional[str]:
    """Minta pengguna memilih sub-folder modul untuk HP tertentu (Enter = semua modul)."""
    subdirs = list_modul_subdirs()
    if not subdirs:
        return None
    print(f"\n📚 Pilih modul untuk {owner_label}:")
    print("  [0] Semua modul (default)")
    for idx, folder in enumerate(subdirs, 1):
        print(f"  [{idx}] {folder.name}")
    choice = input(f"Pilih modul {owner_label} [0-{len(subdirs)}] (Enter = Semua): ").strip()
    if choice.isdigit() and 1 <= int(choice) <= len(subdirs):
        chosen = subdirs[int(choice) - 1]
        return str(Path("modul") / chosen.name)
    return None


def prompt_startup_session() -> Tuple[str, List[Tuple[str, Optional[str], Optional[str]]]]:
    """Prompt cepat saat mulai: Sendiri, Cewek Saya Saja, atau Berdua, lalu pilih modul masing-masing."""
    print("\n" + "=" * 46)
    print("🤖 PRIKITIW AI - MULAI CEPAT")
    print("=" * 46)
    print("  [1] Sendiri (default)")
    print("  [2] Cewek Saya Saja")
    print("  [3] Berdua (Saya + Pasangan)")
    mode = input("Pilih [1/2/3] (Enter = Sendiri): ").strip() or "1"

    defaults = resolve_default_targets()
    profiles = load_profiles()
    name_1 = profiles[0].get("name") or "Saya"
    name_2 = (profiles[1].get("name") if len(profiles) >= 2 else None) or "Cewek Saya"

    def ensure_partner_serial() -> str:
        s2 = (defaults[1][1] if len(defaults) >= 2 else None) or (
            profiles[1].get("serial") if len(profiles) >= 2 else ""
        ) or ""
        if not s2:
            raw_ip2 = input(f"IP Tailscale HP {name_2} (misal 100.xx.xx.yy): ").strip()
            if raw_ip2:
                s2 = normalize_serial(raw_ip2)
                if len(profiles) >= 2:
                    profiles[1]["serial"] = s2
                else:
                    profiles.append({"name": name_2, "serial": s2})
                save_profiles(profiles)
        return s2

    if mode == "2":
        serial_2 = ensure_partner_serial()
        if not serial_2:
            return "single", []
        modul_2 = prompt_choose_modul(name_2)
        return "single", [(name_2, serial_2, modul_2)]

    if mode != "3":
        serial_1 = defaults[0][1] if defaults else (profiles[0].get("serial") or None)
        label_1 = defaults[0][0] if defaults else name_1
        modul_1 = prompt_choose_modul(label_1)
        return "single", [(label_1, serial_1, modul_1)]

    serial_1 = (defaults[0][1] if len(defaults) >= 1 else None) or profiles[0].get("serial") or ""
    if not serial_1:
        raw_ip1 = input(f"IP Tailscale HP {name_1} (misal 100.100.95.24): ").strip()
        if raw_ip1:
            serial_1 = normalize_serial(raw_ip1)
            profiles[0]["serial"] = serial_1
            save_profiles(profiles)

    serial_2 = ensure_partner_serial()

    modul_1 = prompt_choose_modul(name_1)
    modul_2 = prompt_choose_modul(name_2)

    result: List[Tuple[str, Optional[str], Optional[str]]] = []
    if serial_1:
        result.append((name_1, serial_1, modul_1))
    if serial_2:
        result.append((name_2, serial_2, modul_2))
    return "pair", result


def resolve_default_targets() -> List[Tuple[str, str, Optional[str]]]:
    """Ambil daftar device otomatis dari ADB_TARGET (.env), profiles.json, atau adb devices."""
    env_target = os.environ.get("ADB_TARGET", "").strip()
    if env_target:
        targets: List[Tuple[str, str, Optional[str]]] = []
        for i, item in enumerate(env_target.split(","), 1):
            if not item.strip():
                continue
            serial, modul_dir = parse_target_spec(item)
            targets.append((f"HP-{i}", serial, modul_dir))
        return targets
    if PROFILES_PATH.is_file():
        targets = [
            (p.get("name") or f"HP-{i}", p["serial"], p.get("modul_dir"))
            for i, p in enumerate(load_profiles(), 1)
            if p.get("serial")
        ]
        if targets:
            return targets
    connected = list_connected_devices()
    return [(f"HP-{i}", s, None) for i, s in enumerate(connected, 1)]


def apply_zero_config_defaults(args: argparse.Namespace) -> argparse.Namespace:
    """Aktifkan semua fitur utama otomatis saat dijalankan tanpa mode manual (--menu/--questions/--image)."""
    if not args.web:
        args.asli = True
    args.no_launch = True
    args.auto_scroll = True
    args.hemat = True
    args.stop_on_submit = True
    args.watch = True
    return args


def main() -> None:
    load_dotenv_file()
    parser = build_parser()
    args = parser.parse_args()
    has_manual_count = any(flag in sys.argv for flag in ("--questions", "-n"))
    if args.menu:
        configured = run_interactive_menu(args)
        if configured is None:
            return
        args = configured
    elif not args.image and not has_manual_count:
        args = apply_zero_config_defaults(args)

    if args.serial and "," in args.serial:
        targets: List[Tuple[str, str, Optional[str]]] = []
        for i, item in enumerate(args.serial.split(","), 1):
            if not item.strip():
                continue
            serial, modul_dir = parse_target_spec(item)
            targets.append((f"HP-{i}", serial, modul_dir or args.modul_dir))
        if len(targets) > 1:
            run_parallel_devices(targets, args)
            return
    elif args.serial and "|" in args.serial:
        serial, modul_dir = parse_target_spec(args.serial)
        args.serial = serial
        if modul_dir and not args.modul_dir:
            args.modul_dir = modul_dir
    elif not args.serial and not args.image and not args.menu:
        if sys.stdin.isatty() and not has_manual_count:
            mode, chosen = prompt_startup_session()
            if mode == "pair":
                pair_targets = [(lbl, ser, mod) for lbl, ser, mod in chosen if ser]
                if len(pair_targets) > 1:
                    run_parallel_devices(pair_targets, args)
                    return
                if len(pair_targets) == 1:
                    args.serial = pair_targets[0][1]
                    if pair_targets[0][2] and not args.modul_dir:
                        args.modul_dir = pair_targets[0][2]
                else:
                    print("❌ IP HP belum diisi.")
                    return
            elif chosen:
                args.serial = chosen[0][1]
                if chosen[0][2] and not args.modul_dir:
                    args.modul_dir = chosen[0][2]
            else:
                print("❌ IP HP belum diisi.")
                return
        else:
            targets = resolve_default_targets()
            if len(targets) > 1:
                run_parallel_devices(targets, args)
                return
            if len(targets) == 1:
                args.serial = targets[0][1]
                if targets[0][2] and not args.modul_dir:
                    args.modul_dir = targets[0][2]

    run_automation(args)


if __name__ == "__main__":
    main()
