"""Pure-Python PNG decoding and Kindle backdrop downsampling/compression helpers."""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path


def decode_png_rgb(
    data: bytes, bg_rgb: tuple[float, float, float] = (1.0, 1.0, 1.0)
) -> tuple[int, int, bytes] | None:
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


def _sips_resize_to_png(image_bytes: bytes, max_dim: int) -> bytes | None:
    """Use macOS built-in `sips` for fast Lanczos resampling and JPEG/WebP/indexed PNG decoding."""
    sips = shutil.which("sips")
    if not sips:
        return None
    with tempfile.TemporaryDirectory(prefix="slate-img-") as td:
        src = Path(td) / "in.img"
        dst = Path(td) / "out.png"
        src.write_bytes(image_bytes)
        res = subprocess.run(
            [sips, "-Z", str(max_dim), "-s", "format", "png", str(src), "--out", str(dst)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
        if res.returncode == 0 and dst.is_file():
            return dst.read_bytes()
    return None


def _downsample_rgb(w: int, h: int, rgb: bytes, max_w: int, max_h: int) -> tuple[int, int, bytes]:
    if w <= max_w and h <= max_h:
        return w, h, rgb
    scale = min(max_w / w, max_h / h)
    nw = max(1, int(round(w * scale)))
    nh = max(1, int(round(h * scale)))
    out = bytearray(nw * nh * 3)
    mv = memoryview(rgb)
    # Fast nearest-box sampling keeping crisp text strokes on e-ink slides
    x_map = [min(w - 1, int(x * w / nw)) * 3 for x in range(nw)]
    dst = 0
    for y in range(nh):
        sy = min(h - 1, int(y * h / nh))
        row_off = sy * w * 3
        for sx3 in x_map:
            idx = row_off + sx3
            out[dst] = mv[idx]
            out[dst + 1] = mv[idx + 1]
            out[dst + 2] = mv[idx + 2]
            dst += 3
    return nw, nh, bytes(out)


def encode_backdrop_for_kindle(
    image_bytes: bytes,
    want_color: bool = True,
    max_w: int = 760,
    max_h: int = 980,
) -> tuple[int, int, int, bytes] | None:
    """Decode, resize, and zlib-compress a slide/image backdrop for SYNC_BACKDROP (0x31).

    Returns (width, height, channels, compressed_bytes) where channels is 3 (RGB) or 1 (Gray).
    """
    decoded: tuple[int, int, bytes] | None = decode_png_rgb(image_bytes, bg_rgb=(1.0, 1.0, 1.0))
    if decoded is not None:
        w, h, rgb = decoded
        if w > max_w or h > max_h:
            # Use macOS `sips` Lanczos downscaling for crisp slide text when shrinking large PNGs
            resized_png = _sips_resize_to_png(image_bytes, max(max_w, max_h))
            if resized_png:
                sips_dec = decode_png_rgb(resized_png, bg_rgb=(1.0, 1.0, 1.0))
                if sips_dec is not None:
                    decoded = sips_dec
    else:
        # Non-PNG (JPEG/WebP/indexed PNG): convert via `sips` on macOS without upscaling small inputs
        resized_png = _sips_resize_to_png(image_bytes, max(max_w, max_h))
        if resized_png:
            decoded = decode_png_rgb(resized_png, bg_rgb=(1.0, 1.0, 1.0))
    if decoded is None:
        return None

    w, h, rgb = decoded
    w, h, rgb = _downsample_rgb(w, h, rgb, max_w, max_h)

    if want_color:
        channels = 3
        raw_pixels = rgb
    else:
        channels = 1
        mv = memoryview(rgb)
        n_px = w * h
        gray = bytearray(n_px)
        for i in range(n_px):
            o = i * 3
            gray[i] = (77 * mv[o] + 150 * mv[o + 1] + 29 * mv[o + 2]) >> 8
        raw_pixels = bytes(gray)

    compressed = zlib.compress(raw_pixels, level=6)
    return w, h, channels, compressed


# Mirror Kindle e-ink ink palette (kEinkColors in canvas_gfx.h)
EINK_COLORS: list[tuple[int, int, int]] = [
    (0, 0, 0),
    (25, 88, 210),
    (195, 118, 12),
    (205, 36, 56),
    (18, 128, 92),
]


def _decode_any_rgb(image_bytes: bytes, max_dim: int) -> tuple[int, int, bytes] | None:
    decoded = decode_png_rgb(image_bytes, bg_rgb=(1.0, 1.0, 1.0))
    if decoded is not None:
        w, h, _ = decoded
        if w > max_dim or h > max_dim:
            resized = _sips_resize_to_png(image_bytes, max_dim)
            if resized:
                sdec = decode_png_rgb(resized, bg_rgb=(1.0, 1.0, 1.0))
                if sdec is not None:
                    return sdec
        return decoded
    resized = _sips_resize_to_png(image_bytes, max_dim)
    if resized:
        return decode_png_rgb(resized, bg_rgb=(1.0, 1.0, 1.0))
    return None


def _decode_png_alpha(png_bytes: bytes) -> tuple[int, int, bytes] | None:
    """Extract 8-bit alpha channel from an RGBA/PNG LaTeX snippet."""
    dec_w = decode_png_rgb(png_bytes, bg_rgb=(1.0, 1.0, 1.0))
    dec_b = decode_png_rgb(png_bytes, bg_rgb=(0.0, 0.0, 0.0))
    if not dec_w or not dec_b:
        return None
    w, h, wrgb = dec_w
    _, _, brgb = dec_b
    n = w * h
    alpha = bytearray(n)
    for i in range(n):
        o = i * 3
        a = 255 - (wrgb[o] - brgb[o])
        alpha[i] = 0 if a < 0 else (255 if a > 255 else a)
    return w, h, bytes(alpha)


def _blit_rgb_fit(
    canvas: bytearray, cw: int, ch: int, src: bytes, sw: int, sh: int, bx: int, by: int, bw: int, bh: int
) -> None:
    if sw <= 0 or sh <= 0 or bw <= 0 or bh <= 0:
        return
    scale = min(bw / sw, bh / sh)
    dw = max(1, int(round(sw * scale)))
    dh = max(1, int(round(sh * scale)))
    ox = bx + (bw - dw) // 2
    oy = by + (bh - dh) // 2
    x0 = max(0, ox)
    x1 = min(cw, ox + dw)
    y0 = max(0, oy)
    y1 = min(ch, oy + dh)
    if x0 >= x1 or y0 >= y1:
        return
    mv = memoryview(src)
    x_map = [min(sw - 1, ((x - ox) * sw) // dw) * 3 for x in range(x0, x1)]
    for y in range(y0, y1):
        sy = min(sh - 1, ((y - oy) * sh) // dh)
        srow = sy * sw * 3
        drow = (y * cw + x0) * 3
        for i, sx3 in enumerate(x_map):
            si = srow + sx3
            di = drow + i * 3
            canvas[di] = mv[si]
            canvas[di + 1] = mv[si + 1]
            canvas[di + 2] = mv[si + 2]


def _blit_alpha_tinted_fit(
    canvas: bytearray,
    cw: int,
    ch: int,
    alpha: bytes,
    sw: int,
    sh: int,
    bx: int,
    by: int,
    bw: int,
    bh: int,
    ink_rgb: tuple[int, int, int],
) -> None:
    if sw <= 0 or sh <= 0 or bw <= 0 or bh <= 0:
        return
    scale = min(bw / sw, bh / sh)
    dw = max(1, int(round(sw * scale)))
    dh = max(1, int(round(sh * scale)))
    ox = bx + (bw - dw) // 2
    oy = by + (bh - dh) // 2
    x0 = max(0, ox)
    x1 = min(cw, ox + dw)
    y0 = max(0, oy)
    y1 = min(ch, oy + dh)
    if x0 >= x1 or y0 >= y1:
        return
    ir, ig, ib = ink_rgb
    x_map = [min(sw - 1, ((x - ox) * sw) // dw) for x in range(x0, x1)]
    for y in range(y0, y1):
        sy = min(sh - 1, ((y - oy) * sh) // dh)
        srow = sy * sw
        drow = (y * cw + x0) * 3
        for i, sx in enumerate(x_map):
            a = alpha[srow + sx]
            if a == 0:
                continue
            di = drow + i * 3
            if a == 255:
                canvas[di] = ir
                canvas[di + 1] = ig
                canvas[di + 2] = ib
            else:
                inv = 255 - a
                canvas[di] = (ir * a + canvas[di] * inv) // 255
                canvas[di + 1] = (ig * a + canvas[di + 1] * inv) // 255
                canvas[di + 2] = (ib * a + canvas[di + 2] * inv) // 255


def encode_page_composite_for_kindle(
    backdrop_bytes: bytes | None,
    layers: list[tuple[bytes, str, int, float, float, float, float]],
    canvas_w: int,
    canvas_h: int,
    want_color: bool = True,
    max_w: int = 760,
    max_h: int = 980,
) -> tuple[int, int, int, bytes] | None:
    """Composite optional slide backdrop + pasted image/LaTeX layers onto a Kindle-matched bitmap.

    Each item in `layers` is `(img_bytes, kind, color_idx, x, y, w, h)` in normalized 0..1 coords.
    """
    if not layers:
        if not backdrop_bytes:
            return None
        return encode_backdrop_for_kindle(backdrop_bytes, want_color=want_color, max_w=max_w, max_h=max_h)

    aspect = max(0.3, min(3.5, float(canvas_w) / max(1.0, float(canvas_h))))
    if max_w / max_h > aspect:
        ch = max_h
        cw = max(16, int(round(ch * aspect)))
    else:
        cw = max_w
        ch = max(16, int(round(cw / aspect)))

    canvas = bytearray([255] * (cw * ch * 3))

    if backdrop_bytes:
        bdec = _decode_any_rgb(backdrop_bytes, max(cw, ch))
        if bdec is not None:
            bw, bh, brgb = bdec
            _blit_rgb_fit(canvas, cw, ch, brgb, bw, bh, 0, 0, cw, ch)

    for img_bytes, kind, color_idx, lx, ly, lw, lh in layers:
        bx = int(round(lx * cw))
        by = int(round(ly * ch))
        bw = max(4, int(round(lw * cw)))
        bh = max(4, int(round(lh * ch)))
        if kind == "latex":
            adec = _decode_png_alpha(img_bytes)
            if adec is not None:
                aw, ah, amask = adec
                ink = EINK_COLORS[color_idx % len(EINK_COLORS)] if want_color else (0, 0, 0)
                _blit_alpha_tinted_fit(canvas, cw, ch, amask, aw, ah, bx, by, bw, bh, ink)
        else:
            idec = _decode_any_rgb(img_bytes, max(bw, bh))
            if idec is not None:
                iw, ih, irgb = idec
                _blit_rgb_fit(canvas, cw, ch, irgb, iw, ih, bx, by, bw, bh)

    if want_color:
        channels = 3
        raw_pixels = bytes(canvas)
    else:
        channels = 1
        n_px = cw * ch
        gray = bytearray(n_px)
        for i in range(n_px):
            o = i * 3
            gray[i] = (77 * canvas[o] + 150 * canvas[o + 1] + 29 * canvas[o + 2]) >> 8
        raw_pixels = bytes(gray)

    return cw, ch, channels, zlib.compress(raw_pixels, level=6)
