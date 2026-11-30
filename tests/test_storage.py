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

    def test_pdf_bookmarks_page_range_chalkify_and_layers(self) -> None:
        import struct
        import zlib

        def make_white_png(w: int = 12, h: int = 10) -> bytes:
            raw = b"".join(b"\x00" + bytes([250, 250, 250]) * w for _ in range(h))

            def chunk(ctype: bytes, data: bytes) -> bytes:
                crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
                return struct.pack("!I4s", len(data), ctype) + data + struct.pack("!I", crc)

            ihdr = struct.pack("!IIBBBBB", w, h, 8, 2, 0, 0, 0)
            return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")

        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            b = BoardState(session_id="lec-toc", title="Stochastic Calculus")
            slide_asset = store.save_asset(make_white_png(), "png")
            b.set_page_backdrop(f"/api/assets/{slide_asset}")
            b.set_page_bookmark(0, "Lecture 1: Setup")
            b.add_layer({
                "kind": "image",
                "src": f"/api/assets/{slide_asset}",
                "x": 0.1, "y": 0.1, "w": 0.3, "h": 0.2,
            })

            b.page_new()
            b.set_page_bookmark(1, "Theorem 2.1 (Ito)")
            b.page_new()
            b.page_new()
            b.set_page_bookmark(3, "Lecture 2: Martingales")
            b.pin_page(1)

            # Persistence roundtrip preserves bookmarks, layers, chalkifySlides, and pinnedPageIndex
            b.update_view({"chalkifySlides": True})
            store.save_session(b.to_storage())
            loaded = BoardState()
            raw = store.load_session("lec-toc")
            assert raw is not None
            loaded.load_from_storage(raw)
            self.assertEqual(loaded.pinned_page_index, 1)
            self.assertTrue(loaded.view["chalkifySlides"])
            self.assertEqual(loaded.pages[1].bookmark, "Theorem 2.1 (Ito)")
            self.assertEqual(len(loaded.pages[0].layers), 1)

            # Full PDF has /Outlines TOC with all 3 bookmarks & chalkified slide differs from non-chalkified
            full_pdf = export_board_to_pdf(loaded, store=store)
            self.assertIn(b"/Type /Outlines", full_pdf)
            self.assertIn(b"/PageMode /UseOutlines", full_pdf)
            self.assertIn(b"Theorem 2.1 \\(Ito\\)", full_pdf)

            loaded.update_view({"chalkifySlides": False})
            normal_pdf = export_board_to_pdf(loaded, store=store)
            self.assertNotEqual(full_pdf, normal_pdf)

            # Page-range export (pages 2..3 of 4) produces a 2-page PDF with only page 2's bookmark
            ranged_pdf = export_board_to_pdf(loaded, store=store, page_start=2, page_end=3)
            self.assertIn(b"Theorem 2.1 \\(Ito\\)", ranged_pdf)
            self.assertNotIn(b"Lecture 1: Setup", ranged_pdf)
            self.assertNotIn(b"Lecture 2: Martingales", ranged_pdf)
            if shutil.which("mutool") or shutil.which("pdftoppm"):
                pngs = render_pdf_to_pngs(ranged_pdf, dpi=72)
                self.assertEqual(len(pngs), 2)

    def test_orphan_asset_garbage_collection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            kept = store.save_asset(b"\x89PNG\r\n\x1a\nkept-slide", "png")
            layer = store.save_asset(b"\x89PNG\r\n\x1a\nkept-layer", "png")
            orphan = store.save_asset(b"\x89PNG\r\n\x1a\nold-orphan", "png")

            b = BoardState(session_id="lec-gc", title="GC Test")
            b.set_page_backdrop(f"/api/assets/{kept}")
            b.add_layer({"kind": "image", "src": f"/api/assets/{layer}", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2})
            store.save_session(b.to_storage())

            removed = store.prune_unused_assets(min_age_sec=0.0)
            self.assertEqual(removed, 1)
            self.assertIsNotNone(store.read_asset(kept))
            self.assertIsNotNone(store.read_asset(layer))
            self.assertIsNone(store.read_asset(orphan))

            # Deleting the session allows remaining assets to be collected cleanly
            store.delete_session("lec-gc")
            self.assertEqual(store.prune_unused_assets(min_age_sec=0.0), 2)


if __name__ == "__main__":
    unittest.main()
