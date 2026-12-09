#include "canvas_gfx.h"

#include <cmath>
#include <cstring>

namespace slate {

namespace {

struct Glyph {
    char ch;
    uint8_t rows[7];
};

constexpr Glyph kGlyphs[] = {
    {' ', {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00}},
    {'0', {0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E}},
    {'1', {0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E}},
    {'2', {0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F}},
    {'3', {0x1E, 0x01, 0x01, 0x0E, 0x01, 0x01, 0x1E}},
    {'4', {0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02}},
    {'5', {0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E}},
    {'6', {0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E}},
    {'7', {0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08}},
    {'8', {0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E}},
    {'9', {0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C}},
    {'/', {0x01, 0x02, 0x02, 0x04, 0x08, 0x08, 0x10}},
    {':', {0x00, 0x04, 0x04, 0x00, 0x04, 0x04, 0x00}},
    {'%', {0x18, 0x19, 0x02, 0x04, 0x08, 0x13, 0x03}},
    {'-', {0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00}},
    {'+', {0x00, 0x04, 0x04, 0x1F, 0x04, 0x04, 0x00}},
    {'?', {0x0E, 0x11, 0x01, 0x06, 0x04, 0x00, 0x04}},
    {'(', {0x02, 0x04, 0x08, 0x08, 0x08, 0x04, 0x02}},
    {')', {0x08, 0x04, 0x02, 0x02, 0x02, 0x04, 0x08}},
    {'<', {0x02, 0x04, 0x08, 0x10, 0x08, 0x04, 0x02}},
    {'>', {0x08, 0x04, 0x02, 0x01, 0x02, 0x04, 0x08}},
    {'.', {0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C}},
    {'A', {0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}},
    {'B', {0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E}},
    {'C', {0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E}},
    {'D', {0x1C, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1C}},
    {'E', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F}},
    {'F', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10}},
    {'G', {0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F}},
    {'H', {0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}},
    {'I', {0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E}},
    {'J', {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C}},
    {'K', {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11}},
    {'L', {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F}},
    {'M', {0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11}},
    {'N', {0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11}},
    {'O', {0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
    {'P', {0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10}},
    {'Q', {0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D}},
    {'R', {0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11}},
    {'S', {0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E}},
    {'T', {0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}},
    {'U', {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
    {'V', {0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04}},
    {'W', {0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11}},
    {'X', {0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11}},
    {'Y', {0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04}},
    {'Z', {0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F}},
};

const uint8_t* findGlyph(char c) {
    if (c >= 'a' && c <= 'z') c = static_cast<char>(c - 'a' + 'A');
    for (const auto& g : kGlyphs) {
        if (g.ch == c) return g.rows;
    }
    return kGlyphs[0].rows;
}

}  // namespace

void CanvasGfx::resize(int w, int h) {
    w_ = std::max(1, w);
    h_ = std::max(1, h);
    buf_.assign(static_cast<size_t>(w_) * h_ * 3, 255);
}

void CanvasGfx::putPixel(int x, int y, RGB c, uint8_t alpha) {
    if (x < 0 || y < 0 || x >= w_ || y >= h_) return;
    uint8_t* p = buf_.data() + (static_cast<size_t>(y) * w_ + x) * 3;
    if (alpha == 255) {
        p[0] = c.r;
        p[1] = c.g;
        p[2] = c.b;
    } else if (alpha > 0) {
        const uint16_t a = alpha;
        const uint16_t inv = 255 - a;
        p[0] = static_cast<uint8_t>((c.r * a + p[0] * inv) / 255);
        p[1] = static_cast<uint8_t>((c.g * a + p[1] * inv) / 255);
        p[2] = static_cast<uint8_t>((c.b * a + p[2] * inv) / 255);
    }
}

void CanvasGfx::putPixelDarken(int x, int y, RGB tint) {
    if (x < 0 || y < 0 || x >= w_ || y >= h_) return;
    uint8_t* p = buf_.data() + (static_cast<size_t>(y) * w_ + x) * 3;
    if (tint.r < p[0]) p[0] = tint.r;
    if (tint.g < p[1]) p[1] = tint.g;
    if (tint.b < p[2]) p[2] = tint.b;
}

void CanvasGfx::fill(RGB c) {
    fillRect({0, 0, w_, h_}, c);
}

void CanvasGfx::fillRect(Rect r, RGB c) {
    r = r.clipped(w_, h_);
    if (r.empty()) return;
    for (int y = r.y; y < r.y + r.h; ++y) {
        uint8_t* row = buf_.data() + (static_cast<size_t>(y) * w_ + r.x) * 3;
        for (int x = 0; x < r.w; ++x) {
            row[x * 3 + 0] = c.r;
            row[x * 3 + 1] = c.g;
            row[x * 3 + 2] = c.b;
        }
    }
}

void CanvasGfx::fillRectBlend(Rect r, RGB c, uint8_t alpha) {
    r = r.clipped(w_, h_);
    if (r.empty()) return;
    for (int y = r.y; y < r.y + r.h; ++y) {
        for (int x = r.x; x < r.x + r.w; ++x) {
            putPixel(x, y, c, alpha);
        }
    }
}

void CanvasGfx::strokeRect(Rect r, RGB c, int t) {
    fillRect({r.x, r.y, r.w, t}, c);
    fillRect({r.x, r.y + r.h - t, r.w, t}, c);
    fillRect({r.x, r.y, t, r.h}, c);
    fillRect({r.x + r.w - t, r.y, t, r.h}, c);
}

void CanvasGfx::strokeDashedRect(Rect r, RGB c, int t, int dashLen, int gapLen) {
    if (r.empty() || dashLen <= 0) return;
    const int step = dashLen + std::max(1, gapLen);
    for (int x = r.x; x < r.x + r.w; x += step) {
        const int dw = std::min(dashLen, r.x + r.w - x);
        fillRect({x, r.y, dw, t}, c);
        fillRect({x, r.y + r.h - t, dw, t}, c);
    }
    for (int y = r.y; y < r.y + r.h; y += step) {
        const int dh = std::min(dashLen, r.y + r.h - y);
        fillRect({r.x, y, t, dh}, c);
        fillRect({r.x + r.w - t, y, t, dh}, c);
    }
}

void CanvasGfx::blitRgbFit(Rect dst, const uint8_t* srcRgb, int srcW, int srcH) {
    if (!srcRgb || srcW <= 0 || srcH <= 0 || dst.empty()) return;
    const double scale = std::min(static_cast<double>(dst.w) / srcW, static_cast<double>(dst.h) / srcH);
    const int dw = std::max(1, static_cast<int>(srcW * scale + 0.5));
    const int dh = std::max(1, static_cast<int>(srcH * scale + 0.5));
    const int ox = dst.x + (dst.w - dw) / 2;
    const int oy = dst.y + (dst.h - dh) / 2;
    const Rect clip = Rect{ox, oy, dw, dh}.clipped(w_, h_);
    if (clip.empty()) return;

    std::vector<int> xMap(static_cast<size_t>(clip.w));
    for (int i = 0; i < clip.w; ++i) {
        const int dx = (clip.x + i) - ox;
        xMap[static_cast<size_t>(i)] = std::clamp(static_cast<int>((static_cast<int64_t>(dx) * srcW) / dw), 0, srcW - 1) * 3;
    }
    for (int y = clip.y; y < clip.y + clip.h; ++y) {
        const int dy = y - oy;
        const int sy = std::clamp(static_cast<int>((static_cast<int64_t>(dy) * srcH) / dh), 0, srcH - 1);
        const uint8_t* srow = srcRgb + static_cast<size_t>(sy) * srcW * 3;
        uint8_t* drow = buf_.data() + (static_cast<size_t>(y) * w_ + clip.x) * 3;
        for (int i = 0; i < clip.w; ++i) {
            const int sx3 = xMap[static_cast<size_t>(i)];
            drow[i * 3 + 0] = srow[sx3 + 0];
            drow[i * 3 + 1] = srow[sx3 + 1];
            drow[i * 3 + 2] = srow[sx3 + 2];
        }
    }
}

void CanvasGfx::fillRoundRect(Rect r, int radius, RGB c) {
    if (r.empty()) return;
    radius = std::min({radius, r.w / 2, r.h / 2});
    fillRect({r.x + radius, r.y, r.w - 2 * radius, r.h}, c);
    fillRect({r.x, r.y + radius, r.w, r.h - 2 * radius}, c);
    fillCircle(r.x + radius, r.y + radius, radius, c);
    fillCircle(r.x + r.w - 1 - radius, r.y + radius, radius, c);
    fillCircle(r.x + radius, r.y + r.h - 1 - radius, radius, c);
    fillCircle(r.x + r.w - 1 - radius, r.y + r.h - 1 - radius, radius, c);
}

void CanvasGfx::strokeRoundRect(Rect r, int radius, RGB c, int thickness) {
    if (r.empty()) return;
    radius = std::min({radius, r.w / 2, r.h / 2});
    const int x0 = r.x, y0 = r.y, x1 = r.x + r.w - 1, y1 = r.y + r.h - 1;
    fillRect({x0 + radius, y0, r.w - 2 * radius, thickness}, c);
    fillRect({x0 + radius, y1 - thickness + 1, r.w - 2 * radius, thickness}, c);
    fillRect({x0, y0 + radius, thickness, r.h - 2 * radius}, c);
    fillRect({x1 - thickness + 1, y0 + radius, thickness, r.h - 2 * radius}, c);
    const int corners[4][2] = {
        {x0 + radius, y0 + radius},
        {x1 - radius, y0 + radius},
        {x0 + radius, y1 - radius},
        {x1 - radius, y1 - radius},
    };
    const int rOut = radius * radius;
    const int rIn = std::max(0, radius - thickness) * std::max(0, radius - thickness);
    for (int ci = 0; ci < 4; ++ci) {
        const int cx = corners[ci][0], cy = corners[ci][1];
        const int sx = (ci % 2 == 0) ? -radius : 0;
        const int ex = (ci % 2 == 0) ? 0 : radius;
        const int sy = (ci < 2) ? -radius : 0;
        const int ey = (ci < 2) ? 0 : radius;
        for (int dy = sy; dy <= ey; ++dy) {
            for (int dx = sx; dx <= ex; ++dx) {
                int d2 = dx * dx + dy * dy;
                if (d2 <= rOut && d2 >= rIn) putPixel(cx + dx, cy + dy, c, 255);
            }
        }
    }
}

void CanvasGfx::fillCircle(int cx, int cy, int r, RGB c, uint8_t alpha) {
    if (r <= 0) {
        putPixel(cx, cy, c, alpha);
        return;
    }
    const int r2 = r * r;
    for (int dy = -r; dy <= r; ++dy) {
        for (int dx = -r; dx <= r; ++dx) {
            if (dx * dx + dy * dy <= r2) putPixel(cx + dx, cy + dy, c, alpha);
        }
    }
}

void CanvasGfx::strokeCircle(int cx, int cy, int r, RGB c, int thickness) {
    const int rOut = r * r;
    const int rIn = std::max(0, r - thickness) * std::max(0, r - thickness);
    for (int dy = -r; dy <= r; ++dy) {
        for (int dx = -r; dx <= r; ++dx) {
            int d2 = dx * dx + dy * dy;
            if (d2 <= rOut && d2 >= rIn) putPixel(cx + dx, cy + dy, c, 255);
        }
    }
}

Rect CanvasGfx::drawSegment(int x0, int y0, int x1, int y1, float radius, RGB c, uint8_t alpha, Rect clip) {
    const float r = std::max(0.8f, radius);
    const int pad = static_cast<int>(std::ceil(r)) + 2;
    Rect bbox = Rect{
        std::min(x0, x1) - pad,
        std::min(y0, y1) - pad,
        std::abs(x1 - x0) + 2 * pad + 1,
        std::abs(y1 - y0) + 2 * pad + 1,
    }.clipped(w_, h_);
    if (!clip.empty()) bbox = bbox.intersected(clip);
    if (bbox.empty()) return bbox;

    const float dx = static_cast<float>(x1 - x0);
    const float dy = static_cast<float>(y1 - y0);
    const float lenSq = dx * dx + dy * dy;
    const float invLenSq = (lenSq > 0.001f) ? (1.0f / lenSq) : 0.0f;
    const float rSq = r * r;
    const bool clampScanX = std::fabs(dy) > 0.5f && bbox.w > 2 * pad + 4;
    const float slopeX = clampScanX ? (dx / dy) : 0.0f;
    const float halfSpanX = clampScanX ? (r * std::sqrt(lenSq) / std::fabs(dy) + 1.5f) : 0.0f;
    const int xMaxLimit = bbox.x + bbox.w - 1;

    for (int py = bbox.y; py < bbox.y + bbox.h; ++py) {
        int xs = bbox.x;
        int xe = xMaxLimit;
        if (clampScanX) {
            const float xc = static_cast<float>(x0) + static_cast<float>(py - y0) * slopeX;
            xs = std::max(bbox.x, static_cast<int>(std::floor(xc - halfSpanX)));
            xe = std::min(xMaxLimit, static_cast<int>(std::ceil(xc + halfSpanX)));
        }
        const float pyRel = static_cast<float>(py - y0);
        const float pyDot = pyRel * dy;
        for (int px = xs; px <= xe; ++px) {
            float t = 0.0f;
            if (invLenSq > 0.0f) {
                t = std::clamp((static_cast<float>(px - x0) * dx + pyDot) * invLenSq, 0.0f, 1.0f);
            }
            const float ex = static_cast<float>(px - x0) - t * dx;
            const float ey = pyRel - t * dy;
            if (ex * ex + ey * ey <= rSq) putPixel(px, py, c, alpha);
        }
    }
    return bbox;
}

Rect CanvasGfx::drawSegmentDarken(int x0, int y0, int x1, int y1, float radius, RGB tint, Rect clip) {
    const float r = std::max(1.5f, radius);
    const int pad = static_cast<int>(std::ceil(r)) + 2;
    Rect bbox = Rect{
        std::min(x0, x1) - pad,
        std::min(y0, y1) - pad,
        std::abs(x1 - x0) + 2 * pad + 1,
        std::abs(y1 - y0) + 2 * pad + 1,
    }.clipped(w_, h_);
    if (!clip.empty()) bbox = bbox.intersected(clip);
    if (bbox.empty()) return bbox;

    const float dx = static_cast<float>(x1 - x0);
    const float dy = static_cast<float>(y1 - y0);
    const float lenSq = dx * dx + dy * dy;
    const float invLenSq = (lenSq > 0.001f) ? (1.0f / lenSq) : 0.0f;
    const float rSq = r * r;
    const bool clampScanX = std::fabs(dy) > 0.5f && bbox.w > 2 * pad + 4;
    const float slopeX = clampScanX ? (dx / dy) : 0.0f;
    const float halfSpanX = clampScanX ? (r * std::sqrt(lenSq) / std::fabs(dy) + 1.5f) : 0.0f;
    const int xMaxLimit = bbox.x + bbox.w - 1;

    for (int py = bbox.y; py < bbox.y + bbox.h; ++py) {
        int xs = bbox.x;
        int xe = xMaxLimit;
        if (clampScanX) {
            const float xc = static_cast<float>(x0) + static_cast<float>(py - y0) * slopeX;
            xs = std::max(bbox.x, static_cast<int>(std::floor(xc - halfSpanX)));
            xe = std::min(xMaxLimit, static_cast<int>(std::ceil(xc + halfSpanX)));
        }
        const float pyRel = static_cast<float>(py - y0);
        const float pyDot = pyRel * dy;
        for (int px = xs; px <= xe; ++px) {
            float t = 0.0f;
            if (invLenSq > 0.0f) {
                t = std::clamp((static_cast<float>(px - x0) * dx + pyDot) * invLenSq, 0.0f, 1.0f);
            }
            const float ex = static_cast<float>(px - x0) - t * dx;
            const float ey = pyRel - t * dy;
            if (ex * ex + ey * ey <= rSq) putPixelDarken(px, py, tint);
        }
    }
    return bbox;
}

void CanvasGfx::drawIcon(Rect r, IconKind kind, RGB fg, RGB bg) {
    const int cx = r.x + r.w / 2;
    const int cy = r.y + r.h / 2;
    const int s = std::min(r.w, r.h);
    const int u = std::max(1, s / 24);  // unit ~3px on 74px buttons

    auto line = [&](int ax, int ay, int bx, int by, float rad, RGB col) {
        drawSegment(cx + ax * u, cy + ay * u, cx + bx * u, cy + by * u, rad * u, col);
    };

    switch (kind) {
        case IconKind::Pen: {
            // Classic fountain pen nib pointing down-left
            line(-7, 7, 1, -1, 1.2f, fg);
            line(-7, 7, -3, -3, 1.2f, fg);
            line(-7, 7, 3, 3, 1.2f, fg);
            line(-3, -3, 3, -7, 1.3f, fg);
            line(3, 3, 7, -3, 1.3f, fg);
            line(3, -7, 7, -3, 1.4f, fg);
            fillCircle(cx + 0 * u, cy + 0 * u, std::max(2, u * 3 / 2), fg);
            break;
        }
        case IconKind::Marker: {
            // Bold broad felt-tip marker
            line(-6, 6, 5, -5, 3.2f, fg);
            line(-8, 8, -5, 5, 1.7f, fg);
            // Collar notch in bg color for unmistakable marker silhouette
            line(-3, 0, 0, 3, 0.95f, bg);
            break;
        }
        case IconKind::Pencil: {
            // Sharp slender pencil with tip & eraser band
            line(-5, 5, 5, -5, 1.8f, fg);
            line(-8, 8, -5, 5, 0.9f, fg);
            line(2, -5, 5, -2, 0.85f, bg);
            line(-5, 2, -2, 5, 0.8f, bg);
            break;
        }
        case IconKind::Highlighter: {
            // Angled chisel highlighter + soft highlight bar underneath
            line(-7, 7, 7, 7, 1.7f, RGB{
                static_cast<uint8_t>((fg.r + bg.r) / 2),
                static_cast<uint8_t>((fg.g + bg.g) / 2),
                static_cast<uint8_t>((fg.b + bg.b) / 2)});
            line(-3, 3, 5, -5, 2.7f, fg);
            line(-6, 5, -2, 1, 1.5f, fg);
            line(-1, -1, 2, 2, 0.8f, bg);
            break;
        }
        case IconKind::Eraser: {
            // Classic tilted two-tone block eraser on baseline
            line(-7, 7, 7, 7, 1.0f, fg);
            line(-4, 4, 4, -4, 3.3f, fg);
            line(-4, 4, -1, 1, 2.3f, bg);
            line(-5, 5, 0, 0, 0.95f, fg);
            line(-3, 5, 1, 1, 0.95f, fg);
            break;
        }
        case IconKind::Lasso: {
            // Dashed selection loop + knot tail
            const int pts[8][2] = {
                {-6, -2}, {-4, -6}, {1, -7}, {6, -4},
                {7, 1},   {3, 4},   {-2, 4}, {-6, 2},
            };
            for (int i = 0; i < 8; i += 2) {
                line(pts[i][0], pts[i][1], pts[(i + 1) % 8][0], pts[(i + 1) % 8][1], 1.1f, fg);
            }
            // Loop knot & tail
            fillCircle(cx - 2 * u, cy + 5 * u, std::max(2, u * 3 / 2), fg);
            line(-2, 5, -5, 8, 1.0f, fg);
            break;
        }
        case IconKind::Laser: {
            // Glowing pointer dot + radiating rays
            fillCircle(cx, cy, std::max(3, u * 3), fg);
            line(0, -8, 0, -5, 1.0f, fg);
            line(0, 5, 0, 8, 1.0f, fg);
            line(-8, 0, -5, 0, 1.0f, fg);
            line(5, 0, 8, 0, 1.0f, fg);
            line(-6, -6, -4, -4, 0.9f, fg);
            line(4, 4, 6, 6, 0.9f, fg);
            line(-6, 6, -4, 4, 0.9f, fg);
            line(4, -4, 6, -6, 0.9f, fg);
            break;
        }
        case IconKind::More: {
            // Three crisp horizontal dots (...)
            for (int dx : {-5, 0, 5}) fillCircle(cx + dx * u, cy, std::max(2, u * 3 / 2), fg);
            break;
        }
        case IconKind::Expand: {
            // Down chevron (expand hidden toolbar)
            line(-5, -2, 0, 3, 1.25f, fg);
            line(0, 3, 5, -2, 1.25f, fg);
            break;
        }
        case IconKind::TemplateBlank: {
            strokeRoundRect({cx - 6 * u, cy - 7 * u, 12 * u, 14 * u}, 2 * u, fg, std::max(2, u));
            break;
        }
        case IconKind::TemplateRuled: {
            strokeRoundRect({cx - 6 * u, cy - 7 * u, 12 * u, 14 * u}, 2 * u, fg, std::max(2, u));
            for (int y : {-3, 0, 3}) line(-4, y, 4, y, 0.65f, fg);
            break;
        }
        case IconKind::TemplateDots: {
            for (int dy : {-4, 0, 4}) {
                for (int dx : {-4, 0, 4}) {
                    fillCircle(cx + dx * u, cy + dy * u, std::max(2, u), fg);
                }
            }
            break;
        }
        case IconKind::TemplateGraph: {
            strokeRect({cx - 6 * u, cy - 6 * u, 12 * u, 12 * u}, fg, std::max(2, u));
            line(-2, -6, -2, 6, 0.6f, fg);
            line(2, -6, 2, 6, 0.6f, fg);
            line(-6, -2, 6, -2, 0.6f, fg);
            line(-6, 2, 6, 2, 0.6f, fg);
            break;
        }
        case IconKind::Undo: {
            // Crisp curved undo arrow pointing left
            line(-6, -2, 3, -2, 1.15f, fg);
            line(3, -2, 6, 1, 1.15f, fg);
            line(6, 1, 6, 4, 1.15f, fg);
            line(6, 4, 3, 6, 1.15f, fg);
            line(3, 6, -1, 6, 1.15f, fg);
            line(-6, -2, -2, -6, 1.15f, fg);
            line(-6, -2, -2, 2, 1.15f, fg);
            break;
        }
        case IconKind::Redo: {
            // Crisp curved redo arrow pointing right
            line(6, -2, -3, -2, 1.15f, fg);
            line(-3, -2, -6, 1, 1.15f, fg);
            line(-6, 1, -6, 4, 1.15f, fg);
            line(-6, 4, -3, 6, 1.15f, fg);
            line(-3, 6, 1, 6, 1.15f, fg);
            line(6, -2, 2, -6, 1.15f, fg);
            line(6, -2, 2, 2, 1.15f, fg);
            break;
        }
        case IconKind::Clear: {
            // Trash can icon
            line(-6, -5, 6, -5, 1.0f, fg);
            line(-2, -7, 2, -7, 1.0f, fg);
            line(-5, -5, -4, 7, 1.0f, fg);
            line(5, -5, 4, 7, 1.0f, fg);
            line(-4, 7, 4, 7, 1.0f, fg);
            line(-1, -2, -1, 4, 0.85f, fg);
            line(2, -2, 2, 4, 0.85f, fg);
            break;
        }
        case IconKind::PagePrev: {
            line(3, -6, -3, 0, 1.25f, fg);
            line(-3, 0, 3, 6, 1.25f, fg);
            break;
        }
        case IconKind::PageNext: {
            line(-3, -6, 3, 0, 1.25f, fg);
            line(3, 0, -3, 6, 1.25f, fg);
            break;
        }
        case IconKind::PageNew: {
            line(-6, 0, 6, 0, 1.25f, fg);
            line(0, -6, 0, 6, 1.25f, fg);
            break;
        }
        case IconKind::Refresh: {
            // Circular refresh arrow
            strokeCircle(cx, cy, 6 * u, fg, std::max(2, u + 1));
            fillRect({cx + 1 * u, cy - 8 * u, 7 * u, 6 * u}, bg);
            line(2, -6, 6, -2, 1.1f, fg);
            line(6, -2, 6, -7, 1.1f, fg);
            line(6, -2, 1, -2, 1.1f, fg);
            break;
        }
        case IconKind::Close: {
            line(-5, -5, 5, 5, 1.25f, fg);
            line(5, -5, -5, 5, 1.25f, fg);
            break;
        }
    }
}

int CanvasGfx::measureText(const std::string& text, int scale) const {
    if (text.empty()) return 0;
    return static_cast<int>(text.size()) * 6 * scale - scale;
}

int CanvasGfx::drawText(int x, int y, const std::string& text, int scale, RGB c) {
    int cx = x;
    for (char ch : text) {
        const uint8_t* rows = findGlyph(ch);
        for (int r = 0; r < 7; ++r) {
            for (int col = 0; col < 5; ++col) {
                if (rows[r] & (1 << (4 - col))) {
                    fillRect({cx + col * scale, y + r * scale, scale, scale}, c);
                }
            }
        }
        cx += 6 * scale;
    }
    return cx - x;
}

bool CanvasGfx::regionHasColor(Rect r) const {
    r = r.clipped(w_, h_);
    for (int y = r.y; y < r.y + r.h; ++y) {
        const uint8_t* row = buf_.data() + (static_cast<size_t>(y) * w_ + r.x) * 3;
        for (int x = 0; x < r.w; ++x) {
            if (row[x * 3 + 0] != row[x * 3 + 1] || row[x * 3 + 1] != row[x * 3 + 2]) return true;
        }
    }
    return false;
}

}  // namespace slate
