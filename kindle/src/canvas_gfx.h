#pragma once
// Self-contained RGB24 software canvas renderer for Kindle e-ink UI & strokes.
// Supports darken-blend highlighters (naturally under black ink, zero overlap
// dark spots), crisp geometric 300 ppi toolbar icons, and bitmap numerals.

#include <algorithm>
#include <cstdint>
#include <string>
#include <vector>

namespace slate {

struct RGB {
    uint8_t r = 0, g = 0, b = 0;
    bool isColored() const { return r != g || g != b; }
    uint8_t luma() const {
        return static_cast<uint8_t>((77 * r + 150 * g + 29 * b) >> 8);
    }
};

struct Rect {
    int x = 0, y = 0, w = 0, h = 0;
    bool empty() const { return w <= 0 || h <= 0; }
    bool contains(int px, int py) const {
        return px >= x && py >= y && px < x + w && py < y + h;
    }
    void unite(Rect o) {
        if (o.empty()) return;
        if (empty()) {
            *this = o;
            return;
        }
        int x1 = std::min(x, o.x);
        int y1 = std::min(y, o.y);
        int x2 = std::max(x + w, o.x + o.w);
        int y2 = std::max(y + h, o.y + o.h);
        x = x1; y = y1; w = x2 - x1; h = y2 - y1;
    }
    Rect clipped(int maxW, int maxH) const {
        int x1 = std::max(0, x);
        int y1 = std::max(0, y);
        int x2 = std::min(maxW, x + w);
        int y2 = std::min(maxH, y + h);
        return {x1, y1, std::max(0, x2 - x1), std::max(0, y2 - y1)};
    }
    Rect intersected(Rect o) const {
        int x1 = std::max(x, o.x);
        int y1 = std::max(y, o.y);
        int x2 = std::min(x + w, o.x + o.w);
        int y2 = std::min(y + h, o.y + o.h);
        return {x1, y1, std::max(0, x2 - x1), std::max(0, y2 - y1)};
    }
};

// Kindle e-ink paper palette (maps 1:1 to Slate's 5 semantic color slots)
constexpr RGB kEinkColors[5] = {
    {0, 0, 0},        // 0: Pure black on e-ink (zero A2 halftoning -> Chalk White on Slate)
    {25, 88, 210},    // 1: Sky / Cobalt Blue
    {195, 118, 12},   // 2: Gold / Amber
    {205, 36, 56},    // 3: Coral / Crimson Red
    {18, 128, 92},    // 4: Mint / Forest Green
};

// Clean pastel tints for darken-blend highlighters on Colorsoft (and soft gray on B&W Scribe)
constexpr RGB kEinkHiTints[5] = {
    {255, 238, 138},  // 0: Warm yellow (when highlighting with primary slot)
    {176, 218, 255},  // 1: Pastel sky
    {255, 235, 130},  // 2: Warm gold
    {255, 192, 198},  // 3: Pastel coral
    {174, 240, 206},  // 4: Pastel mint
};
constexpr RGB kBwHiTint{212, 212, 212};

enum class IconKind {
    Pen,
    Marker,
    Pencil,
    Highlighter,
    Eraser,
    Lasso,
    Laser,
    TemplateBlank,
    TemplateRuled,
    TemplateDots,
    TemplateGraph,
    Undo,
    Redo,
    Clear,
    PagePrev,
    PageNext,
    PageNew,
    More,
    Expand,
    Refresh,
    Close,
};

class CanvasGfx {
public:
    CanvasGfx() = default;
    CanvasGfx(int w, int h) { resize(w, h); }

    void resize(int w, int h);
    int width() const { return w_; }
    int height() const { return h_; }
    const uint8_t* rgbData() const { return buf_.data(); }

    void fill(RGB c);
    void fillRect(Rect r, RGB c);
    void fillRectBlend(Rect r, RGB c, uint8_t alpha);
    void strokeRect(Rect r, RGB c, int thickness = 2);
    void strokeDashedRect(Rect r, RGB c, int thickness = 3, int dashLen = 14, int gapLen = 10);
    void fillRoundRect(Rect r, int radius, RGB c);
    void strokeRoundRect(Rect r, int radius, RGB c, int thickness = 2);
    void fillCircle(int cx, int cy, int r, RGB c, uint8_t alpha = 255);
    void strokeCircle(int cx, int cy, int r, RGB c, int thickness = 2);

    // Aspect-preserving (contain) blit of an RGB24 slide backdrop into `dst`
    void blitRgbFit(Rect dst, const uint8_t* srcRgb, int srcW, int srcH);

    // Draws a smooth thick round-cap segment and returns its bounding box.
    Rect drawSegment(int x0, int y0, int x1, int y1, float radius, RGB c, uint8_t alpha = 255, Rect clip = {});

    // Darken/min-channel blend for highlighters: flows naturally BEHIND black ink
    // with zero darker joints where consecutive stroke segments overlap!
    Rect drawSegmentDarken(int x0, int y0, int x1, int y1, float radius, RGB tint, Rect clip = {});

    // Crisp vector icon centered inside `r`
    void drawIcon(Rect r, IconKind kind, RGB fg, RGB bg);

    int drawText(int x, int y, const std::string& text, int scale, RGB c);
    int measureText(const std::string& text, int scale) const;

    bool regionHasColor(Rect r) const;

private:
    void putPixel(int x, int y, RGB c, uint8_t alpha);
    void putPixelDarken(int x, int y, RGB tint);
    int w_ = 0, h_ = 0;
    std::vector<uint8_t> buf_;
};

}  // namespace slate
