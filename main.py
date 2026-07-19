#!/usr/bin/env python3
"""
News Breaking Video API
======================
POST /generate-video  →  base64 MP4

Input  : judul, isi, base64 video BG, base64 audio, konfigurasi warna/posisi
Output : base64 MP4 + judul + ringkasan
"""

import asyncio
import base64
import binascii
import io
import json
import re
from dataclasses import dataclass
from html.parser import HTMLParser
import os
import shutil
import subprocess
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional, Union

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from PIL import Image, ImageDraw, ImageFilter, ImageFont
from pydantic import BaseModel, Field, field_validator

try:
    LANCZOS = Image.Resampling.LANCZOS
except AttributeError:
    LANCZOS = Image.LANCZOS

# ─── App ───────────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Validasi dependensi sistem saat startup."""
    if shutil.which("ffmpeg") is None:
        print(
            "PERINGATAN: `ffmpeg` tidak ditemukan di PATH. "
            "Endpoint /generate-video akan gagal sampai ffmpeg dipasang."
        )
    print(f"Default BG video: {DEFAULT_BG_VIDEO} "
          f"({'OK' if DEFAULT_BG_VIDEO.is_file() else 'tidak ditemukan'})")
    print(f"Default audio   : {DEFAULT_AUDIO} "
          f"({'OK' if DEFAULT_AUDIO.is_file() else 'tidak ditemukan'})")
    yield


app = FastAPI(
    title="News Breaking Video API",
    description="Ubah judul + isi → video editan 9:16 siap media sosial (base64 MP4)",
    version="1.0.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Konstanta ─────────────────────────────────────────────────────────────────
def _load_dotenv() -> None:
    env_path = Path(__file__).parent / ".env"
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        os.environ.setdefault(key.strip(), val.strip().strip("\"'"))


_load_dotenv()
DURATION_SEC   = 7
FPS            = 30
CANVAS_W       = 1080
CANVAS_H       = 1920
ARTICLE_IMG_W  = 850   # lebar foto artikel di canvas

FONT_BOLD       = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_ITALIC     = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"
FONT_REGULAR    = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

# ─── Aset Default ─────────────────────────────────────────────────────────────
# Dipakai bila request tidak menyertakan bg_video_b64 / audio_b64.
# Bisa dimatikan dengan env var BG_VIDEO_DEFAULT="" / AUDIO_DEFAULT="".
MEDIA_DIR = Path(__file__).parent / "media"
DEFAULT_BG_VIDEO = Path(os.getenv("BG_VIDEO_DEFAULT", str(MEDIA_DIR / "background-video.mp4")))
DEFAULT_AUDIO    = Path(os.getenv("AUDIO_DEFAULT",    str(MEDIA_DIR / "music.mp3")))

# ─── Skema Pydantic ────────────────────────────────────────────────────────────
class VideoRequest(BaseModel):
    # ── Wajib / opsional ──
    judul: Optional[str] = Field("", description="Judul berita / headline video (opsional; kosong = tanpa judul)")
    isi:   str = Field(..., description="Isi / ringkasan teks yang ditampilkan di video")

    # ── Media (opsional, base64 dengan/tanpa data-URL prefix) ──
    bg_video_b64: Optional[str] = Field(None, description="Video latar (MP4/WebM) di-encode base64")
    audio_b64:    Optional[str] = Field(None, description="Audio (MP3/WAV/AAC) di-encode base64")
    image_b64:    Optional[str] = Field(None, description="Gambar artikel (JPEG/PNG) di-encode base64")

    # ── Konfigurasi teks ──
    watermark:  str = Field("@username",  description="Teks watermark di bawah video")
    duration:   int = Field(7,            ge=3, le=60, description="Durasi video (detik)")

    # ── Font judul & isi (opsional — default sama seperti sebelumnya) ──
    title_font_size:   Optional[int] = Field(None, ge=12, le=120, description="Ukuran font judul (px); default 58")
    summary_font_size: Optional[int] = Field(None, ge=12, le=120, description="Ukuran font isi (px); default 36")
    title_style:       Optional[str]  = Field(None, description="Gaya font judul: regular|bold|italic|bold_italic; default bold")
    summary_style:     Optional[str]  = Field(None, description="Gaya font isi: regular|bold|italic|bold_italic; default italic")

    # ── Warna ──
    accent_color:       str = Field("#FF0000", description="Warna aksen (garis + gradasi)")
    title_bg_color:     str = Field("#FFFFFF", description="Warna kotak judul")
    title_text_color:   str = Field("#000000", description="Warna teks judul")
    summary_text_color: str = Field("#FFFFFF", description="Warna teks ringkasan")
    canvas_bg_color:    str = Field("#000000", description="Warna background (jika tanpa video)")

    # ── Kotak background isi & HTML (opsional) ──
    summary_bg_enabled: Optional[bool] = Field(None, description="Aktifkan kotak background di teks isi")
    summary_bg_color:   str = Field("#000000", description="Warna kotak background isi")
    summary_bg_padding: Optional[int] = Field(None, ge=0, le=120, description="Padding kotak isi (px); default 20")
    isi_html:           Optional[bool] = Field(None, description="Parse tag HTML pada isi (warna font, br, dll.)")
    summary_text_align: Optional[str] = Field(None, description="Perataan teks isi: left|center|right|justify; default left")

    # ── Posisi elemen (koordinat canvas 1080×1920; bisa int atau "auto") ──
    image_x:   Union[int, str] = Field("auto", description="Posisi X foto artikel — int atau 'auto'")
    image_y:   Union[int, str] = Field("auto", description="Posisi Y foto artikel — int atau 'auto'")
    title_x:   Union[int, str] = Field("auto", description="Posisi X kotak judul — int atau 'auto'")
    title_y:   Union[int, str] = Field("auto", description="Posisi Y kotak judul — int atau 'auto'")
    summary_x: Union[int, str] = Field("auto", description="Posisi X ringkasan — int atau 'auto'")
    summary_y: Union[int, str] = Field("auto", description="Posisi Y ringkasan — int atau 'auto'")

    @field_validator("judul", mode="before")
    @classmethod
    def _normalize_judul(cls, v):
        if v is None:
            return ""
        return str(v).strip()

    @field_validator("isi", mode="before")
    @classmethod
    def _normalize_isi(cls, v):
        if v is None or not str(v).strip():
            raise ValueError("isi wajib diisi")
        return str(v).strip()

    @field_validator("summary_text_align", mode="before")
    @classmethod
    def _normalize_summary_text_align(cls, v):
        if v is None or (isinstance(v, str) and not str(v).strip()):
            return None
        s = str(v).strip().lower()
        valid = {"left", "center", "right", "justify"}
        if s not in valid:
            raise ValueError(f"summary_text_align harus salah satu dari {sorted(valid)}, dapat: {v!r}")
        return s

    @field_validator("summary_bg_padding", mode="before")
    @classmethod
    def _normalize_summary_bg_padding(cls, v):
        if v is None or (isinstance(v, str) and not str(v).strip()):
            return None
        try:
            return int(v)
        except (TypeError, ValueError) as e:
            raise ValueError(f"summary_bg_padding harus int, dapat: {v!r}") from e

    @field_validator("summary_bg_enabled", "isi_html", mode="before")
    @classmethod
    def _normalize_optional_bool(cls, v):
        if v is None or (isinstance(v, str) and not str(v).strip()):
            return None
        if isinstance(v, bool):
            return v
        s = str(v).strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off"):
            return False
        raise ValueError(f"Harus boolean, dapat: {v!r}")

    @field_validator("title_font_size", "summary_font_size", mode="before")
    @classmethod
    def _normalize_font_size(cls, v, info):
        if v is None or (isinstance(v, str) and not str(v).strip()):
            return None
        try:
            return int(v)
        except (TypeError, ValueError) as e:
            raise ValueError(f"{info.field_name} harus int, dapat: {v!r}") from e

    @field_validator("title_style", "summary_style", mode="before")
    @classmethod
    def _normalize_style(cls, v, info):
        if v is None or (isinstance(v, str) and not str(v).strip()):
            return None
        s = str(v).strip().lower().replace("-", "_")
        valid = {"regular", "bold", "italic", "bold_italic"}
        if s not in valid:
            raise ValueError(f"{info.field_name} harus salah satu dari {sorted(valid)}, dapat: {v!r}")
        return s

    @field_validator("image_x", "image_y", "title_x", "title_y",
                     "summary_x", "summary_y", mode="before")
    @classmethod
    def _normalize_pos(cls, v):
        """Terima int, 'auto', atau string numerik ('100')."""
        if v is None:
            return "auto"
        if isinstance(v, str):
            s = v.strip().lower()
            if s in ("", "auto"):
                return "auto"
            try:
                return int(s)
            except ValueError as e:
                raise ValueError(f"Harus int atau 'auto', dapat: {v!r}") from e
        return int(v)


class VideoResponse(BaseModel):
    video_b64: str = Field(..., description="Video MP4 hasil di-encode base64")
    title:     str = Field(..., description="Judul dari input")
    summary:   str = Field(..., description="Isi dari input")
    mime:      str = Field("video/mp4")
    duration:  int


# ─── Utilitas ──────────────────────────────────────────────────────────────────
def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    """'#RRGGBB'  atau  '#RGB'  →  (r, g, b)"""
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def decode_b64(data: Optional[str]) -> Optional[bytes]:
    """Hapus prefix data-URL jika ada, lalu decode base64."""
    if not data:
        return None
    if isinstance(data, str):
        stripped = data.strip()
        if stripped.lower() in ("", "string", "number", "boolean", "integer"):
            return None
    if "," in data:
        data = data.split(",", 1)[1]
    try:
        return base64.b64decode(data, validate=False)
    except (ValueError, binascii.Error):
        return None


def probe_streams(path: Path) -> dict[str, bool]:
    """Deteksi stream video/audio di file media."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type",
        "-of",
        "json",
        str(path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError:
        return {"has_video": False, "has_audio": False}
    if result.returncode != 0:
        return {"has_video": False, "has_audio": False}
    try:
        data = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return {"has_video": False, "has_audio": False}
    types = {stream.get("codec_type") for stream in data.get("streams", [])}
    return {"has_video": "video" in types, "has_audio": "audio" in types}


def resolve_bg_video_path(req: VideoRequest, tmpdir: Path) -> Optional[Path]:
    if req.bg_video_b64:
        candidate = tmpdir / "bg_video.mp4"
        raw = decode_b64(req.bg_video_b64)
        if raw:
            candidate.write_bytes(raw)
            streams = probe_streams(candidate)
            if streams["has_video"]:
                return candidate
    if DEFAULT_BG_VIDEO.is_file() and probe_streams(DEFAULT_BG_VIDEO)["has_video"]:
        return DEFAULT_BG_VIDEO
    return None


def resolve_audio_path(req: VideoRequest, tmpdir: Path) -> Optional[Path]:
    if req.audio_b64:
        candidate = tmpdir / "audio"
        raw = decode_b64(req.audio_b64)
        if raw:
            candidate.write_bytes(raw)
            streams = probe_streams(candidate)
            if streams["has_audio"]:
                return candidate
    if DEFAULT_AUDIO.is_file() and probe_streams(DEFAULT_AUDIO)["has_audio"]:
        return DEFAULT_AUDIO
    return None


def load_font(size: int, bold: bool = False, italic: bool = False):
    """Muat font TrueType; fallback ke default bila file tidak ditemukan."""
    path = FONT_BOLD if bold else (FONT_ITALIC if italic else FONT_REGULAR)
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()


DEFAULT_TITLE_FONT_SIZE   = 58
DEFAULT_SUMMARY_FONT_SIZE = 36
DEFAULT_TITLE_STYLE       = "bold"
DEFAULT_SUMMARY_STYLE       = "italic"
DEFAULT_SUMMARY_TEXT_ALIGN  = "left"
DEFAULT_SUMMARY_BG_PADDING  = 20
SUMMARY_BG_ALPHA          = 210
TITLE_LINE_HEIGHT_RATIO   = 75 / 58
SUMMARY_LINE_HEIGHT_RATIO = 50 / 36
SUMMARY_MARGIN_X          = 80
SUMMARY_TEXT_MAX_W        = CANVAS_W - 200

NAMED_COLORS = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "red": (255, 0, 0),
    "green": (0, 128, 0),
    "blue": (0, 0, 255),
    "yellow": (255, 255, 0),
    "orange": (255, 165, 0),
    "purple": (128, 0, 128),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
}


def summary_bg_enabled(req: VideoRequest) -> bool:
    return bool(req.summary_bg_enabled)


def summary_bg_padding(req: VideoRequest) -> int:
    if req.summary_bg_padding is not None:
        return req.summary_bg_padding
    return DEFAULT_SUMMARY_BG_PADDING


def isi_html_enabled(req: VideoRequest) -> bool:
    return bool(req.isi_html)


def resolve_summary_text_align(req: VideoRequest) -> str:
    if req.summary_text_align is not None:
        return req.summary_text_align
    return DEFAULT_SUMMARY_TEXT_ALIGN


def parse_color_value(value: str) -> tuple[int, int, int]:
    """Parse warna dari #hex, rgb(), atau nama CSS."""
    raw = (value or "").strip()
    if not raw:
        return (255, 255, 255)
    lower = raw.lower()
    if lower in NAMED_COLORS:
        return NAMED_COLORS[lower]
    if lower.startswith("#"):
        return hex_to_rgb(lower)
    rgb_match = re.match(
        r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)",
        lower,
    )
    if rgb_match:
        return tuple(int(rgb_match.group(i)) for i in range(1, 4))
    return hex_to_rgb(raw) if raw.startswith("#") else NAMED_COLORS.get(lower, (255, 255, 255))


def parse_css_color(style: str) -> tuple[int, int, int]:
    match = re.search(r"color\s*:\s*([^;]+)", style, re.IGNORECASE)
    if match:
        return parse_color_value(match.group(1).strip())
    return parse_color_value(style)


@dataclass
class TextRun:
    text: str
    color: tuple[int, int, int]
    bold: bool = False
    italic: bool = False


class InlineHtmlParser(HTMLParser):
    """Parser HTML inline sederhana untuk teks isi (warna, br, bold/italic)."""

    def __init__(self, default_color: tuple[int, int, int]):
        super().__init__(convert_charrefs=True)
        self.runs: list[TextRun] = []
        self.stack: list[dict] = [{
            "color": default_color,
            "bold": False,
            "italic": False,
        }]

    def _style(self) -> dict:
        return self.stack[-1]

    def _emit(self, text: str) -> None:
        if not text:
            return
        style = self._style()
        self.runs.append(TextRun(
            text=text,
            color=style["color"],
            bold=style["bold"],
            italic=style["italic"],
        ))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag == "br":
            self._emit("\n")
            return

        style = {**self._style()}
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if tag in ("b", "strong"):
            style["bold"] = True
        elif tag in ("i", "em"):
            style["italic"] = True
        elif tag == "font":
            if "color" in attr_map:
                style["color"] = parse_color_value(attr_map["color"])
        elif tag == "span":
            if "style" in attr_map:
                style["color"] = parse_css_color(attr_map["style"])
            elif "color" in attr_map:
                style["color"] = parse_color_value(attr_map["color"])

        if tag in ("font", "span", "b", "strong", "i", "em"):
            self.stack.append(style)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "br":
            return
        if tag in ("font", "span", "b", "strong", "i", "em") and len(self.stack) > 1:
            self.stack.pop()

    def handle_data(self, data: str) -> None:
        self._emit(data)


def parse_isi_html(text: str, default_color: tuple[int, int, int]) -> list[TextRun]:
    parser = InlineHtmlParser(default_color)
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        return [TextRun(text=text, color=default_color)]
    if not parser.runs:
        return [TextRun(text="", color=default_color)]
    return parser.runs


def _summary_base_style(req: VideoRequest) -> tuple[bool, bool]:
    style = req.summary_style if req.summary_style is not None else DEFAULT_SUMMARY_STYLE
    return parse_text_style(style)


def _run_font(req: VideoRequest, run: TextRun, font_size: int):
    base_bold, base_italic = _summary_base_style(req)
    return load_font(
        font_size,
        bold=base_bold or run.bold,
        italic=base_italic or run.italic,
    )


def _tokenize_runs(runs: list[TextRun]) -> list[TextRun]:
    tokens: list[TextRun] = []
    for run in runs:
        if not run.text:
            continue
        for part in re.split(r"(\s+|\n)", run.text):
            if part:
                tokens.append(TextRun(part, run.color, run.bold, run.italic))
    return tokens


def wrap_styled_runs(
    draw: ImageDraw.ImageDraw,
    runs: list[TextRun],
    req: VideoRequest,
    max_px: int,
) -> list[list[TextRun]]:
    font_size = req.summary_font_size if req.summary_font_size is not None else DEFAULT_SUMMARY_FONT_SIZE
    tokens = _tokenize_runs(runs)
    lines: list[list[TextRun]] = []
    current: list[TextRun] = []
    current_w = 0.0

    def flush_line() -> None:
        nonlocal current, current_w
        trimmed = list(current)
        while trimmed and trimmed[-1].text.isspace() and "\n" not in trimmed[-1].text:
            trimmed.pop()
        lines.append(trimmed)
        current = []
        current_w = 0.0

    for tok in tokens:
        if "\n" in tok.text:
            flush_line()
            continue
        font = _run_font(req, tok, font_size)
        w = draw.textlength(tok.text, font=font)
        if tok.text.isspace():
            if current and current_w + w <= max_px:
                current.append(tok)
                current_w += w
            continue
        if current and current_w + w > max_px:
            flush_line()
        current.append(tok)
        current_w += w

    flush_line()
    return lines or [[TextRun("", hex_to_rgb(req.summary_text_color))]]


def measure_summary_lines(
    summary: str,
    req: VideoRequest,
    font,
    max_w: int,
) -> int:
    if not summary or not summary.strip():
        return 0
    tmp = Image.new("RGBA", (1, 1))
    draw = ImageDraw.Draw(tmp)
    if isi_html_enabled(req):
        default_color = hex_to_rgb(req.summary_text_color)
        runs = parse_isi_html(summary, default_color)
        return len(wrap_styled_runs(draw, runs, req, max_w))
    return len(wrap_text_lines(draw, summary, font, max_w))


def summary_block_height(n_lines: int, line_h: int, req: VideoRequest) -> int:
    if n_lines <= 0:
        return 0
    pad = summary_bg_padding(req) if summary_bg_enabled(req) else 0
    return n_lines * line_h + pad * 2


def _measure_line_width(
    draw: ImageDraw.ImageDraw,
    line_runs: list[TextRun],
    req: VideoRequest,
    font_size: int,
) -> float:
    total = 0.0
    for run in line_runs:
        if run.text:
            total += draw.textlength(run.text, font=_run_font(req, run, font_size))
    return total


def _count_justify_spaces(line_runs: list[TextRun]) -> int:
    count = 0
    for i, run in enumerate(line_runs):
        if not run.text or not run.text.isspace() or "\n" in run.text:
            continue
        has_word_before = any(
            line_runs[j].text and not line_runs[j].text.isspace()
            for j in range(i)
        )
        has_word_after = any(
            line_runs[j].text and not line_runs[j].text.isspace()
            for j in range(i + 1, len(line_runs))
        )
        if has_word_before and has_word_after:
            count += 1
    return count


def _line_start_x(
    align: str,
    area_x: int,
    area_w: float,
    line_w: float,
) -> float:
    if align == "center":
        return area_x + max(0.0, (area_w - line_w) / 2)
    if align == "right":
        return area_x + max(0.0, area_w - line_w)
    return float(area_x)


def draw_summary_text(
    draw: ImageDraw.ImageDraw,
    summary: str,
    req: VideoRequest,
    summary_x: int,
    summary_y: int,
    line_h: int,
    max_w: int,
    text_area_x: int | None = None,
    text_area_w: int | None = None,
) -> int:
    """Render teks isi; kembalikan jumlah baris."""
    summary_txt = hex_to_rgb(req.summary_text_color)
    font_size = req.summary_font_size if req.summary_font_size is not None else DEFAULT_SUMMARY_FONT_SIZE
    align = resolve_summary_text_align(req)
    area_x = summary_x if text_area_x is None else text_area_x
    area_w = float(max_w if text_area_w is None else text_area_w)

    if isi_html_enabled(req):
        runs = parse_isi_html(summary, summary_txt)
        lines = wrap_styled_runs(draw, runs, req, max_w)
    else:
        font = load_font(
            font_size,
            *_summary_base_style(req),
        )
        plain_lines = wrap_text_lines(draw, summary, font, max_w)
        lines = [
            [TextRun(part, summary_txt) for part in re.split(r"(\s+)", line) if part]
            for line in plain_lines
        ]

    for i, line_runs in enumerate(lines):
        ty = summary_y + i * line_h
        line_w = _measure_line_width(draw, line_runs, req, font_size)
        is_last = i == len(lines) - 1
        use_justify = align == "justify" and not is_last and len(lines) > 1
        effective_align = "left" if use_justify else align
        cx = _line_start_x(effective_align, area_x, area_w, line_w)
        extra_per_space = 0.0
        if use_justify:
            space_count = _count_justify_spaces(line_runs)
            extra = area_w - line_w
            if space_count > 0 and extra > 0:
                extra_per_space = extra / space_count

        for run in line_runs:
            if not run.text:
                continue
            font = _run_font(req, run, font_size)
            draw.text((cx + 2, ty + 2), run.text, font=font, fill=(0, 0, 0, 140))
            draw.text((cx, ty), run.text, font=font, fill=(*run.color, 255))
            advance = draw.textlength(run.text, font=font)
            if use_justify and run.text.isspace() and "\n" not in run.text:
                advance += extra_per_space
            cx += advance

    return len(lines)


def parse_text_style(style: str) -> tuple[bool, bool]:
    s = (style or "regular").strip().lower().replace("-", "_")
    return s in ("bold", "bold_italic"), s in ("italic", "bold_italic")


def line_height_for_font(font_size: int, ratio: float) -> int:
    return max(1, int(round(font_size * ratio)))


def resolve_title_font(req: VideoRequest) -> tuple[object, int, int, str]:
    size = req.title_font_size if req.title_font_size is not None else DEFAULT_TITLE_FONT_SIZE
    style = req.title_style if req.title_style is not None else DEFAULT_TITLE_STYLE
    bold, italic = parse_text_style(style)
    return load_font(size, bold=bold, italic=italic), line_height_for_font(size, TITLE_LINE_HEIGHT_RATIO), size, style


def resolve_summary_font(req: VideoRequest) -> tuple[object, int, int, str]:
    size = req.summary_font_size if req.summary_font_size is not None else DEFAULT_SUMMARY_FONT_SIZE
    style = req.summary_style if req.summary_style is not None else DEFAULT_SUMMARY_STYLE
    bold, italic = parse_text_style(style)
    return load_font(size, bold=bold, italic=italic), line_height_for_font(size, SUMMARY_LINE_HEIGHT_RATIO), size, style


def wrap_text_lines(draw: ImageDraw.ImageDraw, text: str, font, max_px: int) -> list[str]:
    """Word-wrap teks agar masuk dalam max_px."""
    words = text.split()
    lines, buf = [], ""
    for word in words:
        test = f"{buf} {word}".strip()
        if draw.textlength(test, font=font) <= max_px:
            buf = test
        else:
            if buf:
                lines.append(buf)
            buf = word
    if buf:
        lines.append(buf)
    return lines or [""]


# ─── Auto Layout ───────────────────────────────────────────────────────────────
# Konstanta tata letak. Diatur supaya gambar terpusat, judul+ringkasan tidak
# masuk ke area watermark di bawah, dan tidak tumpang tindih.
SAFE_TOP        = 80     # margin atas
SAFE_BOTTOM     = 200    # margin bawah (watermark di y=1840, progress bar di y=1904)
GAP_IMG_TITLE   = 60     # jarak gambar → kotak judul (sudah termasuk garis aksen)
GAP_TITLE_SUM   = 50     # jarak kotak judul → ringkasan
MIN_IMG_HEIGHT  = 380    # batas bawah saat auto-resize gambar agar konten muat

TITLE_PADDING   = 40


def _measure_wrap_lines(text: str, font, max_w: int) -> int:
    """Hitung jumlah baris setelah word-wrap (tanpa render)."""
    if not text or not text.strip():
        return 0
    tmp = Image.new("RGBA", (1, 1))
    return len(wrap_text_lines(ImageDraw.Draw(tmp), text, font, max_w))


def _measure_article_image(article_image_bytes: Optional[bytes]) -> tuple[int, int]:
    """Hitung (iw, ih) gambar artikel pada lebar ARTICLE_IMG_W."""
    if not article_image_bytes:
        return 0, 0
    try:
        img = Image.open(io.BytesIO(article_image_bytes))
        if img.width <= 0 or img.height <= 0:
            return 0, 0
        aspect = img.width / img.height
        iw = ARTICLE_IMG_W
        ih = max(1, int(iw / aspect))
        return iw, ih
    except Exception:
        return 0, 0


def compute_layout(
    article_image_bytes: Optional[bytes],
    title: str,
    summary: str,
    req: VideoRequest,
) -> dict:
    """
    Susun posisi elemen secara seimbang & tidak tumpang tindih.
    Field req yang bernilai "auto" akan diisi otomatis; selainnya dihormati.
    """
    W, H = CANVAS_W, CANVAS_H

    iw, ih = _measure_article_image(article_image_bytes)

    font_title, title_line_h, _, _ = resolve_title_font(req)
    font_summary, summary_line_h, _, _ = resolve_summary_font(req)

    n_title   = _measure_wrap_lines(title, font_title, W - 200)
    n_summary = measure_summary_lines(summary, req, font_summary, SUMMARY_TEXT_MAX_W)
    title_box_h = (n_title * title_line_h + TITLE_PADDING * 2) if n_title else 0
    summary_h   = summary_block_height(n_summary, summary_line_h, req)

    def total_height(image_h: int) -> int:
        h, prev = 0, None
        for kind, val in [("img", image_h), ("title", title_box_h), ("sum", summary_h)]:
            if val <= 0:
                continue
            if prev is not None:
                h += GAP_IMG_TITLE if prev == "img" else GAP_TITLE_SUM
            h += val
            prev = kind
        return h

    avail_h = H - SAFE_TOP - SAFE_BOTTOM
    total_h = total_height(ih)

    # Skala gambar artikel turun bila konten kepenuhan
    if total_h > avail_h and ih > 0:
        non_image_h = total_h - ih
        target_image_h = max(MIN_IMG_HEIGHT, avail_h - non_image_h)
        if target_image_h < ih:
            scale = target_image_h / ih
            iw = max(1, int(iw * scale))
            ih = target_image_h
            total_h = total_height(ih)

    start_y = SAFE_TOP + max(0, (avail_h - total_h) // 2)

    cur_y = start_y
    auto_image_y = 0
    auto_title_y = 0
    auto_summary_y = 0
    prev = None

    if ih > 0:
        auto_image_y = cur_y
        cur_y += ih
        prev = "img"
    if title_box_h > 0:
        if prev is not None:
            cur_y += GAP_IMG_TITLE if prev == "img" else GAP_TITLE_SUM
        auto_title_y = cur_y
        cur_y += title_box_h
        prev = "title"
    if summary_h > 0:
        if prev is not None:
            cur_y += GAP_TITLE_SUM if prev == "title" else GAP_IMG_TITLE
        auto_summary_y = cur_y

    auto = {
        "image_x":   max(0, (W - iw) // 2) if iw > 0 else 0,
        "image_y":   auto_image_y,
        "title_x":   80,
        "title_y":   auto_title_y,
        "summary_x": 80,
        "summary_y": auto_summary_y,
    }

    def resolve(name: str) -> int:
        v = getattr(req, name)
        if isinstance(v, str) and v.strip().lower() == "auto":
            return auto[name]
        return int(v)

    return {
        "image_x":   resolve("image_x"),
        "image_y":   resolve("image_y"),
        "image_w":   iw,
        "image_h":   ih,
        "title_x":   resolve("title_x"),
        "title_y":   resolve("title_y"),
        "summary_x": resolve("summary_x"),
        "summary_y": resolve("summary_y"),
    }


# ─── Render overlay (PNG transparan 1080×1920) ─────────────────────────────────
def render_overlay(
    article_image_bytes: Optional[bytes],
    title: str,
    summary: str,
    req: VideoRequest,
    layout: dict,
) -> Image.Image:
    """
    Buat gambar PNG RGBA (foto, gradient, garis, kotak judul, ringkasan, watermark).
    """
    W, H = CANVAS_W, CANVAS_H
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay, "RGBA")

    accent     = hex_to_rgb(req.accent_color)
    title_bg   = hex_to_rgb(req.title_bg_color)
    title_txt  = hex_to_rgb(req.title_text_color)

    # ── 1. Foto Artikel ───────────────────────────────────────────────────
    iw = int(layout.get("image_w", 0))
    ih = int(layout.get("image_h", 0))
    img_x = int(layout["image_x"])
    img_y = int(layout["image_y"])
    if article_image_bytes and iw > 0 and ih > 0:
        try:
            img = Image.open(io.BytesIO(article_image_bytes)).convert("RGBA")
            if img.width > 0 and img.height > 0:
                img = img.resize((iw, ih), LANCZOS)

                shadow_size = (iw + 60, ih + 60)
                shadow = Image.new("RGBA", shadow_size, (0, 0, 0, 0))
                sd = ImageDraw.Draw(shadow)
                sd.rectangle([30, 30, iw + 30, ih + 30], fill=(0, 0, 0, 130))
                shadow = shadow.filter(ImageFilter.GaussianBlur(20))

                sx = img_x - 30
                sy = img_y - 30
                overlay.alpha_composite(shadow, (max(sx, 0), max(sy, 0)))
                overlay.alpha_composite(img, (img_x, img_y))
        except Exception:
            pass  # lanjut tanpa gambar bila error

    # ── 2. Gradient Overlay ────────────────────────────────────────────────
    # Mereplikasi logika gradient JS (multi-stop):
    #   stop 0   → alpha 0.00
    #   stop 0.3 → alpha 0.60
    #   stop 0.7 → alpha 0.95
    #   stop 1   → alpha 1.00
    # Trik cepat: bangun kolom 1×grad_h lalu resize ke W×grad_h (O(grad_h) bukan O(W*grad_h)).
    grad_start_y = int(H * 0.5)
    grad_h = H - grad_start_y
    r, g, b = accent

    column_pixels = []
    for y in range(grad_h):
        t = y / max(grad_h - 1, 1)
        if t < 0.3:
            alpha = (t / 0.3) * 0.6
        elif t < 0.7:
            alpha = 0.6 + (t - 0.3) / 0.4 * 0.35
        else:
            alpha = 0.95 + (t - 0.7) / 0.3 * 0.05
        column_pixels.append((r, g, b, min(255, int(255 * alpha))))

    column = Image.new("RGBA", (1, grad_h))
    column.putdata(column_pixels)
    gradient = column.resize((W, grad_h), Image.NEAREST)
    overlay.alpha_composite(gradient, (0, grad_start_y))

    # ── 3. Garis Aksen + Kotak Judul ───────────────────────────────────────
    title_x = int(layout["title_x"])
    title_y = int(layout["title_y"])
    if title.strip():
        # Garis aksen di atas kotak judul
        lx, ly = title_x, title_y - 15
        draw.rectangle(
            [lx, ly, lx + (W - 160), ly + 12],
            fill=(*accent, 255),
        )

        font_title, title_line_h, _, _ = resolve_title_font(req)
        title_lines = wrap_text_lines(draw, title, font_title, W - 200)
        box_h = len(title_lines) * title_line_h + TITLE_PADDING * 2
        box_w = W - 160

        draw.rectangle(
            [title_x, title_y, title_x + box_w, title_y + box_h],
            fill=(*title_bg, 255),
        )
        for i, line in enumerate(title_lines):
            ty = title_y + TITLE_PADDING + i * title_line_h
            draw.text((title_x + TITLE_PADDING, ty), line, font=font_title, fill=(*title_txt, 255))

    # ── 4. Teks Ringkasan ──────────────────────────────────────────────────
    summary_x = int(layout["summary_x"])
    summary_y = int(layout["summary_y"])
    if summary.strip():
        font_summary, summary_line_h, _, _ = resolve_summary_font(req)
        pad = summary_bg_padding(req) if summary_bg_enabled(req) else 0
        max_w = SUMMARY_TEXT_MAX_W
        summary_box_w = W - summary_x - SUMMARY_MARGIN_X
        n_lines = measure_summary_lines(summary, req, font_summary, max_w)
        block_h = summary_block_height(n_lines, summary_line_h, req)
        text_y = summary_y + pad
        text_area_x = summary_x + pad if pad else None
        text_area_w = max(1, summary_box_w - pad * 2) if pad else None

        if summary_bg_enabled(req):
            summary_bg = hex_to_rgb(req.summary_bg_color)
            draw.rectangle(
                [summary_x, summary_y, summary_x + summary_box_w, summary_y + block_h],
                fill=(*summary_bg, SUMMARY_BG_ALPHA),
            )

        draw_summary_text(
            draw, summary, req, summary_x, text_y, summary_line_h, max_w,
            text_area_x=text_area_x,
            text_area_w=text_area_w,
        )

    # ── 5. Watermark ───────────────────────────────────────────────────────
    font_wm = load_font(32, bold=True)
    wm_w = draw.textlength(req.watermark, font=font_wm)
    wm_x = int((W - wm_w) / 2)
    wm_y = H - 80
    draw.text((wm_x + 2, wm_y + 2), req.watermark, font=font_wm, fill=(0, 0, 0, 150))
    draw.text((wm_x, wm_y), req.watermark, font=font_wm, fill=(255, 255, 255, 255))

    return overlay


# ─── Komposisi Video dengan FFmpeg ─────────────────────────────────────────────
def compose_video(
    overlay_path: Path,
    bg_video_path: Optional[Path],
    audio_path: Optional[Path],
    canvas_bg: str,
    output_path: Path,
    duration: int = DURATION_SEC,
    fps: int = FPS,
) -> None:
    """
    Komposes video akhir:
      Input 0  : video latar (atau warna solid)
      Input 1  : overlay PNG (RGBA)
      Input 2* : audio (opsional)

    Filter:
      • Scale + crop video latar ke 1080×1920
      • Composite overlay dengan alpha
      • Progress bar putih (kiri → kanan, mengikuti durasi)
    """
    W, H = CANVAS_W, CANVAS_H
    r, g, b = hex_to_rgb(canvas_bg)
    bg_hex = f"0x{r:02x}{g:02x}{b:02x}"

    pb_h = 16
    pb_y = H - pb_h
    bar_end_y = pb_y + pb_h - 1

    # ── Bangun argumen input ──────────────────────────────────────────────
    inputs: list[str] = []
    if bg_video_path:
        inputs += ["-stream_loop", "-1", "-t", str(duration), "-i", str(bg_video_path)]
    else:
        inputs += [
            "-f", "lavfi",
            "-i", f"color=c={bg_hex}:s={W}x{H}:r={fps}:d={duration}",
        ]
    inputs += ["-i", str(overlay_path)]
    overlay_idx = 1

    if audio_path:
        inputs += ["-i", str(audio_path)]
        audio_idx = 2
    else:
        audio_idx = None

    # ── Bangun filter_complex ─────────────────────────────────────────────
    filters: list[str] = []

    # Scale + crop video latar agar persis 1080×1920
    if bg_video_path:
        filters.append(
            f"[0:v]"
            f"scale='if(gt(iw/ih,{W}/{H}),{H}*iw/ih,{W})':"
            f"'if(gt(iw/ih,{W}/{H}),{H},{W}*ih/iw)',"
            f"crop={W}:{H},"
            f"setpts=PTS-STARTPTS[bg]"
        )
    else:
        filters.append("[0:v]setpts=PTS-STARTPTS[bg]")

    # Composite overlay
    filters.append(f"[bg][{overlay_idx}:v]overlay=0:0:format=auto[comp]")

    # Progress bar putih: lebar bertambah kiri → kanan (geq agar animasi per-frame)
    bar_cond = f"between(Y,{pb_y},{bar_end_y})*lte(X,{W}*T/{duration})"
    filters.append(
        f"[comp]geq="
        f"r='if({bar_cond},255,r(X,Y))':"
        f"g='if({bar_cond},255,g(X,Y))':"
        f"b='if({bar_cond},255,b(X,Y))'"
        f"[out]"
    )

    filter_str = ";".join(filters)

    # ── Susun perintah FFmpeg ─────────────────────────────────────────────
    cmd = ["ffmpeg", "-y"] + inputs + [
        "-filter_complex", filter_str,
        "-map", "[out]",
    ]

    if audio_idx is not None:
        cmd += [
            "-map", f"{audio_idx}:a",
            "-c:a", "aac",
            "-b:a", "192k",
            "-shortest",
        ]
    else:
        cmd += ["-an"]

    cmd += [
        "-c:v",     "libx264",
        "-preset",  "fast",
        "-crf",     "23",
        "-pix_fmt", "yuv420p",
        "-t",       str(duration),
        "-r",       str(fps),
        str(output_path),
    ]

    if shutil.which("ffmpeg") is None:
        raise RuntimeError(
            "Perintah `ffmpeg` tidak ditemukan di PATH. "
            "Pasang dulu (mis. `sudo apt install ffmpeg`)."
        )

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except FileNotFoundError as e:
        raise RuntimeError(f"Gagal menjalankan ffmpeg: {e}") from e

    if result.returncode != 0:
        raise RuntimeError(f"FFmpeg gagal:\n{result.stderr[-2000:]}")


# ─── Endpoint Utama ────────────────────────────────────────────────────────────
@app.post("/generate-video", response_model=VideoResponse, summary="Buat video dari judul dan isi")
async def generate_video(req: VideoRequest):
    """
    ## Alur Proses
    1. **Judul & isi** → diambil langsung dari JSON input
    2. **Gambar** → dari `image_b64` jika disuplai
    3. **Auto Layout** → hitung posisi gambar/judul/ringkasan agar proporsional
       (field posisi bernilai `"auto"` akan dihitung; nilai int akan dihormati)
    4. **PIL** → render overlay PNG (foto, gradient, judul, ringkasan, watermark)
    5. **FFmpeg** → composite overlay + progress bar + video/warna BG + audio
    6. Return **base64 MP4**
    """

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)

        bg_video_path = resolve_bg_video_path(req, tmpdir)
        audio_path = resolve_audio_path(req, tmpdir)

        title = req.judul or ""
        summary = req.isi
        image_bytes = decode_b64(req.image_b64)
        layout = compute_layout(image_bytes, title, summary, req)

        # Render overlay ─────────────────────────────────────────────────────
        overlay_img = render_overlay(image_bytes, title, summary, req, layout)

        # Komposisi video ─────────────────────────────────────────────────────
        overlay_path = tmpdir / "overlay.png"
        overlay_img.save(str(overlay_path), "PNG")

        output_path = tmpdir / "output.mp4"

        # Jalankan ffmpeg di thread agar tidak blokir event loop
        try:
            await asyncio.to_thread(
                compose_video,
                overlay_path,
                bg_video_path,
                audio_path,
                req.canvas_bg_color,
                output_path,
                req.duration,
                FPS,
            )
        except RuntimeError as e:
            raise HTTPException(422, str(e)) from e

        video_b64 = base64.b64encode(output_path.read_bytes()).decode()

    return VideoResponse(
        video_b64=video_b64,
        title=title,
        summary=summary,
        duration=req.duration,
    )


# ─── Health Check ──────────────────────────────────────────────────────────────
@app.get("/", tags=["health"])
def root():
    return {
        "status":          "ok",
        "service":         "News Breaking Video API v1.0",
        "ffmpeg":          shutil.which("ffmpeg") or "NOT INSTALLED",
        "default_bg_video": str(DEFAULT_BG_VIDEO) if DEFAULT_BG_VIDEO.is_file() else None,
        "default_audio":   str(DEFAULT_AUDIO)    if DEFAULT_AUDIO.is_file()    else None,
        "endpoints": {
            "POST /generate-video": "Buat video dari judul dan isi",
            "GET  /docs":           "Swagger UI interaktif",
        },
    }


# ─── Entry Point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import uvicorn
    host = os.getenv("UVICORN_HOST", "0.0.0.0")
    port = int(os.getenv("UVICORN_PORT", "8001"))
    # Auto-reload hanya saat development (UVICORN_RELOAD=1).
    # Di systemd jangan aktifkan reload — pakai `systemctl restart` saja.
    reload = os.getenv("UVICORN_RELOAD", "0") == "1"
    uvicorn.run("main:app", host=host, port=port, reload=reload)
