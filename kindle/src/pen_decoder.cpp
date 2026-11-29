#include "pen_decoder.h"

#include <algorithm>
#include <utility>

namespace slate {

void PenMapping::guessSwap() {
    const int rangeX = maxX - minX, rangeY = maxY - minY;
    if (rangeX <= 0 || rangeY <= 0 || panelW <= 0 || panelH <= 0) return;
    swapXY = (rangeX > rangeY) != (panelW > panelH);
}

Point PenMapping::map(int rawX, int rawY) const {
    const int spanX = std::max(1, maxX - minX);
    const int spanY = std::max(1, maxY - minY);
    double u = static_cast<double>(std::clamp(rawX, minX, maxX) - minX) / spanX;
    double v = static_cast<double>(std::clamp(rawY, minY, maxY) - minY) / spanY;
    if (swapXY) std::swap(u, v);
    if (flipX) u = 1.0 - u;
    if (flipY) v = 1.0 - v;
    int x = static_cast<int>(u * (panelW - 1) + 0.5);
    int y = static_cast<int>(v * (panelH - 1) + 0.5);
    int w = panelW, h = panelH;
    for (int i = 0; i < (quarterTurns % 4 + 4) % 4; ++i) {
        const int nx = h - 1 - y;
        const int ny = x;
        x = nx;
        y = ny;
        std::swap(w, h);
    }
    return {x, y};
}

PenEvent PenDecoder::make(PenEvent::Type t, int64_t t_ms) const {
    PenEvent e;
    e.type = t;
    e.pos = map_.map(x_, y_);
    e.pressure = pressure_;
    e.maxPressure = map_.maxPressure;
    e.eraser = rubber_;
    e.button = button_;
    e.t_ms = t_ms;
    return e;
}

std::vector<PenEvent> PenDecoder::feed(int type, int code, int value, int64_t t_ms) {
    std::vector<PenEvent> out;
    if (type == ev::kSyn && code == ev::kSynDropped) {
        dropping_ = true;
        return out;
    }
    if (dropping_) {
        if (type == ev::kSyn && code == ev::kSynReport) {
            dropping_ = false;
            resync_ = true;
        }
        return out;
    }
    if (type == ev::kAbs) {
        if (code == ev::kAbsX) x_ = value;
        else if (code == ev::kAbsY) y_ = value;
        else if (code == ev::kAbsPressure) pressure_ = value;
        return out;
    }
    if (type == ev::kKey) {
        if (code == ev::kBtnToolPen) pen_ = value != 0;
        else if (code == ev::kBtnToolRubber) rubber_ = value != 0;
        else if (code == ev::kBtnTouch) touch_ = value != 0;
        else if (code == ev::kBtnStylus) button_ = value != 0;
        return out;
    }
    if (type != ev::kSyn || code != ev::kSynReport) return out;
    return report(t_ms);
}

std::vector<PenEvent> PenDecoder::resync(bool pen, bool rubber, bool touch, bool button,
                                         int x, int y, int pressure, int64_t t_ms) {
    resync_ = false;
    pen_ = pen;
    rubber_ = rubber;
    touch_ = touch;
    button_ = button;
    x_ = x;
    y_ = y;
    pressure_ = pressure;
    return report(t_ms);
}

std::vector<PenEvent> PenDecoder::report(int64_t t_ms) {
    std::vector<PenEvent> out;
    const bool inRange = pen_ || rubber_;
    const bool touching = touch_ && inRange;
    const Point pos = map_.map(x_, y_);
    if (touching_ && (!touching || rubber_ != eraser_)) {
        PenEvent up = make(PenEvent::Type::Up, t_ms);
        up.eraser = eraser_;
        out.push_back(up);
        touching_ = false;
    }
    if (inRange && !inRange_) {
        out.push_back(make(PenEvent::Type::Near, t_ms));
    }
    if (touching && !touching_) {
        out.push_back(make(PenEvent::Type::Down, t_ms));
    } else if (touching && pos != last_) {
        out.push_back(make(PenEvent::Type::Move, t_ms));
    } else if (inRange && !touching && inRange_ && (pos != last_ || button_ != lastButton_ || rubber_ != eraser_)) {
        out.push_back(make(PenEvent::Type::Near, t_ms));
    }
    if (!inRange && inRange_) {
        out.push_back(make(PenEvent::Type::Leave, t_ms));
    }
    // Detect quick double-click of stylus side button while hovering (without interfering
    // with long-press red laser pointer: only clicks <= 240 ms count as clicks).
    if (inRange && !touching && !rubber_) {
        if (button_ && !lastButton_) {
            buttonDownMs_ = t_ms;
        } else if (!button_ && lastButton_ && buttonDownMs_ >= 0) {
            const int64_t holdMs = t_ms - buttonDownMs_;
            buttonDownMs_ = -1;
            if (holdMs >= 0 && holdMs <= 240) {
                if (lastQuickClickMs_ >= 0 && (t_ms - lastQuickClickMs_) <= 380) {
                    out.push_back(make(PenEvent::Type::DoubleClick, t_ms));
                    lastQuickClickMs_ = -1;
                } else {
                    lastQuickClickMs_ = t_ms;
                }
            } else {
                lastQuickClickMs_ = -1;
            }
        }
    } else if (touching || !inRange) {
        buttonDownMs_ = -1;
        if (touching) lastQuickClickMs_ = -1;
    }

    inRange_ = inRange;
    touching_ = touching;
    eraser_ = rubber_;
    lastButton_ = button_;
    last_ = pos;
    return out;
}

}  // namespace slate
