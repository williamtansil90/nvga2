#!/usr/bin/env python3
"""
News Breaking Video — Flask UI
==============================
UI sederhana yang memanggil API FastAPI di main.py (`POST /generate-video`).

Jalankan:
    1) Terminal 1 → python main.py           (FastAPI, port 8001)
    2) Terminal 2 → python ui.py             (Flask UI, port 5001)
    3) Buka       → http://localhost:5001
"""

import base64
import os
import uuid
from pathlib import Path

import httpx
from flask import Flask, jsonify, render_template, request, send_from_directory

# ─── Konfigurasi ───────────────────────────────────────────────────────────────
API_URL        = os.getenv("API_URL", "http://localhost:8001")
HOST           = os.getenv("UI_HOST", "0.0.0.0")
PORT           = int(os.getenv("UI_PORT", "5001"))
OUTPUT_DIR = Path(__file__).parent / "static" / "outputs"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

MAX_UPLOAD_MB = 64  # batas total upload (BG video + audio + image)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_MB * 1024 * 1024


# ─── Util ──────────────────────────────────────────────────────────────────────
def file_to_b64(file_storage) -> str | None:
    """werkzeug FileStorage → base64 string (None bila kosong)."""
    if not file_storage or file_storage.filename == "":
        return None
    return base64.b64encode(file_storage.read()).decode()


def form_int(name: str, default: int) -> int:
    try:
        return int(request.form.get(name, default))
    except (TypeError, ValueError):
        return default

12
def form_str(name: str, default: str) -> str:
    val = request.form.get(name)
    return val if val not in (None, "") else default


def form_optional_int(name: str) -> int | None:
    raw = request.form.get(name)
    if raw is None or str(raw).strip() == "":
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def form_optional_str(name: str) -> str | None:
    val = request.form.get(name)
    return val if val not in (None, "") else None


def form_optional_bool(name: str) -> bool | None:
    if name not in request.form:
        return None
    return request.form.get(name) == "on"


def form_pos(name: str, default: int):
    """
    Return 'auto' bila auto-layout aktif atau field kosong/berisi 'auto',
    selainnya kembalikan int.
    """
    if request.form.get("auto_layout") == "on":
        return "auto"
    raw = (request.form.get(name) or "").strip().lower()
    if raw in ("", "auto"):
        return "auto"
    try:
        return int(raw)
    except ValueError:
        return default


# ─── Routes ────────────────────────────────────────────────────────────────────
@app.route("/", methods=["GET"])
def index():
    return render_template("index.html", api_url=API_URL)


@app.route("/api/generate", methods=["POST"])
def generate():
    """
    Terima form-data dari UI, encode file → base64,
    teruskan ke FastAPI, simpan MP4 hasil, balas URL preview.
    """
    judul = (request.form.get("judul") or "").strip()
    isi = (request.form.get("isi") or "").strip()
    if not judul:
        return jsonify({"error": "Judul wajib diisi."}), 400
    if not isi:
        return jsonify({"error": "Isi wajib diisi."}), 400

    payload: dict = {
        "judul":              judul,
        "isi":                isi,
        "watermark":          form_str("watermark", "@username"),
        "duration":           form_int("duration", 7),
        "accent_color":       form_str("accent_color", "#FF0000"),
        "title_bg_color":     form_str("title_bg_color", "#FFFFFF"),
        "title_text_color":   form_str("title_text_color", "#000000"),
        "summary_text_color": form_str("summary_text_color", "#FFFFFF"),
        "canvas_bg_color":    form_str("canvas_bg_color", "#000000"),
        "image_x":            form_pos("image_x",   0),
        "image_y":            form_pos("image_y",   0),
        "title_x":            form_pos("title_x",   80),
        "title_y":            form_pos("title_y",   1250),
        "summary_x":          form_pos("summary_x", 80),
        "summary_y":          form_pos("summary_y", 1580),
    }

    title_font_size = form_optional_int("title_font_size")
    summary_font_size = form_optional_int("summary_font_size")
    title_style = form_optional_str("title_style")
    summary_style = form_optional_str("summary_style")
    summary_text_align = form_optional_str("summary_text_align")
    if title_font_size is not None:
        payload["title_font_size"] = title_font_size
    if summary_font_size is not None:
        payload["summary_font_size"] = summary_font_size
    if title_style is not None:
        payload["title_style"] = title_style
    if summary_style is not None:
        payload["summary_style"] = summary_style
    if summary_text_align is not None:
        payload["summary_text_align"] = summary_text_align

    summary_bg = form_optional_bool("summary_bg_enabled")
    isi_html = form_optional_bool("isi_html")
    summary_bg_padding = form_optional_int("summary_bg_padding")
    if summary_bg is not None:
        payload["summary_bg_enabled"] = summary_bg
    if isi_html is not None:
        payload["isi_html"] = isi_html
    if summary_bg_padding is not None:
        payload["summary_bg_padding"] = summary_bg_padding
    summary_bg_color = form_optional_str("summary_bg_color")
    if summary_bg_color is not None:
        payload["summary_bg_color"] = summary_bg_color

    bg_b64    = file_to_b64(request.files.get("bg_video"))
    audio_b64 = file_to_b64(request.files.get("audio"))
    image_b64 = file_to_b64(request.files.get("image"))
    if bg_b64:    payload["bg_video_b64"] = bg_b64
    if audio_b64: payload["audio_b64"]    = audio_b64
    if image_b64: payload["image_b64"]    = image_b64

    try:
        with httpx.Client(timeout=180) as client:
            resp = client.post(f"{API_URL}/generate-video", json=payload)
    except httpx.RequestError as e:
        return jsonify({"error": f"Tidak dapat terhubung ke API ({API_URL}): {e}"}), 502

    if resp.status_code != 200:
        return jsonify({
            "error":  f"API mengembalikan status {resp.status_code}",
            "detail": resp.text[:1000],
        }), resp.status_code

    data = resp.json()

    filename = f"video_{uuid.uuid4().hex}.mp4"
    out_path = OUTPUT_DIR / filename
    out_path.write_bytes(base64.b64decode(data["video_b64"]))

    return jsonify({
        "title":     data.get("title", ""),
        "summary":   data.get("summary", ""),
        "duration":  data.get("duration", payload["duration"]),
        "video_url": f"/static/outputs/{filename}",
        "size_mb":   round(out_path.stat().st_size / (1024 * 1024), 2),
    })


@app.route("/static/outputs/<path:filename>")
def serve_output(filename: str):
    return send_from_directory(OUTPUT_DIR, filename, conditional=True)


@app.errorhandler(413)
def too_large(_e):
    return jsonify({"error": f"Total upload melebihi batas {MAX_UPLOAD_MB} MB."}), 413


# ─── Entry Point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print(f"Flask UI  : http://{HOST}:{PORT}")
    print(f"API target: {API_URL}")
    debug = os.getenv("FLASK_DEBUG", "0") == "1"
    app.run(host=HOST, port=PORT, debug=debug)
