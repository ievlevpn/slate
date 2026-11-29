"""Local zero-dependency PDF-to-PNG slide renderer (mutool or pdftoppm)."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path


def render_pdf_to_pngs(pdf_bytes: bytes, dpi: int = 180, max_pages: int = 80) -> list[bytes]:
    """Render pages of a PDF document to PNG byte buffers.

    Uses MuPDF (`mutool`) if installed, falling back to Poppler (`pdftoppm`).
    Raises RuntimeError if neither renderer is available or rendering fails.
    """
    mutool = shutil.which("mutool")
    pdftoppm = shutil.which("pdftoppm")
    if not mutool and not pdftoppm:
        raise RuntimeError(
            "PDF import requires 'mutool' (mupdf) or 'pdftoppm' (poppler) on PATH"
        )

    with tempfile.TemporaryDirectory(prefix="slate-pdf-") as tmpdir:
        tmp = Path(tmpdir)
        src = tmp / "slides.pdf"
        src.write_bytes(pdf_bytes)

        if mutool:
            out_pattern = str(tmp / "page-%03d.png")
            cmd = [mutool, "draw", "-q", "-r", str(dpi), "-o", out_pattern, str(src), f"1-{max_pages}"]
            res = subprocess.run(cmd, capture_output=True, timeout=45)
            # mutool may return non-zero if PDF has fewer pages than max_pages; check outputs
            files = sorted(tmp.glob("page-*.png"))
            if not files:
                # Retry without explicit range in case older mutool rejected out-of-range page spec
                res = subprocess.run(
                    [mutool, "draw", "-q", "-r", str(dpi), "-o", out_pattern, str(src)],
                    capture_output=True,
                    timeout=45,
                )
                files = sorted(tmp.glob("page-*.png"))
            if not files:
                err = res.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"mutool failed to render PDF: {err or 'no pages produced'}")
        else:
            prefix = str(tmp / "page")
            res = subprocess.run(
                [pdftoppm, "-png", "-r", str(dpi), "-l", str(max_pages), str(src), prefix],
                capture_output=True,
                timeout=45,
            )
            files = sorted(tmp.glob("page-*.png"))
            if not files:
                err = res.stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"pdftoppm failed to render PDF: {err or 'no pages produced'}")

        return [p.read_bytes() for p in files[:max_pages]]
