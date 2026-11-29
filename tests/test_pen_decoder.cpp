// Native C++ unit tests for PenMapping and PenDecoder (rotation, hover, laser, double-click, resync).

#include <cassert>
#include <cstdio>

#include "pen_decoder.h"

using namespace slate;

static void testMappingRotation() {
    PenMapping m;
    m.minX = 0; m.maxX = 1000;
    m.minY = 0; m.maxY = 2000;
    m.panelW = 100; m.panelH = 200;
    m.guessSwap();
    assert(!m.swapXY);
    assert(m.logicalWidth() == 100 && m.logicalHeight() == 200);

    Point tl = m.map(0, 0);
    assert(tl.x == 0 && tl.y == 0);
    Point br = m.map(1000, 2000);
    assert(br.x == 99 && br.y == 199);

    // 90 deg clockwise rotation -> logical 200x100
    m.quarterTurns = 1;
    assert(m.logicalWidth() == 200 && m.logicalHeight() == 100);
    Point r_tl = m.map(0, 0);
    assert(r_tl.x == 199 && r_tl.y == 0);
}

static void testStrokeHoverAndDoubleClickUndo() {
    PenMapping m;
    m.minX = 0; m.maxX = 1000;
    m.minY = 0; m.maxY = 1000;
    m.panelW = 1001; m.panelH = 1001;
    m.maxPressure = 4095;
    PenDecoder d(m);

    auto report = [&](int64_t t) { return d.feed(ev::kSyn, ev::kSynReport, 0, t); };

    // Pen enters range hovering
    d.feed(ev::kKey, ev::kBtnToolPen, 1, 10);
    d.feed(ev::kAbs, ev::kAbsX, 500, 10);
    d.feed(ev::kAbs, ev::kAbsY, 500, 10);
    auto evs = report(10);
    assert(evs.size() == 1 && evs[0].type == PenEvent::Type::Near);

    // Quick double-click of side button while hovering (80ms click, 100ms gap, 70ms click) -> DoubleClick!
    d.feed(ev::kKey, ev::kBtnStylus, 1, 100);
    evs = report(100);
    assert(evs.size() == 1 && evs[0].type == PenEvent::Type::Near && evs[0].button);

    d.feed(ev::kKey, ev::kBtnStylus, 0, 180);
    evs = report(180);
    assert(evs.size() == 1 && evs[0].type == PenEvent::Type::Near && !evs[0].button);

    d.feed(ev::kKey, ev::kBtnStylus, 1, 280);
    evs = report(280);
    assert(evs.size() == 1 && evs[0].type == PenEvent::Type::Near && evs[0].button);

    d.feed(ev::kKey, ev::kBtnStylus, 0, 350);
    evs = report(350);
    assert(evs.size() == 2);
    assert(evs[0].type == PenEvent::Type::Near);
    assert(evs[1].type == PenEvent::Type::DoubleClick);

    // Long press (laser pointer: 600ms hold) must NOT emit DoubleClick
    d.feed(ev::kKey, ev::kBtnStylus, 1, 1000);
    report(1000);
    d.feed(ev::kKey, ev::kBtnStylus, 0, 1600);
    evs = report(1600);
    assert(evs.size() == 1 && evs[0].type == PenEvent::Type::Near);

    // Normal stroke: Down -> Move -> Up
    d.feed(ev::kKey, ev::kBtnTouch, 1, 2000);
    d.feed(ev::kAbs, ev::kAbsPressure, 2048, 2000);
    evs = report(2000);
    assert(evs.size() == 1 && evs[0].type == PenEvent::Type::Down && evs[0].pressure == 2048);

    d.feed(ev::kAbs, ev::kAbsX, 600, 2010);
    evs = report(2010);
    assert(evs.size() == 1 && evs[0].type == PenEvent::Type::Move && evs[0].pos.x == 600);

    d.feed(ev::kKey, ev::kBtnTouch, 0, 2020);
    evs = report(2020);
    assert(evs.size() == 1 && evs[0].type == PenEvent::Type::Up);
}

int main() {
    testMappingRotation();
    testStrokeHoverAndDoubleClickUndo();
    std::printf("test_pen_decoder: ALL PASSED\n");
    return 0;
}
