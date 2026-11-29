#pragma once
// Standalone Linux-header-free evdev stylus decoder (adapted from zotero-for-kindle).
// Turns raw Linux evdev (type, code, value) events into clean PenEvents with
// normalized screen coordinates, pressure, eraser state, and stylus button state.

#include <cstdint>
#include <vector>

namespace slate {

namespace ev {
constexpr int kSyn = 0x00, kKey = 0x01, kAbs = 0x03;
constexpr int kSynReport = 0x00, kSynDropped = 0x03;
constexpr int kAbsX = 0x00, kAbsY = 0x01, kAbsPressure = 0x18;
constexpr int kBtnToolPen = 0x140, kBtnToolRubber = 0x141, kBtnTouch = 0x14a, kBtnStylus = 0x14b;
}  // namespace ev

struct Point {
    int x = 0;
    int y = 0;
    bool operator==(const Point& o) const { return x == o.x && y == o.y; }
    bool operator!=(const Point& o) const { return !(*this == o); }
};

struct PenEvent {
    enum class Type { Near, Down, Move, Up, Leave, DoubleClick };
    Type type = Type::Near;
    Point pos{0, 0};
    int pressure = 0;
    int maxPressure = 0;
    bool eraser = false;
    bool button = false;
    int64_t t_ms = 0;
};

struct PenMapping {
    int minX = 0, maxX = 0, minY = 0, maxY = 0;
    int maxPressure = 0;
    int panelW = 1860, panelH = 2480;
    bool swapXY = false, flipX = false, flipY = false;
    int quarterTurns = 0;  // 0..3 clockwise

    void guessSwap();
    int logicalWidth() const { return ((quarterTurns % 2 + 2) % 2 == 1) ? panelH : panelW; }
    int logicalHeight() const { return ((quarterTurns % 2 + 2) % 2 == 1) ? panelW : panelH; }
    Point map(int rawX, int rawY) const;
};

class PenDecoder {
public:
    explicit PenDecoder(PenMapping m = {}) : map_(m) {}
    void setMapping(PenMapping m) { map_ = m; }
    const PenMapping& mapping() const { return map_; }

    std::vector<PenEvent> feed(int type, int code, int value, int64_t t_ms);
    bool needsResync() const { return resync_; }
    std::vector<PenEvent> resync(bool pen, bool rubber, bool touch, bool button,
                                 int x, int y, int pressure, int64_t t_ms);

private:
    PenEvent make(PenEvent::Type t, int64_t t_ms) const;
    std::vector<PenEvent> report(int64_t t_ms);

    bool dropping_ = false, resync_ = false;
    PenMapping map_;
    int x_ = 0, y_ = 0, pressure_ = 0;
    bool pen_ = false, rubber_ = false, touch_ = false, button_ = false;
    bool inRange_ = false, touching_ = false, eraser_ = false, lastButton_ = false;
    int64_t buttonDownMs_ = -1;
    int64_t lastQuickClickMs_ = -1;
    Point last_{-1, -1};
};

}  // namespace slate
