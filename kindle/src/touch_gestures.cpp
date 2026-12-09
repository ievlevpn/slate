#include "touch_gestures.h"

#include <algorithm>
#include <cmath>

namespace slate {

TouchGesture TouchGestureRecognizer::feed(int type, int code, int value, int64_t t_ms) {
    if (type == mtev::kAbs) {
        if (code == mtev::kAbsMtSlot) {
            curSlot_ = value;
            return TouchGesture::None;
        }
        auto& st = slots_[curSlot_];
        if (code == mtev::kAbsMtTrackingId) {
            if (value >= 0) {
                if (!st.active) {
                    if (activeCount_ == 0) {
                        gestureStartMs_ = t_ms;
                        maxFingers_ = 0;
                        cancelled_ = (t_ms < suppressUntilMs_);
                        anyValidStart_ = false;
                        sumDx_ = 0.0;
                        sumDy_ = 0.0;
                        maxFingerMove_ = 0.0;
                        completedFingers_ = 0;
                        for (double& v : completedDx_) v = 0.0;
                    }
                    st.active = true;
                    st.hasStart = false;
                    st.maxMove = 0.0;
                    ++activeCount_;
                    maxFingers_ = std::max(maxFingers_, activeCount_);
                    if (t_ms < suppressUntilMs_) cancelled_ = true;
                }
            } else if (st.active) {
                if (st.hasStart) {
                    const double dx = static_cast<double>(st.last.x - st.start.x);
                    sumDx_ += dx;
                    sumDy_ += static_cast<double>(st.last.y - st.start.y);
                    maxFingerMove_ = std::max(maxFingerMove_, st.maxMove);
                    if (completedFingers_ < 4) completedDx_[completedFingers_] = dx;
                    ++completedFingers_;
                }
                st.active = false;
                st.hasStart = false;
                if (activeCount_ > 0) --activeCount_;
            }
        } else if (code == mtev::kAbsMtPosX) {
            st.rawX = value;
        } else if (code == mtev::kAbsMtPosY) {
            st.rawY = value;
        }
        return TouchGesture::None;
    }

    if (type == mtev::kSyn && code == 3) {  // SYN_DROPPED: reset active touch slots so gestures never jam
        slots_.clear();
        activeCount_ = 0;
        maxFingers_ = 0;
        completedFingers_ = 0;
        cancelled_ = true;
        anyValidStart_ = false;
        return TouchGesture::None;
    }

    if (type != mtev::kSyn || code != mtev::kSynReport) return TouchGesture::None;

    // Update mapped positions for active slots
    for (auto& kv : slots_) {
        auto& st = kv.second;
        if (!st.active) continue;
        const Point p = map_.map(st.rawX, st.rawY);
        if (!st.hasStart) {
            st.start = p;
            st.last = p;
            st.hasStart = true;
            if (p.x >= ignoreX0_ && p.x < ignoreX1_ && p.y >= ignoreY0_ && p.y < ignoreY1_) {
                cancelled_ = true;
            } else {
                anyValidStart_ = true;
            }
        } else {
            st.last = p;
            const double d = std::hypot(static_cast<double>(p.x - st.start.x),
                                        static_cast<double>(p.y - st.start.y));
            st.maxMove = std::max(st.maxMove, d);
        }
    }

    if (activeCount_ == 0 && maxFingers_ >= 2) {
        TouchGesture g = evaluate(t_ms);
        maxFingers_ = 0;
        completedFingers_ = 0;
        cancelled_ = false;
        anyValidStart_ = false;
        return g;
    }
    return TouchGesture::None;
}

TouchGesture TouchGestureRecognizer::evaluate(int64_t t_ms) {
    if (cancelled_ || !anyValidStart_ || completedFingers_ < 2) return TouchGesture::None;
    const int64_t dur = t_ms - gestureStartMs_;
    if (dur < 0 || dur > 750) return TouchGesture::None;

    const double avgDx = sumDx_ / completedFingers_;
    const double avgDy = sumDy_ / completedFingers_;

    // 2-finger horizontal swipe -> page turn (both fingers must move together in same direction,
    // rejecting resting palm + single sliding finger)
    if (maxFingers_ == 2 && completedFingers_ == 2 &&
        std::fabs(avgDx) >= 140.0 && std::fabs(avgDx) >= 1.65 * std::fabs(avgDy) &&
        completedDx_[0] * completedDx_[1] > 0.0 &&
        std::fabs(completedDx_[0]) >= 90.0 && std::fabs(completedDx_[1]) >= 90.0) {
        return avgDx < 0.0 ? TouchGesture::TwoFingerSwipeLeft : TouchGesture::TwoFingerSwipeRight;
    }
    // 2-finger quick tap -> Undo
    if (maxFingers_ == 2 && maxFingerMove_ <= 55.0 && dur <= 380) {
        return TouchGesture::TwoFingerTap;
    }
    // 3-finger quick tap -> Redo
    if (maxFingers_ == 3 && maxFingerMove_ <= 65.0 && dur <= 420) {
        return TouchGesture::ThreeFingerTap;
    }
    return TouchGesture::None;
}

}  // namespace slate
