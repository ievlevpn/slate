"""Pure-Python stdlib vector PDF 1.4 exporter for Slate lecture decks.

Produces crisp, infinitely zoomable vector PDFs with:
- Active theme background (Slate / Chalkboard / Midnight / Paper) OR print-friendly Paper mode
- Optional per-page slide image backdrops (JPEG DCTDecode & PNG FlateDecode)
- Ruling templates (Blank / Ruled / Dots / Graph)
- Layered strokes: translucent highlighters underneath, pen/marker/pencil crisply on top
- Subtle page numbers in the bottom-right corner
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Any

from .model import BoardState
from .storage import SessionStore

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


def _decode_png_rgb(data: bytes, bg_rgb: tuple[float, float, float]) -> tuple[int, int, bytes] | None:
    """Decode standard 8-bit non-interlaced PNG (RGB, RGBA, Gray, Gray+A) into packed RGB bytes."""
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    i = 8
    w = h = bit_depth = color_type = interlace = 0
    idat_parts: list[bytes] = []
    while i + 8 <= len(data):
        length, ctype = struct.unpack("!I4s", data[i : i + 8])
        chunk = data[i + 8 : i + 8 + length]
        i += 12 + length
        if ctype == b"IHDR" and len(chunk) >= 13:
            w, h, bit_depth, color_type, _, _, interlace = struct.unpack("!IIBBBBB", chunk[:13])
        elif ctype == b"IDAT":
            idat_parts.append(chunk)
        elif ctype == b"IEND":
            break
    if w <= 0 or h <= 0 or bit_depth != 8 or interlace != 0 or color_type not in (0, 2, 4, 6):
        return None

    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    stride = w * bpp
    try:
        raw = zlib.decompress(b"".join(idat_parts))
    except zlib.error:
        return None
    if len(raw) < h * (stride + 1):
        return None

    prev = bytearray(stride)
    out = bytearray(w * h * 3)
    bg_r = int(round(bg_rgb[0] * 255))
    bg_g = int(round(bg_rgb[1] * 255))
    bg_b = int(round(bg_rgb[2] * 255))

    pos = 0
    out_pos = 0
    for _ in range(h):
        ftype = raw[pos]
        pos += 1
        row = bytearray(raw[pos : pos + stride])
        pos += stride
        if ftype == 1:  # Sub
            for x in range(bpp, stride):
                row[x] = (row[x] + row[x - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for x in range(stride):
                row[x] = (row[x] + prev[x]) & 0xFF
        elif ftype == 3:  # Average
            for x in range(stride):
                a = row[x - bpp] if x >= bpp else 0
                row[x] = (row[x] + ((a + prev[x]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for x in range(stride):
                a = row[x - bpp] if x >= bpp else 0
                b = prev[x]
                c = prev[x - bpp] if x >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[x] = (row[x] + pr) & 0xFF
        prev = row

        if color_type == 2:
            out[out_pos : out_pos + w * 3] = row
            out_pos += w * 3
        elif color_type == 6:
            for x in range(0, stride, 4):
                a = row[x + 3]
                if a == 255:
                    out[out_pos] = row[x]
                    out[out_pos + 1] = row[x + 1]
                    out[out_pos + 2] = row[x + 2]
                else:
                    inv = 255 - a
                    out[out_pos] = (row[x] * a + bg_r * inv) // 255
                    out[out_pos + 1] = (row[x + 1] * a + bg_g * inv) // 255
                    out[out_pos + 2] = (row[x + 2] * a + bg_b * inv) // 255
                out_pos += 3
        elif color_type == 0:
            for g in row:
                out[out_pos] = out[out_pos + 1] = out[out_pos + 2] = g
                out_pos += 3
        elif color_type == 4:
            for x in range(0, stride, 2):
                g, a = row[x], row[x + 1]
                inv = 255 - a
                out[out_pos] = (g * a + bg_r * inv) // 255
                out[out_pos + 1] = (g * a + bg_g * inv) // 255
                out[out_pos + 2] = (g * a + bg_b * inv) // 255
                out_pos += 3
    return w, h, bytes(out)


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
) -> bytes:
    """Serialize all pages of `board` into a self-contained vector PDF 1.4 byte buffer."""
    theme_name = theme_override if theme_override in PDF_THEMES else board.view.get("theme", "slate")
    theme = PDF_THEMES.get(theme_name, PDF_THEMES["slate"])
    rotation = int(board.view.get("rotation", 0)) % 4
    template = board.view.get("template", "blank")

    dw = max(1, int(board.device.get("width", 1860)))
    dh = max(1, int(board.device.get("height", 2480)))
    aspect = (dh / dw) if (rotation % 2 == 1) else (dw / dh)
    # Standard US-Letter / A4-like point scale (~612 x 792 pt portrait or ~792 x 594 landscape)
    if aspect >= 1.0:
        page_w = 792.0
        page_h = round(792.0 / aspect, 2)
    else:
        page_h = 792.0
        page_w = round(792.0 * aspect, 2)
    min_dim = min(page_w, page_h)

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

    asset_xobj_cache: dict[str, tuple[int, int, int]] = {}  # url -> (obj_id, img_w, img_h)

    def get_backdrop_xobj(url: str | None) -> tuple[int, int, int] | None:
        if not url or store is None:
            return None
        if url in asset_xobj_cache:
            return asset_xobj_cache[url]
        prefix = "/api/assets/"
        if not url.startswith(prefix):
            return None
        res = store.read_asset(url[len(prefix) :])
        if res is None:
            return None
        data, mime = res
        if mime == "image/jpeg":
            sz = _parse_jpeg_size(data)
            if not sz:
                return None
            iw, ih = sz
            hdr = (
                f"<< /Type /XObject /Subtype /Image /Width {iw} /Height {ih} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length {len(data)} >>\nstream\n"
            ).encode("ascii")
            oid = add_obj(hdr + data + b"\nendstream")
            asset_xobj_cache[url] = (oid, iw, ih)
            return asset_xobj_cache[url]
        if mime == "image/png":
            decoded = _decode_png_rgb(data, theme["bg"])
            if not decoded:
                return None
            iw, ih, rgb = decoded
            comp = zlib.compress(rgb, level=6)
            hdr = (
                f"<< /Type /XObject /Subtype /Image /Width {iw} /Height {ih} "
                f"/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /FlateDecode /Length {len(comp)} >>\nstream\n"
            ).encode("ascii")
            oid = add_obj(hdr + comp + b"\nendstream")
            asset_xobj_cache[url] = (oid, iw, ih)
            return asset_xobj_cache[url]
        return None

    page_ids: list[int] = []
    total_pages = len(board.pages)
    bg = theme["bg"]
    gr = theme["grid"]
    pn = theme["page_num"]
    pal = theme["palette"]

    for p_idx, page in enumerate(board.pages):
        ops: list[str] = []
        # Background fill
        ops.append(f"{bg[0]:.3f} {bg[1]:.3f} {bg[2]:.3f} rg 0 0 {page_w:.2f} {page_h:.2f} re f")

        xobj_entries: list[str] = []
        bd = get_backdrop_xobj(page.backdrop)
        if bd is not None:
            oid, iw, ih = bd
            scale = min(page_w / iw, page_h / ih)
            bw, bh = iw * scale, ih * scale
            bx, by = (page_w - bw) * 0.5, (page_h - bh) * 0.5
            xobj_entries.append(f"/Im0 {oid} 0 R")
            ops.append(f"q {bw:.2f} 0 0 {bh:.2f} {bx:.2f} {by:.2f} cm /Im0 Do Q")

        # Ruling template
        if template != "blank":
            step = max(18.0, min_dim / 22.0)
            ops.append(f"q {gr[0]:.3f} {gr[1]:.3f} {gr[2]:.3f} RG {gr[0]:.3f} {gr[1]:.3f} {gr[2]:.3f} rg 0.5 w")
            if template == "ruled":
                y = page_h - step * 1.5
                while y > 8:
                    ops.append(f"0 {y:.1f} m {page_w:.1f} {y:.1f} l S")
                    y -= step
            elif template == "graph":
                x = step
                while x < page_w:
                    ops.append(f"{x:.1f} 0 m {x:.1f} {page_h:.1f} l S")
                    x += step
                y = step
                while y < page_h:
                    ops.append(f"0 {y:.1f} m {page_w:.1f} {y:.1f} l S")
                    y += step
            elif template == "dots":
                y = step
                while y < page_h:
                    x = step
                    while x < page_w:
                        ops.append(f"{x - 0.8:.1f} {y - 0.8:.1f} 1.6 1.6 re f")
                        x += step
                    y += step
            ops.append("Q")

        # Layered strokes: Pass 1 highlighters beneath ink, Pass 2 pen/marker/pencil on top
        ordered = [s for s in page.strokes if s.get("tool") == "highlighter"] + [
            s for s in page.strokes if s.get("tool") != "highlighter"
        ]
        ops.append("1 J 1 j")
        for s in ordered:
            pts = s.get("points") or []
            if not pts:
                continue
            tool = s.get("tool", "pen")
            col = pal[int(s.get("color", 0)) % len(pal)]
            sw = _stroke_width_pt(s, min_dim)
            gs_name = "/GHi" if tool == "highlighter" else ("/GPen" if tool == "pencil" else "/GNorm")
            ops.append(f"q {gs_name} gs {col[0]:.3f} {col[1]:.3f} {col[2]:.3f} RG {sw:.2f} w")
            x0, y0 = _norm_to_pdf(float(pts[0][0]), float(pts[0][1]), rotation, page_w, page_h)
            if len(pts) == 1:
                ops.append(f"{x0:.2f} {y0:.2f} m {x0 + 0.1:.2f} {y0:.2f} l S")
            else:
                path_cmds = [f"{x0:.2f} {y0:.2f} m"]
                for pt in pts[1:]:
                    xi, yi = _norm_to_pdf(float(pt[0]), float(pt[1]), rotation, page_w, page_h)
                    path_cmds.append(f"{xi:.2f} {yi:.2f} l")
                path_cmds.append("S")
                ops.append(" ".join(path_cmds))
            ops.append("Q")

        # Subtle page number bottom-right
        lbl = f"{p_idx + 1} / {total_pages}"
        ops.append(
            f"q /GNorm gs {pn[0]:.3f} {pn[1]:.3f} {pn[2]:.3f} rg "
            f"BT /F1 9 Tf {page_w - 44:.1f} 14 Td ({lbl}) Tj ET Q"
        )

        stream_bytes = zlib.compress("\n".join(ops).encode("ascii"), level=6)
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
        page_ids.append(add_obj(page_dict))

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")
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
