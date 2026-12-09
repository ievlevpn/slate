#pragma once
// Multi-touch finger gesture recognizer (evdev ABS_MT_* Type-B protocol)
// with built-in stylus palm rejection and toolbar-zone exclusion.

#include <cstdint>
#include <unordered_map>

#include "pen_decoder.h"

namespace slate {

namespace mtev {
constexpr int kSyn = 0x00;
constexpr int kAbs = 0x03;
constexpr int kSynReport = 0;
constexpr int kAbsMtSlot = 0x2f;
constexpr int kAbsMtPosX = 0x35;
constexpr int kAbsMtPosY = 0x36;
constexpr int kAbsMtTrackingId = 0x39;
}  // namespace mtev

enum class TouchGesture {
    None,
    TwoFingerSwipeLeft,   // Next page
    TwoFingerSwipeRight,  // Previous page
    TwoFingerTap,         // Undo
    ThreeFingerTap,       // Redo
};

class TouchGestureRecognizer {
public:
    void setMapping(const PenMapping& m) { map_ = m; }
    void setIgnoreBand(int minY, int maxY) {
        ignoreX0_ = -1000000;
        ignoreY0_ = minY;
        ignoreX1_ = 1000000;
        ignoreY1_ = maxY;
    }
    void setIgnoreRect(int x, int y, int w, int h) {
        ignoreX0_ = x;
        ignoreY0_ = y;
        ignoreX1_ = x + w;
        ignoreY1_ = y + h;
    }
    void suppressUntil(int64_t t_ms) {
        if (t_ms > suppressUntilMs_) suppressUntilMs_ = t_ms;
        if (activeCount_ > 0) cancelled_ = true;
    }

    // Feeds one Linux input_event (type, code, value) and returns a recognized gesture on lift.
    TouchGesture feed(int type, int code, int value, int64_t t_ms);

private:
    struct SlotState {
        bool active = false;
        int rawX = 0;
        int rawY = 0;
        bool hasStart = false;
        Point start{};
        Point last{};
        double maxMove = 0.0;
    };

    TouchGesture evaluate(int64_t t_ms);

    PenMapping map_{};
    int ignoreX0_ = 0;
    int ignoreY0_ = 0;
    int ignoreX1_ = 0;
    int ignoreY1_ = 0;
    int64_t suppressUntilMs_ = 0;

    int curSlot_ = 0;
    std::unordered_map<int, SlotState> slots_;
    int activeCount_ = 0;
    int maxFingers_ = 0;
    int64_t gestureStartMs_ = 0;
    bool cancelled_ = false;
    bool anyValidStart_ = false;
    double sumDx_ = 0.0;
    double sumDy_ = 0.0;
    double maxFingerMove_ = 0.0;
    int completedFingers_ = 0;
    double completedDx_[4] = {};
};

}  // namespace slate
