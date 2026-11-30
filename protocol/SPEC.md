# Slate Wire Protocol (`SLTE` v1)

Compact, outbound-first binary framing over a single TCP stream (Kindle → Laptop).
All multi-byte integers are **little-endian**.

## 1. Stream Handshake (`HELLO`, once per connection)

Sent immediately by the Kindle (or simulator) after connecting:

| Offset | Size | Type | Field |
|---:|---:|---|---|
| 0 | 4 | `char[4]` | Magic `"SLTE"` (`0x53 0x4C 0x54 0x45`) |
| 4 | 1 | `u8` | Protocol version (`1`) |
| 5 | 1 | `u8` | Flags (`bit 0`: shadow mode, `bit 1`: color e-ink panel) |
| 6 | 2 | `u16` | Logical canvas width in px (after rotation) |
| 8 | 2 | `u16` | Logical canvas height in px (after rotation) |
| 10 | 2 | `u16` | Maximum pressure value (e.g. `4095`; `0` = binary pressure) |
| 12 | 2 | `u16` | Device name length `N` (bytes, UTF-8, `0..128`) |
| 14 | `N` | `u8[N]` | Device name (e.g. `"Kindle Scribe"`) |

## 2. Event Frames

After `HELLO`, the stream carries framed messages:

| Offset | Size | Type | Field |
|---:|---:|---|---|
| 0 | 1 | `u8` | Message type |
| 1 | `L` | bytes | Fixed-size payload determined by type |

### Pen Event Frames (`16` bytes total: `1` type + `15` payload)

Types:
- `0x01` — `PEN_NEAR` (hovering in range; used for live cursor & laser pointer)
- `0x02` — `PEN_DOWN` (tip touches glass; starts a stroke)
- `0x03` — `PEN_MOVE` (tip moving on glass; extends stroke)
- `0x04` — `PEN_UP` (tip lifted; commits stroke)
- `0x05` — `PEN_LEAVE` (stylus left EMR sensing range)

Payload (`15` bytes):

| Offset | Size | Type | Field |
|---:|---:|---|---|
| 1 | 2 | `u16` | `x` in `0..65535` (normalized `0.0..1.0` across canvas width) |
| 3 | 2 | `u16` | `y` in `0..65535` (normalized `0.0..1.0` across canvas height) |
| 5 | 2 | `u16` | `pressure` in `0..65535` (normalized `0.0..1.0`) |
| 7 | 1 | `u8` | `flags`: `bit 0` = eraser end, `bit 1` = side button (laser when hovering) |
| 8 | 8 | `u64` | Monotonic timestamp in milliseconds |

Why normalized `u16` coordinates?
- Resolution-independent across Scribe generations (1860×2480, Colorsoft, etc.) and aspect ratios while preserving sub-pixel precision (`1/65535` ≈ `0.03 px`).
- Fixed 16-byte wire size: at 180 Hz EMR sampling, peak continuous writing uses **< 3 KB/s**.

### Control Frames (`1` byte total, no payload)

- `0x10` — `CTRL_UNDO`
- `0x11` — `CTRL_REDO`
- `0x12` — `CTRL_CLEAR`
- `0x13` — `CTRL_PAGE_NEXT`
- `0x14` — `CTRL_PAGE_PREV`
- `0x15` — `CTRL_PAGE_NEW`
- `0x1F` — `CTRL_PING` (keepalive)

### Tool Frame (`4` bytes total: `1` type + `3` payload)

- `0x20` — `SET_TOOL`
  - `u8 tool`: `0` = pen, `1` = highlighter, `2` = eraser, `3` = marker, `4` = pencil, `6` = laser
  - `u8 color_idx`: semantic palette slot (`0` = primary chalk/ink, `1` = accent blue, `2` = accent gold, `3` = accent coral, `4` = accent mint)
  - `u8 width_10x`: nominal stroke width × 10 (e.g. `28` = `2.8`)

### Canvas Resize / Rotation Frame (`5` bytes total: `1` type + `4` payload)

- `0x21` — `SET_CANVAS`
  - `u16 width`: new logical canvas width in px (after device rotation)
  - `u16 height`: new logical canvas height in px (after device rotation)

### Device Status Telemetry Frame (`4` bytes total: `1` type + `3` payload)

- `0x22` — `DEVICE_STATUS`
  - `u8 battery_pct`: `0..100` (`255` = unknown)
  - `i8 rssi_dbm`: Wi-Fi RSSI in dBm (`0` = unknown)
  - `u8 flags`: `bit 0` = charging

### Template Frame (`2` bytes total: `1` type + `1` payload)

- `0x23` — `SET_TEMPLATE`
  - `u8 template_id`: `0` = blank, `1` = ruled, `2` = dots, `3` = graph

### Geometric Snap Frame (Kindle → Server, variable length)

- `0x24` — `SNAP_STROKE`
  - `u16 point_count`
  - `point_count × (u16 nx, u16 ny, u16 np)`: replaces the most recently committed stroke with snapped geometry (line, arrow, rectangle, or circle)

### Lasso Move Frame (Kindle → Server, variable length)

- `0x25` — `MOVE_STROKES`
  - `i16 dx_q`, `i16 dy_q`: normalized shift scaled by `32767` (`-1.0 .. +1.0`)
  - `u16 count`, followed by `count × u16` stroke indices on the current page

### Page Navigation & Overview Frames (Kindle → Server)

- `0x26` — `PAGE_GOTO` (`3` bytes total): `u16 page_index` — jump directly to a page.
- `0x27` — `PAGE_DELETE` (`3` bytes total): `u16 page_index` (`0xFFFF` = active page) — delete a page and sync the neighbor page.
- `0x28` — `REQ_OVERVIEW` (`5` bytes total): `u16 offset`, `u16 limit` — request a paginated window of lightweight page preview cards.
- `0x29` — `EDIT_STROKES` (variable length): `u8 op` (`1` = delete, `2` = recolor to `arg`, `3` = duplicate with `(+0.035, +0.035)` offset), `u8 arg`, `u16 count`, followed by `count × u16` stroke indices on the current page.

### Page Hydration Frame (Server → Kindle, variable length)

- `0x30` — `SYNC_PAGE`
  - `u32 payload_len`: byte length of the following payload (max 4 MB)
  - Payload:
    - `u16 page_index`, `u16 page_count`, `u8 template_id`, `u8 tool_id`, `u8 color_idx`, `u8 width_10x`, `u16 stroke_count`
    - For each stroke: `u8 tool_id`, `u8 color_idx`, `u8 width_10x`, `u16 point_count`, followed by `point_count × (u16 nx, u16 ny, u16 np)`.

### Slide / Image Backdrop Frame (Server → Kindle, variable length)

- `0x31` — `SYNC_BACKDROP`
  - `u32 payload_len`: `0` clears the backdrop; otherwise `5 + len(zlib_pixels)` (max 4 MB)
  - Payload (when `payload_len > 0`):
    - `u16 width`, `u16 height`, `u8 channels` (`1` = 8-bit grayscale for B&W Scribe, `3` = 24-bit RGB for Colorsoft)
    - `zlib`-compressed packed pixel bytes (`width × height × channels`)

### Page Overview Window Frame (Server → Kindle, variable length)

- `0x32` — `SYNC_OVERVIEW`
  - `u32 payload_len`: byte length of the following payload (max 4 MB)
  - Payload:
    - `u16 total_pages`, `u16 current_index`, `u16 offset`, `u16 card_count`
    - For each card: `u16 page_index`, `u8 flags` (`bit 0` = backdrop/layers, `bit 1` = pinned), `u8 label_len`, `u16 stroke_count`, `label_bytes`, downsampled strokes (`u8 tool`, `u8 color`, `u16 pt_count`, `pt_count × (u8 x, u8 y)`), and optional miniature backdrop/layer composite (`u16 thumb_w`, `u16 thumb_h`, `u8 thumb_ch`, `u32 zlen`, `zlib_pixels`).

> Control (`0x10`–`0x15`), `SET_TOOL` (`0x20`), `SET_TEMPLATE` (`0x23`), `SYNC_PAGE` (`0x30`), `SYNC_BACKDROP` (`0x31`), and `SYNC_OVERVIEW` (`0x32`) frames keep the native Kindle app 100% synchronized across multi-week lecture series and PDF slide decks.

## 3. Transport Notes

- The Kindle always dials **out** to the laptop (`TCP_NODELAY` enabled) so Kindle's default inbound firewall (`iptables`) requires zero changes.
- Supports direct **USB networking** (`192.168.15.201:9876`, `< 1 ms` latency + charging), **LAN Wi-Fi**, or **Tailscale SOCKS5h** (`ALL_PROXY=socks5h://127.0.0.1:1055` for rootless Scribe Colorsoft).
