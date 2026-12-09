"""Pure-Python stdlib vector PDF 1.4 exporter for Slate lecture decks.

Produces crisp, infinitely zoomable vector PDFs with:
- Active theme background (Slate / Chalkboard / Midnight / Paper) OR print-friendly Paper mode
- Optional per-page slide image backdrops (JPEG DCTDecode & PNG FlateDecode)
- Ruling templates (Blank / Ruled / Dots / Graph)
- Layered strokes: translucent highlighters underneath, pen/marker/pencil crisply on top
- Subtle page numbers in the bottom-right corner
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import Any

from .image_utils import decode_png_rgb as _decode_png_rgb
from .model import BoardState
from .storage import SessionStore


def _pdf_str(text: str) -> bytes:
    """Encode a PDF string literal (UTF-16BE with BOM if non-ASCII, else escaped ASCII)."""
    if all(32 <= ord(c) <= 126 for c in text):
        esc = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        return f"({esc})".encode("ascii")
    raw = b"\xfe\xff" + text.encode("utf-16-be")
    return b"<" + raw.hex().encode("ascii") + b">"


def _chalkify_rgb(rgb: bytes, bg_rgb: tuple[float, float, float]) -> bytes:
    """Invert white-paper slides to blend seamlessly onto a dark blackboard while preserving hue."""
    bg_r = int(round(bg_rgb[0] * 255))
    bg_g = int(round(bg_rgb[1] * 255))
    bg_b = int(round(bg_rgb[2] * 255))
    mv = memoryview(rgb)
    out = bytearray(len(rgb))
    for i in range(0, len(rgb), 3):
        r, g, b = mv[i], mv[i + 1], mv[i + 2]
        lum = (77 * r + 150 * g + 29 * b) >> 8
        inv_lum = 255 - lum
        # Hue-preserving luminance inversion (black -> white, white -> 0, colors keep hue)
        delta = inv_lum - lum
        nr = max(0, min(255, r + delta))
        ng = max(0, min(255, g + delta))
        nb = max(0, min(255, b + delta))
        # Screen-blend gently onto dark theme background
        out[i] = min(255, bg_r + ((nr * (255 - bg_r)) >> 8))
        out[i + 1] = min(255, bg_g + ((ng * (255 - bg_g)) >> 8))
        out[i + 2] = min(255, bg_b + ((nb * (255 - bg_b)) >> 8))
    return bytes(out)


def _tint_latex_png_rgb(
    data: bytes, tint_rgb: tuple[float, float, float], bg_rgb: tuple[float, float, float]
) -> tuple[int, int, bytes] | None:
    """Decode an RGBA LaTeX snippet PNG, tinting its ink to the active PDF theme color."""
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    # Decode onto black & white to recover exact alpha mask cleanly, or tint directly via RGBA
    dec_white = _decode_png_rgb(data, (1.0, 1.0, 1.0))
    dec_black = _decode_png_rgb(data, (0.0, 0.0, 0.0))
    if not dec_white or not dec_black:
        return None
    w, h, w_rgb = dec_white
    _, _, b_rgb = dec_black
    tr = int(round(tint_rgb[0] * 255))
    tg = int(round(tint_rgb[1] * 255))
    tb = int(round(tint_rgb[2] * 255))
    br = int(round(bg_rgb[0] * 255))
    bg = int(round(bg_rgb[1] * 255))
    bb = int(round(bg_rgb[2] * 255))
    out = bytearray(len(w_rgb))
    for i in range(0, len(w_rgb), 3):
        # alpha = 255 - (white_comp - black_comp)
        a = max(0, min(255, 255 - (w_rgb[i] - b_rgb[i])))
        inv = 255 - a
        out[i] = (tr * a + br * inv) // 255
        out[i + 1] = (tg * a + bg * inv) // 255
        out[i + 2] = (tb * a + bb * inv) // 255
    return w, h, bytes(out)

# Mirror ink_engine.js curated themes (0..1 RGB floats)
PDF_THEMES: dict[str, dict[str, Any]] = {
    "slate": {
        "bg": (0x15 / 255, 0x18 / 255, 0x1E / 255),
        "grid": (0.28, 0.30, 0.34),
        "page_num": (0.58, 0.62, 0.69),
        "hi_alpha": 0.28,
        "palette": [
            (0xF2 / 255, 0xEF / 255, 0xE6 / 255),
            (0x7C / 255, 0xC4 / 255, 0xFA / 255),
            (0xF9 / 255, 0xCF / 255, 0x6B / 255),
            (0xF8 / 255, 0x83 / 255, 0x79 / 255),
            (0x72 / 255, 0xE3 / 255, 0xB4 / 255),
        ],
    },
    "chalkboard": {
        "bg": (0x15 / 255, 0x2D / 255, 0x25 / 255),
        "grid": (0.24, 0.38, 0.33),
        "page_num": (0.60, 0.72, 0.67),
        "hi_alpha": 0.27,
        "palette": [
            (0xF5 / 255, 0xF2 / 255, 0xE6 / 255),
            (0x8A / 255, 0xD0 / 255, 0xFF / 255),
            (0xFF / 255, 0xE0 / 255, 0x7D / 255),
            (0xFF / 255, 0x91 / 255, 0x88 / 255),
            (0x8E / 255, 0xF0 / 255, 0xB8 / 255),
        ],
    },
    "midnight": {
        "bg": (0x0F / 255, 0x17 / 255, 0x2A / 255),
        "grid": (0.22, 0.29, 0.42),
        "page_num": (0.58, 0.65, 0.76),
        "hi_alpha": 0.28,
        "palette": [
            (0xF8 / 255, 0xFA / 255, 0xFC / 255),
            (0x60 / 255, 0xA5 / 255, 0xFA / 255),
            (0xFB / 255, 0xBF / 255, 0x24 / 255),
            (0xFB / 255, 0x71 / 255, 0x85 / 255),
            (0x34 / 255, 0xD3 / 255, 0x99 / 255),
        ],
    },
    "paper": {
        "bg": (0xFA / 255, 0xF7 / 255, 0xF0 / 255),
        "grid": (0.86, 0.85, 0.83),
        "page_num": (0.45, 0.48, 0.54),
        "hi_alpha": 0.24,
        "palette": [
            (0x1B / 255, 0x1F / 255, 0x27 / 255),
            (0x1D / 255, 0x4E / 255, 0xD8 / 255),
            (0xB4 / 255, 0x53 / 255, 0x09 / 255),
            (0xBE / 255, 0x12 / 255, 0x3C / 255),
            (0x0F / 255, 0x76 / 255, 0x6E / 255),
        ],
    },
}


def _norm_to_pdf(nx: float, ny: float, rotation: int, w: float, h: float) -> tuple[float, float]:
    u, v = nx, ny
    for _ in range(rotation % 4):
        u, v = 1.0 - v, u
    # PDF origin is bottom-left (y flipped)
    return u * w, (1.0 - v) * h


def _parse_jpeg_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    i = 2
    n = len(data)
    while i + 4 < n:
        if data[i] != 0xFF:
            break
        marker = data[i + 1]
        i += 2
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if i + 2 > n:
            break
        seg_len = struct.unpack("!H", data[i : i + 2])[0]
        if marker in (0xC0, 0xC1, 0xC2) and i + 7 <= n:
            h, w = struct.unpack("!HH", data[i + 3 : i + 7])
            return w, h
        i += seg_len
    return None


def _fmt(v: float) -> str:
    """Compact PDF coordinate/dimension formatter (0.1 pt ≈ 0.035 mm precision)."""
    s = f"{v:.1f}"
    if s == "-0.0":
        return "0"
    if s.endswith(".0"):
        return s[:-2]
    return s


def _fmt_rgb(c: tuple[float, float, float]) -> str:
    parts = []
    for v in c:
        s = f"{v:.3f}".rstrip("0").rstrip(".")
        parts.append(s if s and s != "-0" else "0")
    return " ".join(parts)


def _one_euro_smooth(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Velocity-adaptive smoothing (mirrors ink_engine.js) to remove 240 Hz EMR micro-jitter."""
    n = len(pts)
    if n <= 2:
        return pts
    out = [pts[0]]
    fx, fy = pts[0]
    min_cutoff = 0.28
    beta = 0.045
    hypot = math.hypot
    for i in range(1, n - 1):
        x, y = pts[i]
        speed = hypot(x - fx, y - fy)
        alpha = min_cutoff + beta * speed
        if alpha > 0.92:
            alpha = 0.92
        elif alpha < min_cutoff:
            alpha = min_cutoff
        fx += alpha * (x - fx)
        fy += alpha * (y - fy)
        out.append((fx, fy))
    out.append(pts[-1])
    return out


def _pre_decimate(pts: list[tuple[float, float]], min_dist: float) -> list[tuple[float, float]]:
    if len(pts) <= 2:
        return pts
    min_d2 = min_dist * min_dist
    out = [pts[0]]
    lx, ly = pts[0]
    for i in range(1, len(pts) - 1):
        x, y = pts[i]
        dx = x - lx
        dy = y - ly
        if dx * dx + dy * dy >= min_d2:
            out.append((x, y))
            lx, ly = x, y
    out.append(pts[-1])
    return out


def _rdp(pts: list[tuple[float, float]], eps: float) -> list[tuple[float, float]]:
    """Iterative Ramer-Douglas-Peucker simplification."""
    n = len(pts)
    if n <= 2:
        return pts
    eps2 = eps * eps
    keep = bytearray(n)
    keep[0] = 1
    keep[n - 1] = 1
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a <= 1:
            continue
        ax, ay = pts[a]
        bx, by = pts[b]
        dx = bx - ax
        dy = by - ay
        l2 = dx * dx + dy * dy
        max_d2 = -1.0
        idx = -1
        if l2 == 0.0:
            for i in range(a + 1, b):
                px, py = pts[i]
                d2 = (px - ax) * (px - ax) + (py - ay) * (py - ay)
                if d2 > max_d2:
                    max_d2 = d2
                    idx = i
        else:
            inv_l2 = 1.0 / l2
            for i in range(a + 1, b):
                px, py = pts[i]
                t = ((px - ax) * dx + (py - ay) * dy) * inv_l2
                if t < 0.0:
                    t = 0.0
                elif t > 1.0:
                    t = 1.0
                qx = ax + t * dx
                qy = ay + t * dy
                d2 = (px - qx) * (px - qx) + (py - qy) * (py - qy)
                if d2 > max_d2:
                    max_d2 = d2
                    idx = i
        if max_d2 > eps2:
            keep[idx] = 1
            stack.append((a, idx))
            stack.append((idx, b))
    return [pts[i] for i in range(n) if keep[i]]


def _unit_vec(x: float, y: float) -> tuple[float, float]:
    l = math.hypot(x, y)
    return (x / l, y / l) if l > 1e-9 else (0.0, 0.0)


def _fit_cubic_span(
    pts: list[tuple[float, float]],
    a: int,
    b: int,
    t1: tuple[float, float],
    t2: tuple[float, float],
    err2: float,
    out_segs: list[tuple],
    depth: int = 0,
) -> None:
    """Fit a C1-smooth cubic Bezier (or straight line if flat) to pts[a..b] within sqrt(err2)."""
    n = b - a + 1
    p0 = pts[a]
    p3 = pts[b]
    if n <= 2:
        out_segs.append(("l", p3))
        return
    if depth >= 14:
        for i in range(a + 1, b + 1):
            out_segs.append(("l", pts[i]))
        return

    dx = p3[0] - p0[0]
    dy = p3[1] - p0[1]
    l2 = dx * dx + dy * dy
    if l2 > 1e-9:
        inv_l2 = 1.0 / l2
        max_line_d2 = 0.0
        for i in range(a + 1, b):
            px, py = pts[i]
            t = ((px - p0[0]) * dx + (py - p0[1]) * dy) * inv_l2
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            qx = p0[0] + t * dx
            qy = p0[1] + t * dy
            d2 = (px - qx) * (px - qx) + (py - qy) * (py - qy)
            if d2 > max_line_d2:
                max_line_d2 = d2
        if max_line_d2 <= err2:
            out_segs.append(("l", p3))
            return

    # Chord-length parameterization
    u = [0.0] * n
    tot = 0.0
    hypot = math.hypot
    for i in range(1, n):
        tot += hypot(pts[a + i][0] - pts[a + i - 1][0], pts[a + i][1] - pts[a + i - 1][1])
        u[i] = tot
    if tot < 1e-6:
        out_segs.append(("l", p3))
        return
    inv_tot = 1.0 / tot
    for i in range(1, n):
        u[i] *= inv_tot

    # Least-squares solve for cubic Bezier handle lengths (Philip Schneider algorithm)
    c00 = c01 = c11 = x0 = x1 = 0.0
    t1x, t1y = t1
    t2x, t2y = t2
    p0x, p0y = p0
    p3x, p3y = p3
    for i in range(n):
        ti = u[i]
        mt = 1.0 - ti
        mt2 = mt * mt
        t2v = ti * ti
        b0 = mt2 * mt
        b1 = 3.0 * mt2 * ti
        b2 = 3.0 * mt * t2v
        b3 = t2v * ti
        a1x = t1x * b1
        a1y = t1y * b1
        a2x = t2x * b2
        a2y = t2y * b2
        c00 += a1x * a1x + a1y * a1y
        c01 += a1x * a2x + a1y * a2y
        c11 += a2x * a2x + a2y * a2y
        b01 = b0 + b1
        b23 = b2 + b3
        rx = pts[a + i][0] - (p0x * b01 + p3x * b23)
        ry = pts[a + i][1] - (p0y * b01 + p3y * b23)
        x0 += a1x * rx + a1y * ry
        x1 += a2x * rx + a2y * ry

    det = c00 * c11 - c01 * c01
    if abs(det) > 1e-9:
        alpha1 = (c11 * x0 - c01 * x1) / det
        alpha2 = (c00 * x1 - c01 * x0) / det
    else:
        alpha1 = alpha2 = -1.0

    seg_len = math.sqrt(l2)
    eps_a = 1e-6 * seg_len
    if alpha1 < eps_a or alpha2 < eps_a or alpha1 > seg_len * 0.9 or alpha2 > seg_len * 0.9:
        alpha1 = alpha2 = seg_len / 3.0

    c1x = p0x + t1x * alpha1
    c1y = p0y + t1y * alpha1
    c2x = p3x + t2x * alpha2
    c2y = p3y + t2y * alpha2

    max_e2 = -1.0
    split = (a + b) // 2
    for i in range(1, n - 1):
        ti = u[i]
        mt = 1.0 - ti
        mt2 = mt * mt
        t2v = ti * ti
        qx = mt2 * mt * p0x + 3.0 * mt2 * ti * c1x + 3.0 * mt * t2v * c2x + t2v * ti * p3x
        qy = mt2 * mt * p0y + 3.0 * mt2 * ti * c1y + 3.0 * mt * t2v * c2y + t2v * ti * p3y
        ex = pts[a + i][0] - qx
        ey = pts[a + i][1] - qy
        e2 = ex * ex + ey * ey
        if e2 > max_e2:
            max_e2 = e2
            split = a + i

    if max_e2 <= err2:
        out_segs.append(("c", (c1x, c1y), (c2x, c2y), p3))
        return

    if b - a <= 2:
        # Tight 3-point hook that doesn't fit one smooth cubic: keep exact crisp polyline
        out_segs.append(("l", pts[a + 1]))
        out_segs.append(("l", p3))
        return

    tcx, tcy = _unit_vec(pts[split - 1][0] - pts[split + 1][0], pts[split - 1][1] - pts[split + 1][1])
    _fit_cubic_span(pts, a, split, t1, (tcx, tcy), err2, out_segs, depth + 1)
    _fit_cubic_span(pts, split, b, (-tcx, -tcy), t2, err2, out_segs, depth + 1)


def _stroke_to_pdf_subpath(
    pts_pdf: list[tuple[float, float]], *, snapped: bool = False
) -> tuple[str, int]:
    """Convert raw PDF-space stroke points into a crisp, compact cubic-Bezier + line subpath."""
    if not pts_pdf:
        return "", 0
    if len(pts_pdf) == 1:
        x, y = pts_pdf[0]
        return f"{_fmt(x)} {_fmt(y)} m {_fmt(x + 0.1)} {_fmt(y)} l", 1

    pts = pts_pdf if snapped else _one_euro_smooth(pts_pdf)
    pts = _rdp(_pre_decimate(pts, 0.15), 0.08)

    if len(pts) == 1:
        x, y = pts[0]
        return f"{_fmt(x)} {_fmt(y)} m {_fmt(x + 0.1)} {_fmt(y)} l", 1
    if len(pts) == 2:
        return (
            f"{_fmt(pts[0][0])} {_fmt(pts[0][1])} m {_fmt(pts[1][0])} {_fmt(pts[1][1])} l",
            1,
        )

    # Split at sharp corners (> ~75 deg turn) so letters like M, V, 7, L and polygons stay razor sharp
    corners = [0]
    hypot = math.hypot
    for i in range(1, len(pts) - 1):
        v1x = pts[i][0] - pts[i - 1][0]
        v1y = pts[i][1] - pts[i - 1][1]
        v2x = pts[i + 1][0] - pts[i][0]
        v2y = pts[i + 1][1] - pts[i][1]
        l1 = hypot(v1x, v1y)
        l2 = hypot(v2x, v2y)
        if l1 > 0.2 and l2 > 0.2 and (v1x * v2x + v1y * v2y) / (l1 * l2) < 0.25:
            corners.append(i)
    corners.append(len(pts) - 1)

    segs: list[tuple] = []
    err2 = 0.25 * 0.25  # 0.25 pt ≈ 0.088 mm max deviation (invisible even at high zoom)
    for k in range(len(corners) - 1):
        a = corners[k]
        b = corners[k + 1]
        if b - a <= 1:
            segs.append(("l", pts[b]))
            continue
        t1 = _unit_vec(pts[a + 1][0] - pts[a][0], pts[a + 1][1] - pts[a][1])
        t2 = _unit_vec(pts[b - 1][0] - pts[b][0], pts[b - 1][1] - pts[b][1])
        _fit_cubic_span(pts, a, b, t1, t2, err2, segs)

    parts = [f"{_fmt(pts[0][0])} {_fmt(pts[0][1])} m"]
    for seg in segs:
        if seg[0] == "l":
            p = seg[1]
            parts.append(f"{_fmt(p[0])} {_fmt(p[1])} l")
        else:
            c1, c2, p3 = seg[1], seg[2], seg[3]
            parts.append(
                f"{_fmt(c1[0])} {_fmt(c1[1])} {_fmt(c2[0])} {_fmt(c2[1])} {_fmt(p3[0])} {_fmt(p3[1])} c"
            )
    return " ".join(parts), len(segs)


def _stroke_width_pt(stroke: dict[str, Any], min_dim: float) -> float:
    scale = min_dim / 900.0
    base = float(stroke.get("width", 2.8)) * scale
    tool = stroke.get("tool", "pen")
    if tool == "highlighter":
        return max(10.0 * scale, base * 4.8)
    if tool == "marker":
        return max(2.2 * scale, base * 1.55)
    if tool == "pencil":
        return max(0.75, base * 0.68)
    pts = stroke.get("points") or []
    avg_p = sum(float(p[2]) for p in pts) / len(pts) if pts else 0.62
    return max(0.85, base * (0.45 + 0.95 * avg_p))


def export_board_to_pdf(
    board: BoardState,
    store: SessionStore | None = None,
    theme_override: str | None = None,
    page_start: int | None = None,
    page_end: int | None = None,
    skip_blank: bool = False,
) -> bytes:
    """Serialize selected pages of `board` into a self-contained vector PDF 1.4 byte buffer."""
    theme_name = theme_override if theme_override in PDF_THEMES else board.view.get("theme", "slate")
    theme = PDF_THEMES.get(theme_name, PDF_THEMES["slate"])
    rotation = int(board.view.get("rotation", 0)) % 4
    template = board.view.get("template", "blank")
    chalkify = bool(board.view.get("chalkifySlides", False)) and (theme_name != "paper")

    total_pages = len(board.pages)
    start_idx = max(0, min(total_pages - 1, (page_start - 1) if page_start is not None else 0))
    end_idx = max(start_idx, min(total_pages - 1, (page_end - 1) if page_end is not None else (total_pages - 1)))
    selected_pages = list(enumerate(board.pages))[start_idx : end_idx + 1]
    if skip_blank and len(selected_pages) > 1:
        non_blank = [
            (i, p) for (i, p) in selected_pages if p.strokes or p.backdrop or p.layers
        ]
        selected_pages = non_blank if non_blank else selected_pages[:1]
    out_total = len(selected_pages) if skip_blank else total_pages

    dw = max(1, int(board.device.get("width", 1860)))
    dh = max(1, int(board.device.get("height", 2480)))
    default_aspect = dw / dh

    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)  # 1-based PDF object number

    # Reserve slots: 1=Catalog, 2=Pages, 3=Font(Helvetica), 4=GS_Normal, 5=GS_Highlight, 6=GS_Pencil
    catalog_id = add_obj(b"")
    pages_id = add_obj(b"")
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    gs_norm_id = add_obj(b"<< /Type /ExtGState /CA 1.0 /ca 1.0 >>")
    gs_hi_id = add_obj(
        f"<< /Type /ExtGState /CA {theme['hi_alpha']:.2f} /ca {theme['hi_alpha']:.2f} >>".encode("ascii")
    )
    gs_pencil_id = add_obj(b"<< /Type /ExtGState /CA 0.82 /ca 0.82 >>")

    asset_xobj_cache: dict[tuple[str, str], tuple[int, int, int]] = {}  # (url, variant) -> (obj_id, img_w, img_h)

    def get_image_xobj(
        url: str | None,
        *,
        do_chalkify: bool = False,
        latex_tint: tuple[float, float, float] | None = None,
    ) -> tuple[int, int, int] | None:
        if not url or store is None:
            return None
        variant = (
            f"tex-{latex_tint[0]:.2f}-{latex_tint[1]:.2f}-{latex_tint[2]:.2f}"
            if latex_tint is not None
            else ("chalk" if do_chalkify else "raw")
        )
        key = (url, variant)
        if key in asset_xobj_cache:
            return asset_xobj_cache[key]
        prefix = "/api/assets/"
        if not url.startswith(prefix):
            return None
        res = store.read_asset(url[len(prefix) :])
        if res is None:
            return None
        data, mime = res
        if mime == "image/jpeg" and latex_tint is None:
            # Always embed JPEG backdrops cleanly (never drop them when chalkifySlides is toggled)
            sz = _parse_jpeg_size(data)
            if not sz:
                return None
            iw, ih = sz
            hdr = (
                f"<< /Type /XObject /Subtype /Image /Width {iw} /Height {ih} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)} >>\nstream\n"
            ).encode("ascii")
            oid = add_obj(hdr + data + b"\nendstream")
            asset_xobj_cache[key] = (oid, iw, ih)
            return asset_xobj_cache[key]
        if mime == "image/png":
            if latex_tint is not None:
                decoded = _tint_latex_png_rgb(data, latex_tint, theme["bg"])
            else:
                decoded = _decode_png_rgb(data, (1.0, 1.0, 1.0) if do_chalkify else theme["bg"])
            if not decoded:
                return None
            iw, ih, rgb = decoded
            if do_chalkify:
                rgb = _chalkify_rgb(rgb, theme["bg"])
            comp = zlib.compress(rgb, level=9)
            hdr = (
                f"<< /Type /XObject /Subtype /Image /Width {iw} /Height {ih} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length {len(comp)} >>\nstream\n"
            ).encode("ascii")
            oid = add_obj(hdr + comp + b"\nendstream")
            asset_xobj_cache[key] = (oid, iw, ih)
            return asset_xobj_cache[key]
        return None

    page_ids: list[int] = []
    bookmark_entries: list[tuple[str, int]] = []  # (title, page_obj_id)
    bg = theme["bg"]
    gr = theme["grid"]
    pn = theme["page_num"]
    pal = theme["palette"]

    for out_idx, (p_idx, page) in enumerate(selected_pages, start=1):
        raw_aspect = page.aspect if (page.aspect is not None and 0.35 <= page.aspect <= 3.0) else default_aspect
        aspect = (1.0 / raw_aspect) if (rotation % 2 == 1) else raw_aspect
        if aspect >= 1.0:
            page_w = 792.0
            page_h = round(792.0 / aspect, 2)
        else:
            page_h = 792.0
            page_w = round(792.0 * aspect, 2)
        min_dim = min(page_w, page_h)

        ops: list[str] = []
        # Background fill
        ops.append(f"{_fmt_rgb(bg)} rg 0 0 {_fmt(page_w)} {_fmt(page_h)} re f")

        xobj_entries: list[str] = []
        bd = get_image_xobj(page.backdrop, do_chalkify=chalkify)
        if bd is not None:
            oid, iw, ih = bd
            scale = min(page_w / iw, page_h / ih)
            bw, bh = iw * scale, ih * scale
            bx, by = (page_w - bw) * 0.5, (page_h - bh) * 0.5
            xobj_entries.append(f"/Im0 {oid} 0 R")
            ops.append(f"q {_fmt(bw)} 0 0 {_fmt(bh)} {_fmt(bx)} {_fmt(by)} cm /Im0 Do Q")

        # Ruling template (batched into a single stroke op per page)
        if template != "blank":
            step = max(18.0, min_dim / 22.0)
            gr_str = _fmt_rgb(gr)
            if template == "ruled":
                t_cmds = [f"q {gr_str} RG 0.5 w"]
                y = page_h - step * 1.5
                pw_s = _fmt(page_w)
                while y > 8:
                    ys = _fmt(y)
                    t_cmds.append(f"0 {ys} m {pw_s} {ys} l")
                    y -= step
                t_cmds.append("S Q")
                ops.append(" ".join(t_cmds))
            elif template == "graph":
                t_cmds = [f"q {gr_str} RG 0.5 w"]
                ph_s = _fmt(page_h)
                pw_s = _fmt(page_w)
                x = step
                while x < page_w:
                    xs = _fmt(x)
                    t_cmds.append(f"{xs} 0 m {xs} {ph_s} l")
                    x += step
                y = step
                while y < page_h:
                    ys = _fmt(y)
                    t_cmds.append(f"0 {ys} m {pw_s} {ys} l")
                    y += step
                t_cmds.append("S Q")
                ops.append(" ".join(t_cmds))
            elif template == "dots":
                # Round-capped zero-length dash renders true circular dots in 1 line op per row
                max_x = step * int((page_w - 0.01) // step)
                if max_x >= step:
                    xs0 = _fmt(step)
                    xs1 = _fmt(max_x)
                    t_cmds = [f"q {gr_str} RG 1 J 1.8 w [0 {_fmt(step)}] 0 d"]
                    y = step
                    while y < page_h:
                        ys = _fmt(y)
                        t_cmds.append(f"{xs0} {ys} m {xs1} {ys} l")
                        y += step
                    t_cmds.append("S Q")
                    ops.append(" ".join(t_cmds))

        # Pasted image & LaTeX snippet layers (underneath annotations so you can mark over them!)
        for li, ly in enumerate(page.layers or [], start=1):
            src = ly.get("src")
            if not src:
                continue
            is_tex = ly.get("kind") == "latex"
            tint = pal[int(ly.get("color", 0)) % len(pal)] if is_tex else None
            limg = get_image_xobj(src, do_chalkify=False, latex_tint=tint)
            if limg is None:
                continue
            oid, iw, ih = limg
            bx = float(ly.get("x", 0.15)) * page_w
            bw = float(ly.get("w", 0.40)) * page_w
            bh = float(ly.get("h", 0.20)) * page_h
            by_top = float(ly.get("y", 0.15)) * page_h
            sc = min(bw / max(1, iw), bh / max(1, ih))
            dw, dh = iw * sc, ih * sc
            lx = bx + (bw - dw) * 0.5
            ly_pdf = page_h - (by_top + (bh - dh) * 0.5 + dh)
            im_name = f"/ImL{li}"
            xobj_entries.append(f"{im_name} {oid} 0 R")
            ops.append(f"q {_fmt(dw)} 0 0 {_fmt(dh)} {_fmt(lx)} {_fmt(ly_pdf)} cm {im_name} Do Q")

        # Layered strokes: Pass 1 highlighters beneath ink, Pass 2 pen/marker/pencil on top.
        # Deduplicate graphics state changes and batch consecutive opaque strokes into shared `S` ops.
        ordered = [s for s in page.strokes if s.get("tool") == "highlighter"] + [
            s for s in page.strokes if s.get("tool") != "highlighter"
        ]
        if ordered:
            ops.append("q 1 J 1 j")
            cur_gs = ""
            cur_col_idx = -1
            cur_sw_q = -1
            batch_paths: list[str] = []
            batch_segs = 0

            def flush_batch() -> None:
                nonlocal batch_segs
                if batch_paths:
                    batch_paths.append("S")
                    ops.append(" ".join(batch_paths))
                    batch_paths.clear()
                    batch_segs = 0

            for s in ordered:
                raw_pts = s.get("points") or []
                if not raw_pts:
                    continue
                pts_pdf = [_norm_to_pdf(float(pt[0]), float(pt[1]), rotation, page_w, page_h) for pt in raw_pts]
                subpath, n_segs = _stroke_to_pdf_subpath(pts_pdf, snapped=bool(s.get("snapped")))
                if not subpath:
                    continue

                tool = s.get("tool", "pen")
                col_idx = int(s.get("color", 0)) % len(pal)
                sw_q = max(5, int(round(_stroke_width_pt(s, min_dim) * 10)))  # 0.1 pt quantization
                gs_name = "/GHi" if tool == "highlighter" else ("/GPen" if tool == "pencil" else "/GNorm")
                is_opaque = gs_name == "/GNorm"

                state_changed = gs_name != cur_gs or col_idx != cur_col_idx or sw_q != cur_sw_q
                if state_changed or not is_opaque:
                    flush_batch()

                if state_changed:
                    st_cmds: list[str] = []
                    if gs_name != cur_gs:
                        st_cmds.append(f"{gs_name} gs")
                        cur_gs = gs_name
                    if col_idx != cur_col_idx:
                        st_cmds.append(f"{_fmt_rgb(pal[col_idx])} RG")
                        cur_col_idx = col_idx
                    if sw_q != cur_sw_q:
                        st_cmds.append(f"{_fmt(sw_q / 10.0)} w")
                        cur_sw_q = sw_q
                    ops.append(" ".join(st_cmds))

                if is_opaque:
                    batch_paths.append(subpath)
                    batch_segs += n_segs
                    if batch_segs >= 1200:
                        flush_batch()
                else:
                    # Keep translucent highlighters/pencils as individual S ops for accurate self-overlap
                    ops.append(f"{subpath} S")

            flush_batch()
            ops.append("Q")

        # Subtle page number bottom-right
        lbl = f"{out_idx} / {out_total}" if skip_blank else f"{p_idx + 1} / {total_pages}"
        ops.append(
            f"q /GNorm gs {_fmt_rgb(pn)} rg "
            f"BT /F1 9 Tf {_fmt(page_w - 44)} 14 Td ({lbl}) Tj ET Q"
        )

        stream_bytes = zlib.compress("\n".join(ops).encode("ascii"), level=9)
        content_id = add_obj(
            f"<< /Filter /FlateDecode /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        xobj_dict = f" /XObject << {' '.join(xobj_entries)} >>" if xobj_entries else ""
        page_dict = (
            f"<< /Type /Page /Parent {pages_id} 0 R "
            f"/MediaBox [0 0 {page_w:.2f} {page_h:.2f}] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> "
            f"/ExtGState << /GNorm {gs_norm_id} 0 R /GHi {gs_hi_id} 0 R /GPen {gs_pencil_id} 0 R >>"
            f"{xobj_dict} >> "
            f"/Contents {content_id} 0 R >>"
        ).encode("ascii")
        pid = add_obj(page_dict)
        page_ids.append(pid)
        if page.bookmark:
            bookmark_entries.append((page.bookmark, pid))

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    catalog_extra = ""
    if bookmark_entries:
        outlines_root_id = add_obj(b"")
        item_ids = [add_obj(b"") for _ in bookmark_entries]
        for idx, ((bm_title, target_pid), item_id) in enumerate(zip(bookmark_entries, item_ids)):
            prev_ref = f" /Prev {item_ids[idx - 1]} 0 R" if idx > 0 else ""
            next_ref = f" /Next {item_ids[idx + 1]} 0 R" if idx + 1 < len(item_ids) else ""
            objects[item_id - 1] = (
                b"<< /Title "
                + _pdf_str(bm_title)
                + f" /Parent {outlines_root_id} 0 R{prev_ref}{next_ref} /Dest [{target_pid} 0 R /Fit] >>".encode("ascii")
            )
        objects[outlines_root_id - 1] = (
            f"<< /Type /Outlines /First {item_ids[0]} 0 R /Last {item_ids[-1]} 0 R /Count {len(item_ids)} >>"
        ).encode("ascii")
        catalog_extra = f" /Outlines {outlines_root_id} 0 R /PageMode /UseOutlines"

    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R{catalog_extra} >>".encode("ascii")
    objects[pages_id - 1] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")

    # Assemble PDF with accurate xref table
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)
