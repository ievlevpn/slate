"""Unit tests for lightweight vector PDF 1.4 export (cubic Bezier fitting & batching)."""

import math
import re
import unittest
import zlib

from slate.model import BoardState
from slate.pdf_export import _stroke_to_pdf_subpath, export_board_to_pdf


def _extract_streams(pdf: bytes) -> list[bytes]:
    streams = []
    for m in re.finditer(rb"stream\n(.*?)\nendstream", pdf, re.S):
        raw = m.group(1)
        try:
            streams.append(zlib.decompress(raw))
        except zlib.error:
            streams.append(raw)
    return streams


class TestPdfExport(unittest.TestCase):
    def test_valid_pdf_structure_and_mixed_orientations(self):
        board = BoardState()
        # Page 1: portrait with a dense smooth curve + single dot + highlighter + snapped line
        circle_pts = [
            [0.5 + 0.25 * math.cos(2 * math.pi * i / 200), 0.5 + 0.2 * math.sin(2 * math.pi * i / 200), 0.7]
            for i in range(201)
        ]
        board.pages[0].aspect = 0.75
        board.pages[0].bookmark = "Intro — §1"
        board.pages[0].strokes = [
            {"id": "s1", "tool": "pen", "color": 0, "width": 2.4, "points": circle_pts},
            {"id": "s2", "tool": "pen", "color": 0, "width": 2.4, "points": [[0.2, 0.2, 0.6]]},
            {"id": "s3", "tool": "highlighter", "color": 2, "width": 3.0, "points": [[0.1, 0.1, 0.7], [0.8, 0.1, 0.7]]},
            {
                "id": "s4",
                "tool": "pen",
                "color": 1,
                "width": 2.0,
                "snapped": True,
                "points": [[0.1, 0.8, 0.7], [0.5, 0.8, 0.7], [0.5, 0.9, 0.7]],
            },
        ]
        # Page 2: landscape with pencil strokes
        board.page_new()
        board.pages[1].aspect = 4.0 / 3.0
        board.pages[1].strokes = [
            {"id": "s5", "tool": "pencil", "color": 3, "width": 2.2, "points": [[0.1, 0.5, 0.5], [0.9, 0.5, 0.5]]},
        ]

        for tpl in ("blank", "ruled", "dots", "graph"):
            board.view["template"] = tpl
            pdf = export_board_to_pdf(board, theme_override="paper")
            self.assertTrue(pdf.startswith(b"%PDF-1.4\n"))
            self.assertTrue(pdf.endswith(b"%%EOF\n"))
            self.assertIn(b"/MediaBox [0 0 594.00 792.00]", pdf)
            self.assertIn(b"/MediaBox [0 0 792.00 594.00]", pdf)
            self.assertIn(b"/Outlines", pdf)

            streams = _extract_streams(pdf)
            self.assertEqual(len(streams), 2)
            p1_txt = streams[0].decode("ascii")
            # Highlighters rendered before pen ink
            self.assertLess(p1_txt.index("/GHi gs"), p1_txt.index("/GNorm gs"))
            # Smooth 201-point circle compressed into a handful of cubic Bezier curves
            self.assertIn(" c", p1_txt)
            if tpl == "blank":
                self.assertLess(p1_txt.count(" c") + p1_txt.count(" l"), 30)
            if tpl == "dots":
                # Circular dot grid uses round-capped dashed lines, not 600+ rectangles
                self.assertIn("1 J 1.8 w [0 ", p1_txt)
                self.assertEqual(p1_txt.count(" re f"), 1)  # background rect only

    def test_dense_curve_compression_and_corner_preservation(self):
        # 300-point smooth wave (4 periods) should fit into far fewer segments than raw points
        wave = [(10.0 + i * 1.5, 200.0 + 40.0 * math.sin(i * 0.08)) for i in range(300)]
        subpath, n_segs = _stroke_to_pdf_subpath(wave)
        self.assertGreater(n_segs, 2)
        self.assertLess(n_segs, 50)
        self.assertTrue(subpath.startswith("10 200 m "))

        # Sharp V corner with snapped=True should keep exact corner vertex
        v_shape = [(10.0, 10.0), (50.0, 10.0), (100.0, 10.0), (100.0, 60.0), (100.0, 110.0)]
        v_path, v_segs = _stroke_to_pdf_subpath(v_shape, snapped=True)
        self.assertEqual(v_segs, 2)
        self.assertEqual(v_path, "10 10 m 100 10 l 100 110 l")

    def test_skip_blank_pages_and_laser_protocol(self):
        from slate.protocol import MSG_PEN_DOWN, MSG_PEN_MOVE, MSG_PEN_NEAR, MSG_PEN_UP

        board = BoardState()
        # Page 1 has a stroke, Page 2 is blank, Page 3 has a stroke, Page 4 is blank
        board.pages[0].strokes = [{"id": 1, "tool": "pen", "color": 0, "width": 2.0, "points": [[0.1, 0.1, 0.7], [0.5, 0.5, 0.7]]}]
        board.page_new()
        board.page_new()
        board.pages[2].strokes = [{"id": 2, "tool": "pen", "color": 0, "width": 2.0, "points": [[0.2, 0.2, 0.7], [0.8, 0.2, 0.7]]}]
        board.page_new()

        pdf_all = export_board_to_pdf(board, skip_blank=False)
        self.assertEqual(len(_extract_streams(pdf_all)), 4)

        pdf_nonblank = export_board_to_pdf(board, skip_blank=True)
        streams = _extract_streams(pdf_nonblank)
        self.assertEqual(len(streams), 2)
        self.assertIn(b"(1 / 2)", streams[0])
        self.assertIn(b"(2 / 2)", streams[1])

        # All-blank deck with skip_blank=True must still produce 1 valid page
        blank_board = BoardState()
        blank_board.page_new()
        pdf_blank = export_board_to_pdf(blank_board, skip_blank=True)
        self.assertEqual(len(_extract_streams(pdf_blank)), 1)

        # Hold-to-stay laser protocol (both explicit tool="laser" and force_laser while pen is active)
        ev_near = board.handle_pen(MSG_PEN_NEAR, 0.2, 0.2, 0.0, 0, 10, force_laser=True)
        self.assertEqual(ev_near[0]["type"], "hover")
        self.assertTrue(ev_near[0]["laser"])
        self.assertFalse(ev_near[0]["laserDraw"])

        ev_down = board.handle_pen(MSG_PEN_DOWN, 0.2, 0.2, 0.5, 0, 20, force_laser=True)
        self.assertEqual(ev_down[0]["laserDraw"], True)
        self.assertEqual(ev_down[0]["laserPhase"], "start")

        ev_move = board.handle_pen(MSG_PEN_MOVE, 0.4, 0.4, 0.5, 0, 30, force_laser=True)
        self.assertEqual(ev_move[0]["laserDraw"], True)
        self.assertEqual(ev_move[0]["laserPhase"], "move")

        ev_up = board.handle_pen(MSG_PEN_UP, 0.4, 0.4, 0.0, 0, 40, force_laser=True)
        self.assertEqual(ev_up, [{"type": "laser_end"}])

        # Clear page emits reason="clear" for Undo toast
        board.switch_page(0)
        ev_clear = board.clear_page()
        self.assertEqual(ev_clear[0].get("reason"), "clear")


if __name__ == "__main__":
    unittest.main()
