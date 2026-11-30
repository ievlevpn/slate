# Slate

**Turn a jailbroken Kindle Scribe into a low-latency, pressure-sensitive live blackboard for Zoom, Google Meet, or OBS.**

Instead of screen-capturing multi-megabyte e-ink frames, Slate reads the Scribe's Wacom EMR digitizer directly and streams compact 16-byte vector pen events (`< 3 KB/s`) from your Kindle to a zero-dependency laptop studio and 60 FPS browser blackboard.

![Slate Presenter Studio in Dual-Board Sliding Blackboard mode](docs/screenshots/presenter-dual-board.png)

---

## Why Slate?

- **Native Kindle Scribe Canvas App (default):** Full-screen e-ink canvas (`X11` + `FBInk` + MIT-SHM zero-copy blitting + hardware `WetInk` on B&W Scribe) with a crisp icon-only toolbox (**Pen, Marker, Pencil, Highlighter, Eraser, Lasso Move, Laser Pointer**), **per-tool color & width memory**, **5 colors** (real color on Scribe Colorsoft, labeled Zoom color slots on B&W Scribe), **3 widths**, **4 templates**, **Hold-to-Snap geometry** (axes, lines, arrows, boxes, circles), **two-finger touch gestures** (swipe to turn pages, 2-finger tap Undo, 3-finger tap Redo with palm rejection), **live PDF/slide backdrop sync onto e-ink**, and a **`⋯` menu** with **Landscape rotation**, **Left-Handed mirrored toolbar**, and **Auto-Hide Toolbar** (with live clock & battery pill) — all synced **bi-directionally** 1:1 with your laptop and Zoom.
- **Shadow Mode Backup (`--shadow`):** Prefer writing inside Amazon's built-in Kindle Notebook or a Zotero PDF? `--shadow` reads `/dev/input/event*` non-exclusively (`O_RDONLY`, no `EVIOCGRAB`) underneath whatever Kindle app is open.
- **Dual-Board Sliding Blackboard (`D`) + Pinned Reference Board:** A portrait Scribe (`3:4`) leaves half a `16:9` Zoom screen empty. Dual-Board displays your previous page on the left (theorems and definitions stay readable) and your live Scribe canvas on the right, sliding smoothly on every page turn — or **Pin** any theorem/notation page in the Pages drawer to lock it on the left board while you advance through pages on the right.
- **Clean Audience Stage (`/stage`):** Share `http://127.0.0.1:9877/stage` in Zoom or OBS Virtual Camera for a pure, zero-chrome broadcast canvas while keeping all controls, page thumbnails, slide picker, and Scribe battery status privately in Presenter Studio (`/`).
- **Publication-Grade Ink & Natural Highlighters:** One-Euro velocity-adaptive jitter smoothing, pressure + velocity calligraphic ribbons, procedural matte grain, and **highlighters layered beneath ink** (never washing out your writing).
- **Premium Pen Side-Button Superpowers & Dedicated Laser Tool:**
  - **Laser Tool (toolbar on Kindle & Browser)** or **Hover + Hold side button** → Glowing red **Laser Pointer** with fading trail (never marks e-ink).
  - **Write + Hold side button** → Instant **Highlighter** stroke layered beneath your ink.
  - **Hover + Quick double-click** → **Undo** without touching your keyboard.
  - **Flip to rubber end** → **Eraser** (Stroke or Precision mode).
- **PDF Slide Decks, Chalkify, Paste Images/LaTeX & Bookmarked Vector PDF Export:** Drag & drop any PDF (e.g. Beamer or Keynote slides) onto the browser to annotate page-by-page, toggle **"Chalkify white slides"** to seamlessly blend white slides onto dark blackboards, press **`⌘V`** (or click **`TeX`**) to drop movable screenshots or offline-rendered chalk-colored LaTeX equations onto the board, tag pages with **lecture bookmarks**, and export the full course or any **page range** to a **native vector PDF** with a **clickable Table of Contents** (in your active dark theme OR **Print-Friendly Paper** mode), **variable-width SVG**, or **HiDPI PNG**.
- **Strictly On-Demand & Battery-Safe:** Zero background daemons on your Kindle. Pressing **`X`** on the Kindle, pressing the **physical power button**, or hitting **`Ctrl+C`** on your laptop exits immediately; automatic disconnect (`20 s`) and inactivity (`20 min`) timeouts guarantee Slate never drains your battery.

---

## Gallery

### On Your Kindle Scribe (Native E-Ink Canvas App)

| Kindle Scribe Colorsoft (Ruled, Color Ink, `⋯` Menu) | Kindle Scribe B&W (Graph, `K/B/Y/R/G` Zoom Slots, Lasso Move) |
|---|---|
| ![Kindle Scribe Colorsoft native Slate app](docs/screenshots/kindle-scribe-colorsoft.png) | ![Kindle Scribe B&W native Slate app](docs/screenshots/kindle-scribe-bw.png) |

### On Your Laptop & Zoom (Presenter Studio & Themes)

| Chalkboard + Chalkified Slide + Bookmarks Drawer | Warm Paper + Graph Ruling + Offline LaTeX |
|---|---|
| ![Chalkboard Green theme with chalkified Beamer slide and bookmarks](docs/screenshots/theme-chalkboard.png) | ![Warm Paper theme with graph ruling and LaTeX](docs/screenshots/theme-paper.png) |

---

## Supported Hardware

- **Kindle Scribe** (1st & 2nd gen, B&W — with hardware `WetInk` support)
- **Kindle Scribe Colorsoft** (full 24-bit TrueColor X11 + deferred `GCC16` color settle)
- Requires a **jailbroken** Kindle Scribe with SSH access (USB networking, Wi-Fi LAN, or Tailscale)
- **Laptop:** macOS or Linux with Python 3.10+ (zero pip dependencies — runs on Python stdlib!)

---

## Quick Start

### 1. Try It Right Now (No Kindle Needed)

Clone the repo and run the animated desktop simulator (`slate-sim`) to preview the Studio, Dual-Board, `/stage`, themes, and laser pointer immediately:

```bash
git clone https://github.com/ievlevpn/slate.git
cd slate
./bin/slate demo
```

### 2. Connect Your Kindle Scribe

```bash
./bin/slate
```

On your first run, `./bin/slate`:
1. **Auto-downloads** the prebuilt `slate-kindle` ARM binary from the latest GitHub Release (no Docker required).
2. **Auto-discovers** a plugged-in USB Scribe (`192.168.15.244`) or any online Scribe on Tailscale — or walks you through a 10-second interactive setup (`./bin/slate setup`), saving your preference to `~/.slate/config`.
3. **Automatically installs (and keeps updated)** `/mnt/us/slate/` on the Kindle whenever the binary changes.
4. **Starts the laptop server**, opens **Presenter Studio** (`http://127.0.0.1:9877/`), and launches the native **Slate Canvas App** on your Scribe.

### Updating

Run one command from your laptop to update both sides:

```bash
./bin/slate update
```

This pulls the latest code, downloads the latest prebuilt `slate-kindle` release binary, and pushes it to your Scribe (immediately if awake, or automatically on your next `./bin/slate` launch).

### Common Commands

```bash
./bin/slate                # Start native Kindle Slate App + Mac Studio (Ctrl+C stops both)
./bin/slate update         # Pull latest release & auto-update Kindle binary
./bin/slate setup          # Configure or switch Kindle Scribe host & transport
./bin/slate --shadow       # Backup Shadow Mode (write in Kindle Notebook or Zotero)
./bin/slate --usb          # Stream over USB networking (<1 ms latency + charges Scribe)
./bin/slate --tailscale    # Stream over Tailscale SOCKS5h
./bin/slate --kindle H     # Target a specific SSH host (e.g. root@192.168.15.244)
./bin/slate deploy         # Push binary to Kindle (--rebuild cross-compiles via Docker)
./bin/slate stop           # Force-stop both Kindle and laptop cleanly
```

---

## Sharing in Zoom / Google Meet / OBS

- **Best (Dual-Monitor or Split View):** Click **Stage** in the top-right corner of Presenter Studio to open `http://127.0.0.1:9877/stage` in a clean window, and share *that* window in Zoom. Your audience sees only the blackboard — never your controls or drawers.
- **Single Window:** Share the main Presenter Studio window and press **`H`** to hide all controls.
- **OBS Virtual Camera:** Add a `Browser Source` pointing to `http://127.0.0.1:9877/stage` (`1920×1080`) and enable **Start Virtual Camera**.

---

## Keyboard Shortcuts (Presenter Studio)

| Key | Action |
|---|---|
| `D` | Toggle **Dual-Board Sliding Blackboard** |
| `H` | Toggle single-window Presentation Mode (hide controls) |
| `B` / `G` / `M` / `W` | Switch theme: **Slate** / **Chalkboard** / **Midnight** / **Paper** |
| `1`–`5` | Chalk/ink color |
| `←` / `→` | Previous / Next page |
| `N` | Insert new blank page |
| `⌘Z` / `⇧⌘Z` | Undo / Redo |
| `R` | Rotate board 90° |
| `T` | Cycle grid template (Blank / Ruled / Dots / Graph) |
| `P` / `E` / `C` | Pen / Eraser / Clear page |
| Hold `L` | Mouse laser pointer (for testing without a Kindle) |
| `?` | Show shortcut cheat-sheet |

---

## Architecture

```text
Kindle Scribe (slate-kindle, ~346 KB)       Laptop (server/slate, stdlib)        Browser (Zoom / OBS)
─────────────────────────────────────       ─────────────────────────────        ────────────────────
/dev/input/event* (Wacom EMR)    SLTE v1    TCP :9876  ──▶  BoardState           /       Presenter Studio
X11 + FBInk (MIT-SHM + WetInk) ◀─────────▶  HTTP + WS :9877 ──────────────────▶  /stage  Clean Broadcast
5-tool native icon toolbox      16 B/evt    Atomic ~/.slate/sessions/            Dual-Board, Laser, PDF
```

- **Wire protocol:** See [protocol/SPEC.md](protocol/SPEC.md) for the compact little-endian `SLTE` binary framing (`< 3 KB/s` at 180 Hz EMR sampling, outbound-first TCP with built-in RFC 1928 SOCKS5h support).
- **Zero pip dependencies:** The laptop server uses pure Python 3 `asyncio` stdlib (PDF slide import uses `mutool` or `pdftoppm` if installed).
- **Zero npm/bundler bloat:** The browser studio uses native ES modules served directly from `server/web/`.

---

## Building from Source & Tests

```bash
# Run native C++ PenDecoder tests + desktop simulator build
make -C kindle sim test

# Run Python server, model, persistence, PDF import & E2E simulator tests
uv run python -m unittest discover -s tests -v

# Cross-compile the ARM hard-float Kindle binary (requires kindlehf Docker toolchain)
make -C kindle kindle
```

---

## License & Acknowledgments

Licensed under **GPL-3.0-or-later** — see [LICENSE](LICENSE). Includes [FBInk](https://github.com/NiLuJe/FBInk) (GPL-3.0-or-later) for Kindle e-ink waveform refresh and [MathJax v3](https://www.mathjax.org/) (`tex-svg.js`, Apache-2.0) for offline TeX typesetting.

- Uses [FBInk](https://github.com/NiLuJe/FBInk) by NiLuJe (GPL-3.0-or-later) for fast e-ink partial refreshes and Kindle Scribe Colorsoft framebuffer support.
- Kindle Scribe `WetInkHandler` and `PenDecoder` architecture adapted from [zotero-for-kindle](https://github.com/ievlevpn/zotero-for-kindle).
