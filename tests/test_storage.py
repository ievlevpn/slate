"""Unit tests for atomic SessionStore persistence, asset deduplication, and PDF import."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))

from slate.model import BoardState  # noqa: E402
from slate.pdf_export import export_board_to_pdf  # noqa: E402
from slate.pdf_import import render_pdf_to_pngs  # noqa: E402
from slate.protocol import MSG_PEN_DOWN, MSG_PEN_MOVE, MSG_PEN_UP  # noqa: E402
from slate.storage import SessionStore  # noqa: E402

# Minimal valid 2-page PDF document for deterministic local testing
SAMPLE_TWO_PAGE_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n"
    b"2 0 obj << /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >> endobj\n"
    b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 150] >> endobj\n"
    b"4 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 200 150] >> endobj\n"
    b"xref\n0 5\n"
    b"0000000000 65535 f \n"
    b"0000000009 00000 n \n"
    b"0000000058 00000 n \n"
    b"0000000121 00000 n \n"
    b"0000000191 00000 n \n"
    b"trailer << /Size 5 /Root 1 0 R >>\n"
    b"startxref\n261\n%%EOF\n"
)


class StorageAndPdfTests(unittest.TestCase):
    def test_atomic_session_roundtrip_and_asset_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            b = BoardState(session_id="lec-test-1", title="Gaussian Analysis")
            b.update_view({"theme": "chalkboard", "dualBoard": True, "crop": {"top": 0.05}})
            b.handle_pen(MSG_PEN_DOWN, 0.2, 0.3, 0.8, 0, 10)
            b.handle_pen(MSG_PEN_MOVE, 0.6, 0.7, 0.6, 0, 20)
            b.handle_pen(MSG_PEN_UP, 0.6, 0.7, 0.0, 0, 30)

            asset_a = store.save_asset(b"\x89PNG\r\n\x1a\nfake", "png")
            asset_b = store.save_asset(b"\x89PNG\r\n\x1a\nfake", "png")
            self.assertEqual(asset_a, asset_b)
            b.set_page_backdrop(f"/api/assets/{asset_a}")

            store.save_session(b.to_storage())
            listed = store.list_sessions()
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["title"], "Gaussian Analysis")
            self.assertEqual(listed[0]["strokeCount"], 1)

            reloaded = BoardState()
            raw = store.load_session("lec-test-1")
            assert raw is not None
            reloaded.load_from_storage(raw)
            self.assertEqual(reloaded.title, "Gaussian Analysis")
            self.assertEqual(reloaded.view["theme"], "chalkboard")
            self.assertTrue(reloaded.view["dualBoard"])
            self.assertEqual(reloaded.view["crop"]["top"], 0.05)
            self.assertEqual(len(reloaded.page.strokes), 1)
            self.assertEqual(reloaded.page.backdrop, f"/api/assets/{asset_a}")

    def test_pdf_deck_import(self) -> None:
        if not shutil.which("mutool") and not shutil.which("pdftoppm"):
            self.skipTest("Neither mutool nor pdftoppm installed")
        pngs = render_pdf_to_pngs(SAMPLE_TWO_PAGE_PDF, dpi=72)
        self.assertEqual(len(pngs), 2)
        for p in pngs:
            self.assertTrue(p.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_vector_pdf_export_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            b = BoardState(session_id="lec-pdf", title="Measure Theory")
            b.update_view({"theme": "slate", "template": "graph"})

            # Attach a real PNG slide backdrop to page 1 if mutool/pdftoppm can generate one
            if shutil.which("mutool") or shutil.which("pdftoppm"):
                slide_png = render_pdf_to_pngs(SAMPLE_TWO_PAGE_PDF, dpi=72)[0]
                asset = store.save_asset(slide_png, "png")
                b.set_page_backdrop(f"/api/assets/{asset}")

            # Page 1: highlighter + pen
            b.set_tool("highlighter", 2, 2.8)
            b.handle_pen(MSG_PEN_DOWN, 0.15, 0.25, 0.6, 0, 10)
            b.handle_pen(MSG_PEN_MOVE, 0.75, 0.25, 0.7, 0, 20)
            b.handle_pen(MSG_PEN_UP, 0.75, 0.25, 0.0, 0, 30)
            b.set_tool("pen", 0, 2.8)
            b.handle_pen(MSG_PEN_DOWN, 0.15, 0.25, 0.8, 0, 40)
            b.handle_pen(MSG_PEN_MOVE, 0.75, 0.30, 0.9, 0, 50)
            b.handle_pen(MSG_PEN_UP, 0.75, 0.30, 0.0, 0, 60)

            # Page 2: marker
            b.page_new()
            b.set_tool("marker", 3, 4.4)
            b.handle_pen(MSG_PEN_DOWN, 0.3, 0.6, 0.7, 0, 70)
            b.handle_pen(MSG_PEN_MOVE, 0.7, 0.4, 0.8, 0, 80)
            b.handle_pen(MSG_PEN_UP, 0.7, 0.4, 0.0, 0, 90)

            dark_pdf = export_board_to_pdf(b, store=store)
            paper_pdf = export_board_to_pdf(b, store=store, theme_override="paper")

            self.assertTrue(dark_pdf.startswith(b"%PDF-1.4"))
            self.assertTrue(paper_pdf.startswith(b"%PDF-1.4"))
            self.assertNotEqual(dark_pdf, paper_pdf)

            if shutil.which("mutool") or shutil.which("pdftoppm"):
                for pdf_bytes in (dark_pdf, paper_pdf):
                    rendered = render_pdf_to_pngs(pdf_bytes, dpi=72)
                    self.assertEqual(len(rendered), 2)
                    for img in rendered:
                        self.assertTrue(img.startswith(b"\x89PNG\r\n\x1a\n"))


if __name__ == "__main__":
    unittest.main()
