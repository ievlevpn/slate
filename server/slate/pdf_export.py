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
        if mime == "image/jpeg" and not do_chalkify and latex_tint is None:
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
            comp = zlib.compress(rgb, level=6)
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

    for p_idx, page in selected_pages:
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
        ops.append(f"{bg[0]:.3f} {bg[1]:.3f} {bg[2]:.3f} rg 0 0 {page_w:.2f} {page_h:.2f} re f")

        xobj_entries: list[str] = []
        bd = get_image_xobj(page.backdrop, do_chalkify=chalkify)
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
            ops.append(f"q {dw:.2f} 0 0 {dh:.2f} {lx:.2f} {ly_pdf:.2f} cm {im_name} Do Q")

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
