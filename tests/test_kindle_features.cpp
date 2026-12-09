// Unit tests for Kindle hold-to-snap geometry, lasso point-in-polygon, and multi-touch gestures.

#include <cassert>
#include <cmath>
#include <cstdio>
#include <vector>

#include "pen_decoder.h"
#include "shape_snap.h"
#include "touch_gestures.h"

using namespace slate;

namespace {

void testSnapHorizontalAxis() {
    std::vector<GeomPt> raw;
    for (int i = 0; i <= 20; ++i) {
        float t = i / 20.0f;
        // Slight 2-degree tilt + tiny hand jitter
        raw.push_back({0.1f + 0.6f * t, 0.5f + 0.015f * t + 0.002f * std::sin(i * 1.1f), 0.7f});
    }
    std::vector<GeomPt> out;
    assert(snapStrokeGeometry(raw, 0.75f, out));
    assert(out.size() >= 10);
    // Snapped exactly horizontal!
    assert(std::fabs(out.front().ny - out.back().ny) < 1e-4f);
}

void testSnapArrow() {
    std::vector<GeomPt> raw;
    // Straight shaft left-to-right + short barb flick back-up
    for (int i = 0; i <= 18; ++i) {
        float t = i / 18.0f;
        raw.push_back({0.15f + 0.55f * t, 0.40f, 0.7f});
    }
    // Barb flick back & up from tip (0.70, 0.40)
    raw.push_back({0.67f, 0.38f, 0.7f});
    raw.push_back({0.64f, 0.36f, 0.7f});
    raw.push_back({0.62f, 0.35f, 0.7f});

    std::vector<GeomPt> out;
    assert(snapStrokeGeometry(raw, 0.75f, out));
    // Arrow emits shaft + two symmetric wings (> 25 points)
    assert(out.size() >= 30);
    // Should contain points both above and below the shaft y=0.40
    bool hasAbove = false, hasBelow = false;
    for (const auto& p : out) {
        if (p.ny < 0.385f) hasAbove = true;
        if (p.ny > 0.415f) hasBelow = true;
    }
    assert(hasAbove && hasBelow);
}

void testSnapCircleAndRectangle() {
    constexpr float kPi = 3.1415926535f;
    const float asp = 0.75f;

    // 1. Circle (isotropic in portrait aspect!)
    std::vector<GeomPt> circle;
    for (int i = 0; i <= 36; ++i) {
        float ang = 2.0f * kPi * (i / 36.0f);
        float r = 0.14f + 0.005f * std::sin(i * 2.0f);
        circle.push_back({0.5f + (r * std::cos(ang)) / asp, 0.5f + r * std::sin(ang), 0.65f});
    }
    std::vector<GeomPt> outC;
    assert(snapStrokeGeometry(circle, asp, outC));
    assert(outC.size() == 49);  // 48-step closed circle

    // 2. Rectangle
    std::vector<GeomPt> rect;
    auto pushEdge = [&](float x0, float y0, float x1, float y1) {
        for (int i = 0; i < 10; ++i) {
            float t = i / 10.0f;
            rect.push_back({x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, 0.7f});
        }
    };
    pushEdge(0.2f, 0.2f, 0.7f, 0.2f);
    pushEdge(0.7f, 0.2f, 0.7f, 0.6f);
    pushEdge(0.7f, 0.6f, 0.2f, 0.6f);
    pushEdge(0.2f, 0.6f, 0.2f, 0.2f);
    rect.push_back({0.2f, 0.2f, 0.7f});
    std::vector<GeomPt> outR;
    assert(snapStrokeGeometry(rect, asp, outR));
    assert(outR.size() == 41);  // 4 edges * 10 + 1

    // 3. Random handwriting squiggle must NOT snap
    std::vector<GeomPt> squiggle;
    for (int i = 0; i < 30; ++i) {
        float t = i / 29.0f;
        squiggle.push_back({0.1f + 0.5f * t, 0.5f + 0.12f * std::sin(t * 14.0f), 0.65f});
    }
    std::vector<GeomPt> outS;
    assert(!snapStrokeGeometry(squiggle, asp, outS));
}

void testLassoPolygon() {
    std::vector<GeomPt> sq = {{0.2f, 0.2f, 0.5f}, {0.6f, 0.2f, 0.5f}, {0.6f, 0.6f, 0.5f}, {0.2f, 0.6f, 0.5f}};
    assert(pointInPolygon(0.4f, 0.4f, sq));
    assert(!pointInPolygon(0.1f, 0.4f, sq));
    assert(!pointInPolygon(0.8f, 0.8f, sq));
}

void testTouchGestures() {
    PenMapping m;
    m.minX = 0; m.maxX = 1859;
    m.minY = 0; m.maxY = 2479;
    m.panelW = 1860; m.panelH = 2480;
    m.swapXY = false;
    m.quarterTurns = 0;

    TouchGestureRecognizer rec;
    rec.setMapping(m);
    rec.setIgnoreBand(0, 104);

    auto syn = [&](int64_t t) { return rec.feed(mtev::kSyn, mtev::kSynReport, 0, t); };
    auto down = [&](int slot, int id, int x, int y, int64_t t) {
        rec.feed(mtev::kAbs, mtev::kAbsMtSlot, slot, t);
        rec.feed(mtev::kAbs, mtev::kAbsMtTrackingId, id, t);
        rec.feed(mtev::kAbs, mtev::kAbsMtPosX, x, t);
        rec.feed(mtev::kAbs, mtev::kAbsMtPosY, y, t);
    };
    auto move = [&](int slot, int x, int y, int64_t t) {
        rec.feed(mtev::kAbs, mtev::kAbsMtSlot, slot, t);
        rec.feed(mtev::kAbs, mtev::kAbsMtPosX, x, t);
        rec.feed(mtev::kAbs, mtev::kAbsMtPosY, y, t);
    };
    auto up = [&](int slot, int64_t t) {
        rec.feed(mtev::kAbs, mtev::kAbsMtSlot, slot, t);
        rec.feed(mtev::kAbs, mtev::kAbsMtTrackingId, -1, t);
    };

    // 1. Two-finger swipe left -> Next page
    down(0, 1, 1000, 1000, 100);
    down(1, 2, 1060, 1100, 100);
    assert(syn(100) == TouchGesture::None);
    move(0, 700, 1010, 200);
    move(1, 760, 1105, 200);
    assert(syn(200) == TouchGesture::None);
    up(0, 260);
    up(1, 260);
    assert(syn(260) == TouchGesture::TwoFingerSwipeLeft);

    // 2. Two-finger swipe right -> Prev page
    down(0, 3, 600, 1000, 500);
    down(1, 4, 650, 1100, 500);
    syn(500);
    move(0, 920, 1005, 620);
    move(1, 970, 1110, 620);
    syn(620);
    up(0, 680);
    up(1, 680);
    assert(syn(680) == TouchGesture::TwoFingerSwipeRight);

    // 3. Two-finger quick tap -> Undo
    down(0, 5, 800, 900, 1000);
    down(1, 6, 900, 910, 1000);
    syn(1000);
    up(0, 1120);
    up(1, 1120);
    assert(syn(1120) == TouchGesture::TwoFingerTap);

    // 4. Three-finger quick tap -> Redo
    down(0, 7, 700, 900, 1500);
    down(1, 8, 820, 900, 1500);
    down(2, 9, 940, 910, 1500);
    syn(1500);
    up(0, 1650);
    up(1, 1650);
    up(2, 1650);
    assert(syn(1650) == TouchGesture::ThreeFingerTap);

    // 5. Palm rejection while pen is active -> suppressed!
    rec.suppressUntil(2500);
    down(0, 10, 800, 900, 2200);
    down(1, 11, 900, 900, 2200);
    syn(2200);
    up(0, 2300);
    up(1, 2300);
    assert(syn(2300) == TouchGesture::None);

    // 6. Touches starting in toolbar band (y < 104) -> ignored!
    down(0, 12, 800, 40, 3000);
    down(1, 13, 900, 50, 3000);
    syn(3000);
    up(0, 3100);
    up(1, 3100);
    assert(syn(3100) == TouchGesture::None);

    // 7. Arbitrary ignore rect for Left/Right/Bottom movable toolbar!
    rec.setIgnoreRect(0, 0, 104, 2480);  // Left toolbar
    down(0, 14, 50, 800, 3500);
    down(1, 15, 70, 900, 3500);
    syn(3500);
    up(0, 3600);
    up(1, 3600);
    assert(syn(3600) == TouchGesture::None);

    // Same top band (y = 40) is now active canvas when toolbar is on Left!
    down(0, 16, 800, 40, 4000);
    down(1, 17, 900, 50, 4000);
    syn(4000);
    up(0, 4100);
    up(1, 4100);
    assert(syn(4100) == TouchGesture::TwoFingerTap);

    // 8. Stationary palm + one sliding finger must NOT trigger 2-finger swipe!
    down(0, 18, 900, 1200, 4500);
    down(1, 19, 1000, 1300, 4500);
    syn(4500);
    move(0, 500, 1200, 4600);  // finger 0 moves -400 px
    move(1, 1010, 1300, 4600); // palm contact stays put (+10 px)
    syn(4600);
    up(0, 4650);
    up(1, 4650);
    assert(syn(4650) == TouchGesture::None);

    // 9. SYN_DROPPED mid-touch must reset active slots so future 2-finger swipes keep working!
    down(0, 20, 800, 1000, 5000);
    syn(5000);
    assert(rec.feed(mtev::kSyn, 3, 0, 5020) == TouchGesture::None);  // SYN_DROPPED (no lift event!)
    down(0, 21, 1000, 1000, 5200);
    down(1, 22, 1060, 1100, 5200);
    syn(5200);
    move(0, 700, 1000, 5300);
    move(1, 760, 1100, 5300);
    syn(5300);
    up(0, 5360);
    up(1, 5360);
    assert(syn(5360) == TouchGesture::TwoFingerSwipeLeft);
}

}  // namespace

int main() {
    testSnapHorizontalAxis();
    testSnapArrow();
    testSnapCircleAndRectangle();
    testLassoPolygon();
    testTouchGestures();
    std::printf("test_kindle_features: ALL PASSED\n");
    return 0;
}
