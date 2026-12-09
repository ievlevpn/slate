#include "kindle_app.h"

#include <dirent.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <signal.h>
#include <sys/ioctl.h>
#include <unistd.h>
#include <zlib.h>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <memory>
#include <vector>

#include "canvas_gfx.h"
#include "kindle_display.h"
#include "pen_decoder.h"
#include "protocol.h"
#include "shape_snap.h"
#include "telemetry.h"
#include "touch_gestures.h"
#include "wet_ink.h"

namespace slate {

namespace {

std::atomic<bool> gAppStop{false};

void onAppSignal(int) {
    gAppStop.store(true);
}

void onFatalAppSignal(int sig) {
    KindleDisplay::emergencyOff();
    WetInk::emergencyOff();
    ::signal(sig, SIG_DFL);
    ::raise(sig);
}

int64_t steadyMs() {
    using namespace std::chrono;
    return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

std::string formatClockHHMM() {
    std::time_t now = std::time(nullptr);
    std::tm tmBuf{};
    ::localtime_r(&now, &tmBuf);
    char buf[16];
    std::snprintf(buf, sizeof(buf), "%02d:%02d", tmBuf.tm_hour, tmBuf.tm_min);
    return buf;
}

bool hasBit(const unsigned long* bits, int bit) {
    constexpr int kBits = static_cast<int>(sizeof(unsigned long) * 8);
    return ((bits[bit / kBits] >> (bit % kBits)) & 1UL) != 0;
}

int scoreStylusDev(int fd, std::string& name, bool raw) {
    unsigned long keys[KEY_MAX / (sizeof(unsigned long) * 8) + 1] = {};
    unsigned long abs[ABS_MAX / (sizeof(unsigned long) * 8) + 1] = {};
    if (::ioctl(fd, EVIOCGBIT(EV_KEY, sizeof keys), keys) < 0 ||
        ::ioctl(fd, EVIOCGBIT(EV_ABS, sizeof abs), abs) < 0) {
        return 0;
    }
    if (!hasBit(keys, BTN_TOOL_PEN) || !hasBit(abs, ABS_X) || !hasBit(abs, ABS_Y)) return 0;
    if (hasBit(abs, ABS_MT_SLOT)) return 0;
    char buf[128] = "";
    ::ioctl(fd, EVIOCGNAME(sizeof buf - 1), buf);
    name = buf;
    std::string lower = name;
    std::transform(lower.begin(), lower.end(), lower.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    const bool isCustom = lower.find("custom") != std::string::npos;
    if (raw) return isCustom ? 1 : 2;
    return lower.find("stylus") != std::string::npos ? 2 : 1;
}

int openMultiTouchDev(PenMapping& touchMap, int panelW, int panelH, std::string& devName) {
    DIR* d = ::opendir("/dev/input");
    if (!d) return -1;
    int found = -1;
    while (dirent* e = ::readdir(d)) {
        if (std::strncmp(e->d_name, "event", 5) != 0) continue;
        std::string p = std::string("/dev/input/") + e->d_name;
        int cand = ::open(p.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (cand < 0) continue;
        unsigned long keys[KEY_MAX / (sizeof(unsigned long) * 8) + 1] = {};
        unsigned long abs[ABS_MAX / (sizeof(unsigned long) * 8) + 1] = {};
        if (::ioctl(cand, EVIOCGBIT(EV_KEY, sizeof keys), keys) >= 0 &&
            ::ioctl(cand, EVIOCGBIT(EV_ABS, sizeof abs), abs) >= 0 &&
            !hasBit(keys, BTN_TOOL_PEN) &&
            hasBit(abs, ABS_MT_SLOT) &&
            hasBit(abs, ABS_MT_POSITION_X) &&
            hasBit(abs, ABS_MT_POSITION_Y)) {
            input_absinfo ax{}, ay{};
            if (::ioctl(cand, EVIOCGABS(ABS_MT_POSITION_X), &ax) == 0 &&
                ::ioctl(cand, EVIOCGABS(ABS_MT_POSITION_Y), &ay) == 0 &&
                ax.maximum > ax.minimum && ay.maximum > ay.minimum) {
                char buf[128] = "";
                ::ioctl(cand, EVIOCGNAME(sizeof buf - 1), buf);
                devName = buf;
                touchMap.minX = ax.minimum;
                touchMap.maxX = ax.maximum;
                touchMap.minY = ay.minimum;
                touchMap.maxY = ay.maximum;
                touchMap.panelW = panelW;
                touchMap.panelH = panelH;
                touchMap.guessSwap();
                found = cand;
                break;
            }
        }
        ::close(cand);
    }
    ::closedir(d);
    return found;
}

int openPowerKey() {
    DIR* d = ::opendir("/dev/input");
    if (!d) return -1;
    int pwrFd = -1;
    while (dirent* e = ::readdir(d)) {
        if (std::strncmp(e->d_name, "event", 5) != 0) continue;
        std::string p = std::string("/dev/input/") + e->d_name;
        int cand = ::open(p.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (cand < 0) continue;
        unsigned long keys[KEY_MAX / (sizeof(unsigned long) * 8) + 1] = {};
        if (::ioctl(cand, EVIOCGBIT(EV_KEY, sizeof keys), keys) >= 0 && hasBit(keys, KEY_POWER)) {
            char name[128] = "";
            ::ioctl(cand, EVIOCGNAME(sizeof name - 1), name);
            if (!hasBit(keys, BTN_TOOL_PEN) && std::strstr(name, "kindle-input-pt") == nullptr) {
                pwrFd = cand;
                break;
            }
        }
        ::close(cand);
    }
    ::closedir(d);
    return pwrFd;
}

void touchKeepAwake() {
    int rc = std::system("lipc-set-prop com.lab126.powerd touchScreenSaverTimeout 1 >/dev/null 2>&1");
    (void)rc;
}

void setWinmgrOrientationLock(const char* val, bool async = false) {
    char cmd[160];
    std::snprintf(cmd, sizeof(cmd),
                  "lipc-set-prop com.lab126.winmgr orientationLock %s >/dev/null 2>&1%s",
                  val, async ? " &" : "");
    int rc = std::system(cmd);
    (void)rc;
}

struct LocalPoint {
    float nx = 0.0f;
    float ny = 0.0f;
    float p = 0.65f;
};

struct LocalStroke {
    uint8_t tool = 0;   // 0=pen, 1=highlighter, 3=marker, 4=pencil
    uint8_t color = 0;  // 0..4
    float width = 2.8f;
    int64_t createdMs = 0;  // monotonic pen-up timestamp for causal SYNC_PAGE reconciliation
    std::vector<LocalPoint> pts;
    float minX = 0.0f, minY = 0.0f, maxX = 0.0f, maxY = 0.0f;
    bool bboxValid = false;

    void recomputeBBox() {
        if (pts.empty()) {
            bboxValid = false;
            return;
        }
        minX = maxX = pts[0].nx;
        minY = maxY = pts[0].ny;
        for (const auto& pt : pts) {
            if (pt.nx < minX) minX = pt.nx;
            else if (pt.nx > maxX) maxX = pt.nx;
            if (pt.ny < minY) minY = pt.ny;
            else if (pt.ny > maxY) maxY = pt.ny;
        }
        bboxValid = true;
    }
};

struct ToolMemory {
    uint8_t color = 0;
    int widthIdx = 1;
    float width = 2.8f;
};

struct UndoEntry {
    enum class Kind { AddStroke, ReplaceAll };
    Kind kind = Kind::AddStroke;
    LocalStroke stroke;
    std::vector<LocalStroke> before;
};

struct LocalPage {
    std::vector<LocalStroke> strokes;
    std::vector<UndoEntry> undoStack;
    std::vector<UndoEntry> redoStack;
    float aspect = 0.0f;  // 0 = follow live device canvas; >0 = locked width/height
};

struct OverviewStroke {
    uint8_t tool = 0;
    uint8_t color = 0;
    std::vector<std::pair<uint8_t, uint8_t>> pts;
};

struct OverviewCard {
    uint16_t pageIndex = 0;
    uint8_t flags = 0;  // 0x01=backdrop/layers, 0x02=pinned
    std::string label;
    std::vector<OverviewStroke> strokes;
    std::vector<uint8_t> thumbRgb;
    int thumbW = 0;
    int thumbH = 0;
    Rect cardRect{};
    Rect previewRect{};
    Rect deleteRect{};
};

float distPtSegSq(float px, float py, float ax, float ay, float bx, float by) {
    float dx = bx - ax, dy = by - ay;
    float l2 = dx * dx + dy * dy;
    if (l2 <= 1e-10f) return (px - ax) * (px - ax) + (py - ay) * (py - ay);
    float t = std::clamp(((px - ax) * dx + (py - ay) * dy) / l2, 0.0f, 1.0f);
    float cx = ax + t * dx, cy = ay + t * dy;
    return (px - cx) * (px - cx) + (py - cy) * (py - cy);
}

bool strokeHitTest(const LocalStroke& s, float nx, float ny, float rad) {
    if (s.pts.empty()) return false;
    if (s.bboxValid &&
        (nx < s.minX - rad || nx > s.maxX + rad || ny < s.minY - rad || ny > s.maxY + rad)) {
        return false;
    }
    const float r2 = rad * rad;
    if (s.pts.size() == 1) {
        float dx = s.pts[0].nx - nx, dy = s.pts[0].ny - ny;
        return dx * dx + dy * dy <= r2;
    }
    for (size_t i = 0; i + 1 < s.pts.size(); ++i) {
        if (distPtSegSq(nx, ny, s.pts[i].nx, s.pts[i].ny, s.pts[i + 1].nx, s.pts[i + 1].ny) <= r2) {
            return true;
        }
    }
    return false;
}

enum class BtnAction {
    ToolPen,
    ToolMarker,
    ToolPencil,
    ToolHighlighter,
    ToolEraser,
    ToolLasso,
    ToolLaser,
    Color0,
    Color1,
    Color2,
    Color3,
    Color4,
    CycleWidth,
    CycleTemplate,
    Undo,
    Redo,
    Clear,
    PagePrev,
    PageOverview,
    PageNext,
    PageNew,
    MoreMenu,
    CloseApp,
    ExpandToolbar,
    MenuRotate,
    MenuLeftHand,
    MenuHideBar,
    MenuToggleSnap,
    MenuFullRefresh,
    MenuDeletePage,
    MenuBarTop,
    MenuBarBottom,
    MenuBarLeft,
    MenuBarRight,
};

enum class ToolbarEdge : uint8_t { Top = 0, Bottom = 1, Left = 2, Right = 3 };

const char* edgeName(ToolbarEdge e) {
    switch (e) {
        case ToolbarEdge::Top: return "top";
        case ToolbarEdge::Bottom: return "bottom";
        case ToolbarEdge::Left: return "left";
        case ToolbarEdge::Right: return "right";
    }
    return "top";
}

ToolbarEdge parseEdge(const char* s) {
    if (!s) return ToolbarEdge::Top;
    if (std::strcmp(s, "bottom") == 0) return ToolbarEdge::Bottom;
    if (std::strcmp(s, "left") == 0) return ToolbarEdge::Left;
    if (std::strcmp(s, "right") == 0) return ToolbarEdge::Right;
    return ToolbarEdge::Top;
}

struct ToolbarBtn {
    Rect rect;
    BtnAction action;
    std::string label;
};

constexpr float kWidthPresets[3] = {1.9f, 2.8f, 4.4f};
constexpr const char* kBwSwatchLabels[5] = {"K", "B", "Y", "R", "G"};
constexpr int kToolbarH = 104;
constexpr int64_t kSnapHoldMs = 420;

class NativeSlateApp {
public:
    NativeSlateApp(const AppOptions& opts, KindleDisplay& disp)
        : opts_(opts), disp_(disp), gfx_(disp.width(), disp.height()) {
        pages_.emplace_back();
        // Per-tool color & width memory defaults
        toolMem_[0] = {0, 1, 2.8f};  // Pen: black, medium
        toolMem_[1] = {2, 1, 2.8f};  // Highlighter: gold/yellow, medium
        toolMem_[2] = {0, 1, 2.8f};  // Eraser (unused)
        toolMem_[3] = {1, 2, 4.4f};  // Marker: blue, bold
        toolMem_[4] = {0, 0, 1.9f};  // Pencil: black, fine
    }

    int run() {
        int penFd = -1;
        std::string devPath, devName;
        if (!opts_.forcedPenDevice.empty()) {
            penFd = ::open(opts_.forcedPenDevice.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
            if (penFd >= 0) {
                devPath = opts_.forcedPenDevice;
                scoreStylusDev(penFd, devName, opts_.rawPen);
            }
        } else if (DIR* d = ::opendir("/dev/input")) {
            int best = 0;
            while (dirent* e = ::readdir(d)) {
                if (std::strncmp(e->d_name, "event", 5) != 0) continue;
                std::string p = std::string("/dev/input/") + e->d_name;
                int cand = ::open(p.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
                if (cand < 0) continue;
                std::string n;
                int s = scoreStylusDev(cand, n, opts_.rawPen);
                if (s > best) {
                    if (penFd >= 0) ::close(penFd);
                    penFd = cand;
                    best = s;
                    devPath = p;
                    devName = n;
                } else {
                    ::close(cand);
                }
            }
            ::closedir(d);
        }

        if (penFd < 0) {
            std::fprintf(stderr, "[slate] error: no stylus digitizer found\n");
            return 2;
        }

        input_absinfo ax{}, ay{}, ap{};
        ::ioctl(penFd, EVIOCGABS(ABS_X), &ax);
        ::ioctl(penFd, EVIOCGABS(ABS_Y), &ay);
        if (::ioctl(penFd, EVIOCGABS(ABS_PRESSURE), &ap) == 0) map_.maxPressure = ap.maximum;
        map_.minX = ax.minimum;
        map_.maxX = ax.maximum;
        map_.minY = ay.minimum;
        map_.maxY = ay.maximum;
        map_.panelW = std::min(disp_.width(), disp_.height());
        map_.panelH = std::max(disp_.width(), disp_.height());
        map_.guessSwap();
        map_.quarterTurns = opts_.rawPen ? readFbQuarterTurns() : (disp_.width() > disp_.height() ? 1 : 0);
        decoder_.setMapping(map_);

        // Optional capacitive multi-touch evdev for 2-finger swipe & tap gestures (0% idle CPU)
        landscape_ = (disp_.width() > disp_.height());
        loadPrefs();
        toolbarEdge_ = landscape_ ? landscapeEdge_ : portraitEdge_;

        std::string touchName;
        int touchFd = openMultiTouchDev(touchMap_, map_.panelW, map_.panelH, touchName);
        if (touchFd >= 0) {
            touchMap_.quarterTurns = map_.quarterTurns;
            touchGestures_.setMapping(touchMap_);
            const Rect tr = toolbarRect();
            touchGestures_.setIgnoreRect(tr.x, tr.y, tr.w, tr.h);
        }

        std::fprintf(stderr, "[slate] native app: pen=%s (%s) touch=%s win=%dx%d turns=%d color=%d bar=%s\n",
                     devPath.c_str(), devName.c_str(),
                     touchFd >= 0 ? touchName.c_str() : "none",
                     disp_.width(), disp_.height(),
                     map_.quarterTurns, disp_.hasColorPanel() ? 1 : 0, edgeName(toolbarEdge_));

        // Try hardware WetInk (1st-gen B&W Scribe; Colorsoft & newer Scribes use MIT-SHM DU ink)
        WetInk::forceOff();
        if (opts_.allowWetInk) {
            wet_ = WetInk::open();
            const Rect cr = canvasRect();
            if (wet_ && !wet_->connect(disp_.window(), cr.x, cr.y, cr.w, cr.h)) {
                wet_.reset();
            }
        }
        if (!wet_) {
            disp_.enableMtkStylusMode();
        }
        syncWetInkTool();

        client_ = std::make_unique<NetClient>(opts_.net, makeHello());
        client_->start();

        if (opts_.keepAwake) touchKeepAwake();
        int pwrFd = openPowerKey();

        // Prime initial telemetry & orientation state
        const auto initTel = readDeviceTelemetry();
        batteryPct_ = initTel.batteryPct;
        charging_ = initTel.charging;
        lastClockStr_ = formatClockHHMM();

        layoutToolbar();
        redrawAll(RefreshMode::Full);

        ::signal(SIGINT, onAppSignal);
        ::signal(SIGTERM, onAppSignal);
        ::signal(SIGHUP, onAppSignal);
        ::signal(SIGSEGV, onFatalAppSignal);
        ::signal(SIGABRT, onFatalAppSignal);
        ::signal(SIGBUS, onFatalAppSignal);
        ::signal(SIGPIPE, SIG_IGN);

        int64_t lastActivityMs = steadyMs();
        int64_t lastRotMs = lastActivityMs;
        int64_t lastWakeMs = lastActivityMs;
        int64_t lastTelMs = 0;
        int64_t lastInkFlushMs = lastActivityMs;
        int64_t inkFlushIntervalMs = 24;
        bool lastConnected = false;

        pollfd pfds[5] = {};
        int pwrSlot = -1;
        int touchSlot = -1;
        nfds_t nfds = 0;
        auto addFd = [&](int fd) -> int {
            if (fd < 0) return -1;
            const int idx = static_cast<int>(nfds++);
            pfds[idx].fd = fd;
            pfds[idx].events = POLLIN;
            return idx;
        };
        const int penSlot = addFd(penFd);
        (void)addFd(disp_.x11Fd());
        const int netSlot = addFd(client_->notifyFd());
        pwrSlot = addFd(pwrFd);
        touchSlot = addFd(touchFd);
        input_event buf[64];

        while (!gAppStop.load() && !quitRequested_) {
            const int64_t preNow = steadyMs();
            // Deep event-driven sleep (1500 ms) when idle -> 0.0% CPU!
            int pollMs = 1500;
            if (!pendingInkDirty_.empty() || !pendingHiDirty_.empty()) {
                const int64_t rem = inkFlushIntervalMs - (preNow - lastInkFlushMs);
                pollMs = rem > 1 ? static_cast<int>(rem) : 1;
            } else if (pendingEraseRedraw_) {
                const int64_t rem = 55 - (preNow - lastEraseRedrawMs_);
                pollMs = rem > 1 ? static_cast<int>(rem) : 1;
            } else if (!pendingColorSettle_.empty() && !penTouching_) {
                const int64_t rem = 600 - (preNow - lastPenUpMs_);
                pollMs = rem > 1 ? static_cast<int>(std::min<int64_t>(rem, 1500)) : 1;
            }
            if (pendingRotateAtMs_ > 0) {
                const int64_t rem = 850 - (preNow - pendingRotateAtMs_);
                pollMs = std::min(pollMs, rem > 1 ? static_cast<int>(rem) : 1);
            }
            if (fastRotPollUntilMs_ > preNow) {
                const int64_t rem = 100 - (preNow - lastRotMs);
                pollMs = std::min(pollMs, rem > 1 ? static_cast<int>(rem) : 1);
            }
            // Hold-to-snap timer wakeup (only active while holding pen tip still mid-stroke)
            const bool snapArmed = snapEnabled_ && penTouching_ && !strokeSnapped_ && !snapCheckedAtHold_ &&
                                   tool_ != 5 && !activeStroke_.pts.empty() &&
                                   activeStroke_.tool != 1 && strokeTraveledPx_ >= 45.0f;
            if (snapArmed) {
                const int64_t rem = kSnapHoldMs - (preNow - penStillSinceMs_);
                pollMs = std::min(pollMs, rem > 1 ? static_cast<int>(rem) : 1);
            }
            // XSync() inside present()/endStylusMode() can drain X11 events into Xlib's
            // user-space queue; poll with 0 timeout so finger taps & ConfigureNotify never stall!
            if (disp_.hasPendingX11()) {
                pollMs = 0;
            }

            ::poll(pfds, nfds, pollMs);
            if (netSlot >= 0 && (pfds[netSlot].revents & POLLIN)) client_->clearNotify();
            const int64_t now = steadyMs();

            const bool isConn = client_->connected();
            if (isConn != lastConnected) {
                lastConnected = isConn;
                redrawToolbar(RefreshMode::FastUi);
                if (isConn) {
                    lastTelMs = 0;
                }
            }

            if (opts_.disconnectTimeoutSec > 0 && !isConn &&
                client_->disconnectedMs() >= static_cast<int64_t>(opts_.disconnectTimeoutSec) * 1000) {
                std::fprintf(stderr, "[slate] server unreachable for %ds; exiting cleanly\n",
                             opts_.disconnectTimeoutSec);
                break;
            }
            if (opts_.idleTimeoutSec > 0 && (now - lastActivityMs) >= static_cast<int64_t>(opts_.idleTimeoutSec) * 1000) {
                std::fprintf(stderr, "[slate] idle for %ds; exiting cleanly\n", opts_.idleTimeoutSec);
                break;
            }
            if (opts_.keepAwake && isConn && (now - lastWakeMs >= 180000)) {
                lastWakeMs = now;
                touchKeepAwake();
            }
            if (lastTelMs == 0 || now - lastTelMs >= 30000) {
                lastTelMs = now;
                const auto tel = readDeviceTelemetry();
                const bool battChanged = (tel.batteryPct != batteryPct_ || tel.charging != charging_);
                batteryPct_ = tel.batteryPct;
                charging_ = tel.charging;
                const std::string clk = formatClockHHMM();
                const bool clkChanged = (clk != lastClockStr_);
                lastClockStr_ = clk;
                if (isConn) {
                    client_->enqueue(wire::encodeDeviceStatus(tel.batteryPct, tel.rssiDbm, tel.charging));
                }
                if ((battChanged || clkChanged) && (toolbarHidden_ || moreOpen_) && !penTouching_) {
                    redrawToolbar(RefreshMode::FastUi);
                }
            }

            for (const auto& cmd : client_->drainInbound()) {
                handleServerCmd(cmd);
            }

            const int64_t rotPollInterval = (now < fastRotPollUntilMs_) ? 100 : 1200;
            if (opts_.rawPen && now - lastRotMs >= rotPollInterval) {
                lastRotMs = now;
                int newTurns = readFbQuarterTurns();
                if (newTurns != map_.quarterTurns) {
                    map_.quarterTurns = newTurns;
                    decoder_.setMapping(map_);
                    touchMap_.quarterTurns = newTurns;
                    touchGestures_.setMapping(touchMap_);
                    if (disp_.reinitFb()) {
                        redrawAll(RefreshMode::Quality);
                    }
                }
            }

            if (pwrSlot >= 0 && (pfds[pwrSlot].revents & POLLIN)) {
                bool pressed = false;
                for (;;) {
                    ssize_t n = ::read(pwrFd, buf, sizeof buf);
                    if (n <= 0) break;
                    for (size_t i = 0; i < static_cast<size_t>(n) / sizeof(input_event); ++i) {
                        if (buf[i].type == EV_KEY && buf[i].code == KEY_POWER && buf[i].value == 1) pressed = true;
                    }
                }
                if (pressed) {
                    std::fprintf(stderr, "[slate] power button pressed; exiting cleanly\n");
                    break;
                }
            }

            bool exposed = false, resized = false, closed = false;
            auto touches = disp_.pollX11(exposed, resized, closed);
            if (closed) break;
            if (resized) {
                pendingRotateAtMs_ = 0;
                fastRotPollUntilMs_ = now + 1500;
                moreOpen_ = false;
                menuConfirmDelete_ = false;
                resetTransientPenState();
                gfx_.resize(disp_.width(), disp_.height());
                landscape_ = (disp_.width() > disp_.height());
                toolbarEdge_ = landscape_ ? landscapeEdge_ : portraitEdge_;
                map_.quarterTurns = opts_.rawPen ? readFbQuarterTurns() : (landscape_ ? 1 : 0);
                decoder_.setMapping(map_);
                touchMap_.quarterTurns = map_.quarterTurns;
                touchGestures_.setMapping(touchMap_);
                clearSelection(false);
                layoutToolbar();
                if (overviewOpen_) {
                    const size_t cap = overviewGridCap();
                    if (overviewCards_.size() > cap) overviewCards_.resize(cap);
                    overviewOffset_ = (overviewOffset_ / cap) * cap;
                    overviewConfirmDeletePage_ = -1;
                    requestOverviewWindow();
                }
                syncToolbarGeometry();
                syncWetInkTool();
                redrawAll(RefreshMode::Quality);
            } else if (exposed) {
                redrawAll(RefreshMode::Quality);
            } else if (pendingRotateAtMs_ > 0 && (now - pendingRotateAtMs_ >= 850)) {
                // Fallback if winmgr did not emit ConfigureNotify after MenuRotate:
                // repaint cleanly so the closed popover never appears stuck on screen.
                pendingRotateAtMs_ = 0;
                disp_.reinitFb();
                redrawAll(RefreshMode::Quality);
            }
            // Clear stale pen state if a BTN_TOUCH/BTN_TOOL_PEN release was ever missed
            // (e.g., across rotation or near the bezel) so finger UI taps & ink never jam.
            if ((penInRange_ || penTouching_ || penOnToolbar_ || penOutsidePaper_) &&
                (now - lastPenEventMs_ >= 3000)) {
                resetTransientPenState();
            }

            for (const auto& t : touches) {
                // Ignore X11 ButtonPress synthesized from stylus taps (already handled via raw Wacom evdev!).
                // Close (X) always bypasses stale pen guards so you can never be locked out of exiting.
                if (t.type == TouchEvent::Type::Down) {
                    const bool onClose = hitCloseBtn(t.x, t.y);
                    const bool inToolbar = toolbarRect().contains(t.x, t.y);
                    const bool allowTouch =
                        onClose || (!penTouching_ &&
                                    (inToolbar ? (now - lastPenTouchMs_ >= 250)
                                               : (!penInRange_ && (now - lastPenEventMs_ >= 400))));
                    if (allowTouch && handleUiTap(t.x, t.y, now)) {
                        lastActivityMs = now;
                    }
                }
            }

            // Pen input (highest priority; also updates palm rejection & X11 dedup cooldown)
            if (penSlot >= 0 && (pfds[penSlot].revents & POLLIN)) {
                for (;;) {
                    ssize_t n = ::read(penFd, buf, sizeof buf);
                    if (n <= 0) break;
                    for (size_t i = 0; i < static_cast<size_t>(n) / sizeof(input_event); ++i) {
                        auto evs = decoder_.feed(buf[i].type, buf[i].code, buf[i].value, now);
                        if (!evs.empty()) {
                            lastActivityMs = now;
                            lastPenEventMs_ = now;
                            touchGestures_.suppressUntil(now + 900);
                        }
                        for (const auto& pe : evs) handlePenEvent(pe);
                        if (decoder_.needsResync()) {
                            unsigned long keys[KEY_MAX / (sizeof(unsigned long) * 8) + 1] = {};
                            input_absinfo rx{}, ry{}, rp{};
                            ::ioctl(penFd, EVIOCGKEY(sizeof keys), keys);
                            ::ioctl(penFd, EVIOCGABS(ABS_X), &rx);
                            ::ioctl(penFd, EVIOCGABS(ABS_Y), &ry);
                            ::ioctl(penFd, EVIOCGABS(ABS_PRESSURE), &rp);
                            for (const auto& pe : decoder_.resync(
                                     hasBit(keys, BTN_TOOL_PEN), hasBit(keys, BTN_TOOL_RUBBER),
                                     hasBit(keys, BTN_TOUCH), hasBit(keys, BTN_STYLUS),
                                     rx.value, ry.value, rp.value, now)) {
                                handlePenEvent(pe);
                            }
                        }
                    }
                }
            }

            // Multi-touch finger gestures: 2-finger horizontal swipe for page turn only.
            // (2-finger/3-finger tap Undo/Redo disabled because resting palms on raw Kindle
            // capacitive evdev frequently mimic 2-point taps and silently delete fresh ink.)
            if (touchSlot >= 0 && (pfds[touchSlot].revents & POLLIN)) {
                for (;;) {
                    ssize_t n = ::read(touchFd, buf, sizeof buf);
                    if (n <= 0) break;
                    for (size_t i = 0; i < static_cast<size_t>(n) / sizeof(input_event); ++i) {
                        const TouchGesture g = touchGestures_.feed(buf[i].type, buf[i].code, buf[i].value, now);
                        if (g != TouchGesture::None && !penTouching_ && !penInRange_ &&
                            !moreOpen_ && (now - lastPenEventMs_ >= 900)) {
                            lastActivityMs = now;
                            if (overviewOpen_) {
                                const size_t cap = overviewGridCap();
                                if (g == TouchGesture::TwoFingerSwipeLeft && overviewOffset_ + cap < overviewTotal_) {
                                    overviewOffset_ += cap;
                                    overviewConfirmDeletePage_ = -1;
                                    requestOverviewWindow();
                                } else if (g == TouchGesture::TwoFingerSwipeRight && overviewOffset_ > 0) {
                                    overviewOffset_ = (overviewOffset_ > cap) ? (overviewOffset_ - cap) : 0;
                                    overviewConfirmDeletePage_ = -1;
                                    requestOverviewWindow();
                                }
                            } else {
                                if (g == TouchGesture::TwoFingerSwipeLeft) doPageNext(true);
                                else if (g == TouchGesture::TwoFingerSwipeRight) doPagePrev(true);
                            }
                        }
                    }
                }
            }

            // Hold-to-Snap check (fires once per hold position after holding nib steady for 420 ms)
            if (snapEnabled_ && penTouching_ && !strokeSnapped_ && !snapCheckedAtHold_ && tool_ != 5 &&
                !activeStroke_.pts.empty() && activeStroke_.tool != 1 &&
                strokeTraveledPx_ >= 45.0f && (now - penStillSinceMs_ >= kSnapHoldMs)) {
                tryHoldSnapActiveStroke();
            }

            // Flush throttled eraser redraws
            if (pendingEraseRedraw_ && (now - lastEraseRedrawMs_ >= 55)) {
                pendingEraseRedraw_ = false;
                lastEraseRedrawMs_ = now;
                redrawCanvas(RefreshMode::FastUi);
            }

            // Flush live ink (direct fb0 WFM_DU on MTK) or live highlighter (WFM_GL16).
            // Adaptive pacing prevents saturating MTK hwtcon LUT slots during nonstop fast writing.
            if (now - lastInkFlushMs >= inkFlushIntervalMs) {
                if (!pendingInkDirty_.empty()) {
                    disp_.present(gfx_, pendingInkDirty_, RefreshMode::Ink);
                    pendingInkDirty_ = {};
                    lastInkFlushMs = steadyMs();
                    if (disp_.lastPresentMs() > 12) {
                        inkFlushIntervalMs = std::min<int64_t>(44, inkFlushIntervalMs + 6);
                    } else if (disp_.lastPresentMs() <= 8 && inkFlushIntervalMs > 24) {
                        inkFlushIntervalMs = std::max<int64_t>(24, inkFlushIntervalMs - 4);
                    }
                } else if (!pendingHiDirty_.empty()) {
                    disp_.present(gfx_, pendingHiDirty_, RefreshMode::Highlight);
                    pendingHiDirty_ = {};
                    lastInkFlushMs = steadyMs();
                }
            }

            // Deferred color settle: 600 ms after lifting the pen on a colored or highlighter stroke
            if (!pendingColorSettle_.empty() && !penTouching_ && (now - lastPenUpMs_ >= 600)) {
                disp_.present(gfx_, pendingColorSettle_, RefreshMode::Quality);
                pendingColorSettle_ = {};
            }
        }

        if (wet_) wet_->disconnect();
        // Close the X11 window FIRST before unlocking winmgr orientation so our O:LR window
        // is already unmapped (prevents winmgr deadlock / Kindle home stuck in landscape).
        disp_.closeWindow();
        if (orientationLockedByUs_) {
            setWinmgrOrientationLock("U");
        }
        client_->stop();
        if (touchFd >= 0) ::close(touchFd);
        if (pwrFd >= 0) ::close(pwrFd);
        ::close(penFd);
        std::fprintf(stderr, "[slate] native app exited cleanly\n");
        return 0;
    }

private:
    LocalPage& page() { return pages_[pageIndex_]; }

    bool toolbarIsVertical() const {
        return toolbarEdge_ == ToolbarEdge::Left || toolbarEdge_ == ToolbarEdge::Right;
    }

    Rect toolbarRect() const {
        const int W = disp_.width();
        const int H = disp_.height();
        switch (toolbarEdge_) {
            case ToolbarEdge::Top:    return {0, 0, W, kToolbarH};
            case ToolbarEdge::Bottom: return {0, std::max(0, H - kToolbarH), W, kToolbarH};
            case ToolbarEdge::Left:   return {0, 0, kToolbarH, H};
            case ToolbarEdge::Right:  return {std::max(0, W - kToolbarH), 0, kToolbarH, H};
        }
        return {0, 0, W, kToolbarH};
    }

    Rect canvasRect() const {
        const int W = disp_.width();
        const int H = disp_.height();
        switch (toolbarEdge_) {
            case ToolbarEdge::Top:    return {0, kToolbarH, W, std::max(1, H - kToolbarH)};
            case ToolbarEdge::Bottom: return {0, 0, W, std::max(1, H - kToolbarH)};
            case ToolbarEdge::Left:   return {kToolbarH, 0, std::max(1, W - kToolbarH), H};
            case ToolbarEdge::Right:  return {0, 0, std::max(1, W - kToolbarH), H};
        }
        return {0, kToolbarH, W, std::max(1, H - kToolbarH)};
    }

    Rect paperRect() const {
        const Rect cr = canvasRect();
        const float a = pages_.empty() ? 0.0f : pages_[pageIndex_].aspect;
        if (a <= 0.1f) return cr;
        const float ca = static_cast<float>(std::max(1, cr.w)) / static_cast<float>(std::max(1, cr.h));
        if (std::fabs(a / ca - 1.0f) <= 0.15f) return cr;
        int pw = cr.w;
        int ph = cr.h;
        if (ca > a) {
            ph = cr.h;
            pw = std::clamp(static_cast<int>(ph * a + 0.5f), 120, cr.w);
        } else {
            pw = cr.w;
            ph = std::clamp(static_cast<int>(pw / a + 0.5f), 120, cr.h);
        }
        return {cr.x + (cr.w - pw) / 2, cr.y + (cr.h - ph) / 2, pw, ph};
    }

    void syncPaperGeometry() {
        if (wet_) {
            const Rect pr = paperRect();
            wet_->setCanvas(pr.x, pr.y, pr.w, pr.h);
        }
    }

    void syncToolbarGeometry() {
        const Rect tr = toolbarRect();
        const Rect cr = canvasRect();
        touchGestures_.setIgnoreRect(tr.x, tr.y, tr.w, tr.h);
        syncPaperGeometry();
        if (client_) {
            client_->updateHello(makeHello());
            client_->enqueue(wire::encodeSetCanvas(
                static_cast<uint16_t>(std::max(1, cr.w)),
                static_cast<uint16_t>(std::max(1, cr.h))));
        }
    }

    void loadPrefs() {
        FILE* f = std::fopen("/mnt/us/slate/prefs.txt", "r");
        if (!f) return;
        char line[128];
        while (std::fgets(line, sizeof(line), f)) {
            char* nl = std::strpbrk(line, "\r\n");
            if (nl) *nl = '\0';
            if (std::strncmp(line, "portrait_edge=", 14) == 0) {
                portraitEdge_ = parseEdge(line + 14);
            } else if (std::strncmp(line, "landscape_edge=", 15) == 0) {
                landscapeEdge_ = parseEdge(line + 15);
            } else if (std::strncmp(line, "left_handed=", 12) == 0) {
                leftHanded_ = (std::atoi(line + 12) != 0);
            }
        }
        std::fclose(f);
    }

    void savePrefs() const {
        FILE* f = std::fopen("/mnt/us/slate/prefs.txt", "w");
        if (!f) return;
        std::fprintf(f, "portrait_edge=%s\nlandscape_edge=%s\nleft_handed=%d\n",
                     edgeName(portraitEdge_), edgeName(landscapeEdge_), leftHanded_ ? 1 : 0);
        std::fclose(f);
    }

    void setToolbarEdge(ToolbarEdge edge) {
        if (edge == toolbarEdge_) return;
        toolbarEdge_ = edge;
        if (landscape_) landscapeEdge_ = edge;
        else portraitEdge_ = edge;
        savePrefs();
        layoutToolbar();
        if (!selectedIdx_.empty()) recomputeSelectionRect();
        syncToolbarGeometry();
    }

    std::vector<uint8_t> makeHello() const {
        const Rect cr = canvasRect();
        return wire::encodeHello(static_cast<uint16_t>(std::max(1, cr.w)),
                                 static_cast<uint16_t>(std::max(1, cr.h)),
                                 static_cast<uint16_t>(std::max(0, map_.maxPressure)),
                                 false, opts_.deviceLabel, disp_.hasColorPanel());
    }

    RGB highlighterTint(uint8_t colorIdx) const {
        return disp_.hasColorPanel() ? kEinkHiTints[colorIdx % 5] : kBwHiTint;
    }

    void syncWetInkTool() {
        if (!wet_) return;
        // Pause hardware black wet-ink whenever using Highlighter, Eraser, Lasso, Laser,
        // rubber end, side button, or while a UI overlay (More menu / Page Overview) is open.
        const bool wantPen = (tool_ != 1 && tool_ != 2 && tool_ != 5 && tool_ != 6) &&
                             !penEraserNear_ && !penButtonNear_ && !moreOpen_ && !overviewOpen_;
        wet_->setMode(wantPen ? WetInk::Mode::Pen : WetInk::Mode::Paused);
        float t = width_ * 1.25f;
        if (tool_ == 3) t *= 1.55f;
        else if (tool_ == 4) t *= 0.78f;
        wet_->setThickness(std::clamp(t, 2.0f, 12.0f));
    }

    void saveToolMemory() {
        if (tool_ < 5 && tool_ != 2) {
            toolMem_[tool_] = {color_, widthIdx_, width_};
        }
    }

    void selectTool(uint8_t newTool) {
        if (newTool != 5 && !selectedIdx_.empty()) clearSelection(true);
        tool_ = newTool;
        if (tool_ < 5 && tool_ != 2) {
            color_ = toolMem_[tool_].color;
            widthIdx_ = toolMem_[tool_].widthIdx;
            width_ = toolMem_[tool_].width;
        }
    }

    float strokeRadiusPx(uint8_t tool, float width, float pressure) const {
        const Rect pr = paperRect();
        const float minDim = static_cast<float>(std::min(pr.w, pr.h));
        const float scale = minDim / 900.0f;
        const float base = width * scale;
        const float p = std::clamp(pressure, 0.1f, 1.0f);
        if (tool == 1) return std::max(10.0f * scale, base * 2.6f);
        if (tool == 3) return std::max(2.0f * scale, base * 1.55f * (0.78f + 0.35f * p)) * 0.5f;
        if (tool == 4) return std::max(1.25f, base * 0.72f * (0.48f + 0.88f * p)) * 0.5f;
        return std::max(1.35f, base * (0.45f + 1.02f * std::pow(p, 0.82f))) * 0.5f;
    }

    int canvasX(float nx) const {
        const Rect pr = paperRect();
        return pr.x + static_cast<int>(std::clamp(nx, 0.0f, 1.0f) * std::max(0, pr.w - 1) + 0.5f);
    }
    int canvasY(float ny) const {
        const Rect pr = paperRect();
        return pr.y + static_cast<int>(std::clamp(ny, 0.0f, 1.0f) * std::max(0, pr.h - 1) + 0.5f);
    }

    void resetTransientPenState() {
        penInRange_ = false;
        penTouching_ = false;
        penOnToolbar_ = false;
        penOutsidePaper_ = false;
        penEraserNear_ = false;
        penButtonNear_ = false;
        activeStroke_ = {};
        activeStrokeDirty_ = {};
        pendingInkDirty_ = {};
        pendingHiDirty_ = {};
        strokeSnapped_ = false;
        snapCheckedAtHold_ = false;
        localErasing_ = false;
        eraseMutated_ = false;
        eraseBefore_.clear();
        lassoDragging_ = false;
        lassoOnBar_ = false;
        lassoPoly_.clear();
        disp_.setStylusStroke(false);
        syncWetInkTool();
    }

    Rect drawLocalSegment(uint8_t tool, uint8_t color, float width,
                          int x0, int y0, int x1, int y1, float pressure) {
        const Rect clip = paperRect();
        const float r = strokeRadiusPx(tool, width, pressure);
        if (tool == 1) {
            return gfx_.drawSegmentDarken(x0, y0, x1, y1, r, highlighterTint(color), clip);
        }
        const RGB col = disp_.hasColorPanel() ? kEinkColors[color % 5] : RGB{0, 0, 0};
        // Always draw opaque ink on e-ink: translucent alpha (e.g. 210 -> luma 45) gets dropped
        // by 1-bit WFM_A2/WFM_DU waveforms except where consecutive segments overlap at sample dots!
        return gfx_.drawSegment(x0, y0, x1, y1, r, col, 255, clip);
    }

    Rect drawLocalStroke(const LocalStroke& s) {
        Rect dirty{};
        if (s.pts.empty()) return dirty;
        if (s.pts.size() == 1) {
            const int x = canvasX(s.pts[0].nx);
            const int y = canvasY(s.pts[0].ny);
            return drawLocalSegment(s.tool, s.color, s.width, x, y, x, y, s.pts[0].p);
        }
        for (size_t i = 1; i < s.pts.size(); ++i) {
            const int x0 = canvasX(s.pts[i - 1].nx);
            const int y0 = canvasY(s.pts[i - 1].ny);
            const int x1 = canvasX(s.pts[i].nx);
            const int y1 = canvasY(s.pts[i].ny);
            dirty.unite(drawLocalSegment(s.tool, s.color, s.width, x0, y0, x1, y1,
                                         0.5f * (s.pts[i - 1].p + s.pts[i].p)));
        }
        return dirty;
    }

    void drawAllStrokesLayered() {
        for (const auto& s : page().strokes) {
            if (s.tool == 1) drawLocalStroke(s);
        }
        for (const auto& s : page().strokes) {
            if (s.tool != 1) drawLocalStroke(s);
        }
        if (!selectedIdx_.empty() && !selectionRect_.empty()) {
            const RGB boxCol = disp_.hasColorPanel() ? RGB{25, 88, 210} : RGB{30, 30, 30};
            Rect r = selectionRect_;
            if (lassoDragging_) {
                r.x += (lassoDragCur_.x - lassoDragStart_.x);
                r.y += (lassoDragCur_.y - lassoDragStart_.y);
            }
            gfx_.strokeDashedRect(r, boxCol, 3, 14, 10);
            if (!lassoDragging_ && !lassoBarRect_.empty()) {
                drawLassoActionBar();
            }
        }
    }

    void drawLassoActionBar() {
        gfx_.fillRoundRect(lassoBarRect_, 14, {252, 252, 254});
        gfx_.strokeRoundRect(lassoBarRect_, 14, {56, 58, 66}, 3);

        // DELETE button
        const RGB delBg = disp_.hasColorPanel() ? RGB{252, 238, 240} : RGB{242, 242, 245};
        const RGB delFg = disp_.hasColorPanel() ? RGB{186, 28, 46} : RGB{22, 22, 26};
        const RGB delBorder = disp_.hasColorPanel() ? RGB{218, 136, 145} : RGB{164, 164, 170};
        gfx_.fillRoundRect(lassoDelRect_, 10, delBg);
        gfx_.strokeRoundRect(lassoDelRect_, 10, delBorder, 2);
        {
            const std::string lbl = "DELETE";
            const int tw = gfx_.measureText(lbl, 2);
            gfx_.drawText(lassoDelRect_.x + (lassoDelRect_.w - tw) / 2,
                          lassoDelRect_.y + (lassoDelRect_.h - 14) / 2, lbl, 2, delFg);
        }

        // COLOR button (shows preview dot of next color slot)
        gfx_.fillRoundRect(lassoColRect_, 10, {242, 242, 245});
        gfx_.strokeRoundRect(lassoColRect_, 10, {164, 164, 170}, 2);
        {
            const uint8_t nextCol = lassoColorCycle_ % 5;
            const std::string lbl = "COLOR";
            const int tw = gfx_.measureText(lbl, 2);
            const int dotR = 10;
            const int totalW = dotR * 2 + 10 + tw;
            const int startX = lassoColRect_.x + (lassoColRect_.w - totalW) / 2;
            const int cy = lassoColRect_.y + lassoColRect_.h / 2;
            if (disp_.hasColorPanel()) {
                gfx_.fillCircle(startX + dotR, cy, dotR, kEinkColors[nextCol]);
                gfx_.strokeCircle(startX + dotR, cy, dotR + 1, {110, 110, 116}, 2);
            } else {
                const RGB fill = (nextCol == 0) ? RGB{20, 20, 20} : RGB{224, 224, 224};
                gfx_.fillCircle(startX + dotR, cy, dotR, fill);
                gfx_.strokeCircle(startX + dotR, cy, dotR, {60, 60, 60}, 2);
            }
            gfx_.drawText(startX + dotR * 2 + 10, cy - 7, lbl, 2, {22, 22, 26});
        }

        // COPY button
        gfx_.fillRoundRect(lassoCopyRect_, 10, {242, 242, 245});
        gfx_.strokeRoundRect(lassoCopyRect_, 10, {164, 164, 170}, 2);
        {
            const std::string lbl = "COPY";
            const int tw = gfx_.measureText(lbl, 2);
            gfx_.drawText(lassoCopyRect_.x + (lassoCopyRect_.w - tw) / 2,
                          lassoCopyRect_.y + (lassoCopyRect_.h - 14) / 2, lbl, 2, {22, 22, 26});
        }
    }

    void drawTemplateOnCanvas() {
        const Rect cr = canvasRect();
        const Rect pr = paperRect();
        const bool boxed = (pr.x != cr.x || pr.y != cr.y || pr.w != cr.w || pr.h != cr.h);
        if (boxed) {
            // Subtle desk matte around an aspect-fitted sheet (e.g., portrait page viewed in landscape)
            gfx_.fillRect(cr, {232, 234, 238});
            const int bx0 = std::max(cr.x, pr.x - 2);
            const int by0 = std::max(cr.y, pr.y - 2);
            const int bx1 = std::min(cr.x + cr.w, pr.x + pr.w + 2);
            const int by1 = std::min(cr.y + cr.h, pr.y + pr.h + 2);
            gfx_.fillRect({bx0, by0, std::max(1, bx1 - bx0), std::max(1, by1 - by0)}, {164, 168, 176});
        }
        // Pure white (255,255,255) prevents WFM_A2/DU ink boxes!
        gfx_.fillRect(pr, {255, 255, 255});

        // If a PDF/image slide backdrop is active for this page, draw it cleanly underneath strokes!
        if (!backdropRgb_.empty() && backdropW_ > 0 && backdropH_ > 0) {
            gfx_.blitRgbFit(pr, backdropRgb_.data(), backdropW_, backdropH_);
            return;
        }

        if (templateId_ == 0) return;

        const RGB gridCol{205, 206, 210};
        const int step = std::max(48, std::min(pr.w, pr.h) / 22);
        const int xEnd = pr.x + pr.w;
        const int yEnd = pr.y + pr.h;
        if (templateId_ == 1) {
            for (int y = pr.y + step; y < yEnd; y += step) gfx_.fillRect({pr.x, y, pr.w, 1}, gridCol);
        } else if (templateId_ == 2) {
            for (int y = pr.y + step; y < yEnd; y += step) {
                for (int x = pr.x + step; x < xEnd; x += step) gfx_.fillCircle(x, y, 2, {180, 182, 188});
            }
        } else if (templateId_ == 3) {
            for (int x = pr.x + step; x < xEnd; x += step) gfx_.fillRect({x, pr.y, 1, pr.h}, gridCol);
            for (int y = pr.y + step; y < yEnd; y += step) gfx_.fillRect({pr.x, y, pr.w, 1}, gridCol);
        }
    }

    void layoutToolbar() {
        buttons_.clear();
        menuButtons_.clear();
        const int W = disp_.width();
        const int H = disp_.height();
        const Rect tr = toolbarRect();
        const bool vert = toolbarIsVertical();
        const int barLen = vert ? H : W;
        const int cross = 74;
        const int crossOff = (kToolbarH - cross) / 2;

        // Compact floating pill when toolbar is hidden
        if (!vert) {
            const int pillW = 360;
            const int pillX = leftHanded_ ? 18 : (W - pillW - 18);
            collapsedPillRect_ = {pillX, tr.y + crossOff, pillW, cross};
        } else {
            const int pillH = 210;
            const int pillY = leftHanded_ ? (H - pillH - 18) : 18;
            collapsedPillRect_ = {tr.x + (kToolbarH - 78) / 2, pillY, 78, pillH};
        }

        // Clean icon-only buttons fit comfortably on 1860px (B&W), 1986px (Colorsoft), and Landscape
        const bool wide = (barLen >= 2200);
        const int gap = wide ? 9 : 6;
        const int iconSz = wide ? 72 : 58;
        const int swSz = wide ? 56 : 46;
        const int pgSz = wide ? 96 : 78;

        std::vector<std::pair<int, BtnAction>> leftGroup = {
            {iconSz, BtnAction::ToolPen},
            {iconSz, BtnAction::ToolMarker},
            {iconSz, BtnAction::ToolPencil},
            {iconSz, BtnAction::ToolHighlighter},
            {iconSz, BtnAction::ToolEraser},
            {iconSz, BtnAction::ToolLasso},
            {iconSz, BtnAction::ToolLaser},
            {10, BtnAction::CloseApp},  // spacer sentinel (action ignored when sz == 10)
            {swSz, BtnAction::Color0},
            {swSz, BtnAction::Color1},
            {swSz, BtnAction::Color2},
            {swSz, BtnAction::Color3},
            {swSz, BtnAction::Color4},
            {10, BtnAction::CloseApp},  // spacer sentinel
            {iconSz, BtnAction::CycleWidth},
            {iconSz, BtnAction::CycleTemplate},
        };

        auto makeBtnRect = [&](int along, int len) -> Rect {
            if (!vert) return {along, tr.y + crossOff, len, cross};
            return {tr.x + crossOff, along, cross, len};
        };

        // Normal:   [dot] [Tools..Colors..W..T]   ...   [Undo Redo Clear] [< 1/N > +] [More] [Close]
        // LeftHand: [Close] [More] [< 1/N > +] [Undo Redo Clear]   ...   [Tools..Colors..W..T] [dot]
        if (!leftHanded_) {
            statusDotPos_ = vert ? Point{tr.x + kToolbarH / 2, 22} : Point{22, tr.y + kToolbarH / 2};
            int p = 44;
            for (const auto& item : leftGroup) {
                if (item.first == 10) {
                    p += 8;
                    continue;
                }
                buttons_.push_back({makeBtnRect(p, item.first), item.second, ""});
                p += item.first + gap;
            }
            int rp = barLen - 14;
            auto addFar = [&](int sz, BtnAction act) {
                rp -= sz;
                buttons_.push_back({makeBtnRect(rp, sz), act, ""});
                rp -= gap;
            };
            addFar(iconSz, BtnAction::CloseApp);
            addFar(iconSz, BtnAction::MoreMenu);
            moreBtnRect_ = buttons_.back().rect;
            rp -= 6;
            addFar(iconSz, BtnAction::PageNew);
            addFar(iconSz, BtnAction::PageNext);
            addFar(pgSz, BtnAction::PageOverview);
            pageCounterRect_ = buttons_.back().rect;
            addFar(iconSz, BtnAction::PagePrev);
            rp -= 6;
            addFar(iconSz, BtnAction::Clear);
            addFar(iconSz, BtnAction::Redo);
            addFar(iconSz, BtnAction::Undo);
        } else {
            statusDotPos_ = vert ? Point{tr.x + kToolbarH / 2, H - 22} : Point{W - 22, tr.y + kToolbarH / 2};
            int p = 14;
            auto addNear = [&](int sz, BtnAction act) {
                buttons_.push_back({makeBtnRect(p, sz), act, ""});
                p += sz + gap;
            };
            addNear(iconSz, BtnAction::CloseApp);
            addNear(iconSz, BtnAction::MoreMenu);
            moreBtnRect_ = buttons_.back().rect;
            p += 6;
            addNear(iconSz, BtnAction::PagePrev);
            addNear(pgSz, BtnAction::PageOverview);
            pageCounterRect_ = buttons_.back().rect;
            addNear(iconSz, BtnAction::PageNext);
            addNear(iconSz, BtnAction::PageNew);
            p += 6;
            addNear(iconSz, BtnAction::Undo);
            addNear(iconSz, BtnAction::Redo);
            addNear(iconSz, BtnAction::Clear);

            int rp = barLen - 44;
            for (auto it = leftGroup.rbegin(); it != leftGroup.rend(); ++it) {
                if (it->first == 10) {
                    rp -= 8;
                    continue;
                }
                rp -= it->first;
                buttons_.push_back({makeBtnRect(rp, it->first), it->second, ""});
                rp -= gap;
            }
        }

        // Layout the `...` More popover menu adjacent to `moreBtnRect_` on the canvas side
        const int mw = 376;
        const int rowH = 66;
        const int pad = 14;
        const int headH = 42;
        const int mh = pad + headH + 7 * (rowH + 10) + pad - 10;
        int mx = 16;
        int my = 16;
        switch (toolbarEdge_) {
            case ToolbarEdge::Top:
                mx = std::clamp(moreBtnRect_.x + moreBtnRect_.w - mw, 16, std::max(16, W - mw - 16));
                my = tr.y + tr.h + 10;
                break;
            case ToolbarEdge::Bottom:
                mx = std::clamp(moreBtnRect_.x + moreBtnRect_.w - mw, 16, std::max(16, W - mw - 16));
                my = std::max(16, tr.y - mh - 10);
                break;
            case ToolbarEdge::Left:
                mx = tr.x + tr.w + 10;
                my = std::clamp(moreBtnRect_.y + moreBtnRect_.h - mh, 16, std::max(16, H - mh - 16));
                break;
            case ToolbarEdge::Right:
                mx = std::max(16, tr.x - mw - 10);
                my = std::clamp(moreBtnRect_.y + moreBtnRect_.h - mh, 16, std::max(16, H - mh - 16));
                break;
        }
        moreMenuRect_ = {mx, my, mw, mh};

        int iy = my + pad + headH;
        // 1-tap 4-way toolbar edge selector: [TOP] [BOT] [LEFT] [RIGHT]
        {
            const int innerW = mw - 2 * pad;
            const int segGap = 6;
            const int segW = (innerW - 3 * segGap) / 4;
            int sx = mx + pad;
            const std::pair<BtnAction, const char*> edges[4] = {
                {BtnAction::MenuBarTop, "TOP"},
                {BtnAction::MenuBarBottom, "BOT"},
                {BtnAction::MenuBarLeft, "LEFT"},
                {BtnAction::MenuBarRight, "RIGHT"},
            };
            for (int i = 0; i < 4; ++i) {
                const int w = (i == 3) ? (mx + mw - pad - sx) : segW;
                menuButtons_.push_back({{sx, iy, w, rowH}, edges[i].first, edges[i].second});
                sx += w + segGap;
            }
            iy += rowH + 10;
        }

        auto addMenu = [&](BtnAction act, const char* lbl) {
            menuButtons_.push_back({{mx + pad, iy, mw - 2 * pad, rowH}, act, lbl});
            iy += rowH + 10;
        };
        addMenu(BtnAction::MenuRotate, "ROTATE");
        addMenu(BtnAction::MenuLeftHand, "LEFT HAND");
        addMenu(BtnAction::MenuHideBar, "HIDE BAR");
        addMenu(BtnAction::MenuToggleSnap, "SNAP");
        addMenu(BtnAction::MenuFullRefresh, "FULL REFRESH");
        addMenu(BtnAction::MenuDeletePage, "DELETE PAGE");
    }

    std::string statusSummaryText() const {
        char buf[32];
        if (batteryPct_ >= 0) {
            std::snprintf(buf, sizeof(buf), "%s %d%%", lastClockStr_.c_str(), batteryPct_);
        } else {
            std::snprintf(buf, sizeof(buf), "%s", lastClockStr_.c_str());
        }
        return buf;
    }

    void drawMoreMenu() {
        if (!moreOpen_) return;
        gfx_.fillRoundRect(moreMenuRect_, 16, {252, 252, 252});
        gfx_.strokeRoundRect(moreMenuRect_, 16, {40, 40, 44}, 3);

        // Header: live Clock + Battery readout
        const std::string hdr = statusSummaryText();
        const int tw = gfx_.measureText(hdr, 2);
        gfx_.drawText(moreMenuRect_.x + (moreMenuRect_.w - tw) / 2,
                      moreMenuRect_.y + 18, hdr, 2, {70, 70, 76});

        const RGB darkFill = disp_.hasColorPanel() ? RGB{24, 24, 28} : RGB{0, 0, 0};
        for (const auto& mb : menuButtons_) {
            bool active = false;
            bool danger = false;
            std::string label = mb.label;
            if (mb.action == BtnAction::MenuBarTop) {
                active = (toolbarEdge_ == ToolbarEdge::Top);
            } else if (mb.action == BtnAction::MenuBarBottom) {
                active = (toolbarEdge_ == ToolbarEdge::Bottom);
            } else if (mb.action == BtnAction::MenuBarLeft) {
                active = (toolbarEdge_ == ToolbarEdge::Left);
            } else if (mb.action == BtnAction::MenuBarRight) {
                active = (toolbarEdge_ == ToolbarEdge::Right);
            } else if (mb.action == BtnAction::MenuRotate) {
                active = landscape_;
                label = landscape_ ? "PORTRAIT" : "LANDSCAPE";
            } else if (mb.action == BtnAction::MenuLeftHand) {
                active = leftHanded_;
                label = leftHanded_ ? "LEFT HAND: ON" : "LEFT HAND: OFF";
            } else if (mb.action == BtnAction::MenuToggleSnap) {
                active = snapEnabled_;
                label = snapEnabled_ ? "SNAP: ON" : "SNAP: OFF";
            } else if (mb.action == BtnAction::MenuDeletePage) {
                danger = true;
                active = menuConfirmDelete_;
                label = menuConfirmDelete_ ? "CONFIRM DELETE?" : "DELETE PAGE";
            }
            RGB bg = active ? darkFill : RGB{242, 242, 245};
            RGB fg = active ? RGB{255, 255, 255} : darkFill;
            RGB border = active ? darkFill : RGB{160, 160, 166};
            if (danger && disp_.hasColorPanel()) {
                if (active) {
                    bg = {196, 32, 52};
                    fg = {255, 255, 255};
                    border = {160, 20, 38};
                } else {
                    bg = {252, 240, 242};
                    fg = {184, 28, 46};
                    border = {216, 130, 140};
                }
            }
            gfx_.fillRoundRect(mb.rect, 12, bg);
            gfx_.strokeRoundRect(mb.rect, 12, border, 2);
            const int lw = gfx_.measureText(label, 2);
            gfx_.drawText(mb.rect.x + (mb.rect.w - lw) / 2,
                          mb.rect.y + (mb.rect.h - 14) / 2, label, 2, fg);
        }
    }

    void drawToolbar() {
        const Rect tr = toolbarRect();
        const bool vert = toolbarIsVertical();
        if (toolbarHidden_) {
            // Distraction-free white edge band + sleek floating corner pill
            gfx_.fillRect(tr, {255, 255, 255});
            gfx_.fillRoundRect(collapsedPillRect_, 20, {244, 244, 246});
            gfx_.strokeRoundRect(collapsedPillRect_, 20, {160, 160, 166}, 2);

            if (!vert) {
                const int cy = collapsedPillRect_.y + collapsedPillRect_.h / 2;
                const int dotX = collapsedPillRect_.x + 26;
                if (client_ && client_->connected()) {
                    const RGB dotCol = disp_.hasColorPanel() ? RGB{24, 150, 72} : RGB{0, 0, 0};
                    gfx_.fillCircle(dotX, cy, 8, dotCol);
                } else {
                    gfx_.strokeCircle(dotX, cy, 8, {130, 130, 134}, 2);
                }

                char pbuf[48];
                if (batteryPct_ >= 0) {
                    std::snprintf(pbuf, sizeof(pbuf), "%s %d%% %zu/%zu",
                                  lastClockStr_.c_str(), batteryPct_, pageIndex_ + 1, pages_.size());
                } else {
                    std::snprintf(pbuf, sizeof(pbuf), "%s %zu/%zu",
                                  lastClockStr_.c_str(), pageIndex_ + 1, pages_.size());
                }
                const std::string txt = pbuf;
                gfx_.drawText(collapsedPillRect_.x + 48, cy - 7, txt, 2, {24, 24, 28});

                Rect expR{collapsedPillRect_.x + collapsedPillRect_.w - 58, collapsedPillRect_.y + 12, 46, 50};
                gfx_.drawIcon(expR, IconKind::Expand, {24, 24, 28}, {244, 244, 246});
            } else {
                const int cx = collapsedPillRect_.x + collapsedPillRect_.w / 2;
                const int dotY = collapsedPillRect_.y + 24;
                if (client_ && client_->connected()) {
                    const RGB dotCol = disp_.hasColorPanel() ? RGB{24, 150, 72} : RGB{0, 0, 0};
                    gfx_.fillCircle(cx, dotY, 8, dotCol);
                } else {
                    gfx_.strokeCircle(cx, dotY, 8, {130, 130, 134}, 2);
                }

                char pbuf[24];
                std::snprintf(pbuf, sizeof(pbuf), "%zu/%zu", pageIndex_ + 1, pages_.size());
                const std::string ptxt = pbuf;
                const int pw = gfx_.measureText(ptxt, 2);
                gfx_.drawText(cx - pw / 2, collapsedPillRect_.y + 56, ptxt, 2, {24, 24, 28});

                const int cw = gfx_.measureText(lastClockStr_, 2);
                gfx_.drawText(cx - cw / 2, collapsedPillRect_.y + 92, lastClockStr_, 2, {70, 70, 76});

                Rect expR{collapsedPillRect_.x + 14, collapsedPillRect_.y + collapsedPillRect_.h - 62, 50, 48};
                gfx_.drawIcon(expR, IconKind::Expand, {24, 24, 28}, {244, 244, 246});
            }
            return;
        }

        gfx_.fillRect(tr, {244, 244, 244});
        switch (toolbarEdge_) {
            case ToolbarEdge::Top:
                gfx_.fillRect({tr.x, tr.y + tr.h - 2, tr.w, 2}, {182, 182, 186});
                break;
            case ToolbarEdge::Bottom:
                gfx_.fillRect({tr.x, tr.y, tr.w, 2}, {182, 182, 186});
                break;
            case ToolbarEdge::Left:
                gfx_.fillRect({tr.x + tr.w - 2, tr.y, 2, tr.h}, {182, 182, 186});
                break;
            case ToolbarEdge::Right:
                gfx_.fillRect({tr.x, tr.y, 2, tr.h}, {182, 182, 186});
                break;
        }

        // Live connection status dot
        if (client_ && client_->connected()) {
            const RGB dotCol = disp_.hasColorPanel() ? RGB{24, 150, 72} : RGB{0, 0, 0};
            gfx_.fillCircle(statusDotPos_.x, statusDotPos_.y, 9, dotCol);
        } else {
            gfx_.strokeCircle(statusDotPos_.x, statusDotPos_.y, 9, {130, 130, 134}, 3);
        }

        for (const auto& b : buttons_) {
            bool active = false;
            int swatchIdx = -1;
            if (b.action == BtnAction::ToolPen) active = (tool_ == 0);
            else if (b.action == BtnAction::ToolHighlighter) active = (tool_ == 1);
            else if (b.action == BtnAction::ToolEraser) active = (tool_ == 2);
            else if (b.action == BtnAction::ToolMarker) active = (tool_ == 3);
            else if (b.action == BtnAction::ToolPencil) active = (tool_ == 4);
            else if (b.action == BtnAction::ToolLasso) active = (tool_ == 5);
            else if (b.action == BtnAction::ToolLaser) active = (tool_ == 6);
            else if (b.action == BtnAction::PageOverview) active = overviewOpen_;
            else if (b.action == BtnAction::MoreMenu) active = moreOpen_;
            else if (b.action >= BtnAction::Color0 && b.action <= BtnAction::Color4) {
                swatchIdx = static_cast<int>(b.action) - static_cast<int>(BtnAction::Color0);
                active = (color_ == swatchIdx);
            }

            if (swatchIdx >= 0) {
                const int cx = b.rect.x + b.rect.w / 2;
                const int cy = b.rect.y + b.rect.h / 2;
                if (disp_.hasColorPanel()) {
                    gfx_.fillCircle(cx, cy, 17, kEinkColors[swatchIdx]);
                } else {
                    const RGB bwFill = (swatchIdx == 0) ? RGB{20, 20, 20} : RGB{232, 232, 232};
                    const RGB bwTxt = (swatchIdx == 0) ? RGB{255, 255, 255} : RGB{20, 20, 20};
                    gfx_.fillCircle(cx, cy, 17, bwFill);
                    gfx_.strokeCircle(cx, cy, 17, {70, 70, 70}, 2);
                    const int tw = gfx_.measureText(kBwSwatchLabels[swatchIdx], 2);
                    gfx_.drawText(cx - tw / 2, cy - 7, kBwSwatchLabels[swatchIdx], 2, bwTxt);
                }
                if (active) {
                    gfx_.strokeCircle(cx, cy, 22, {16, 16, 16}, 4);
                } else if (disp_.hasColorPanel()) {
                    gfx_.strokeCircle(cx, cy, 19, {180, 180, 184}, 2);
                }
                continue;
            }

            const RGB darkInk = disp_.hasColorPanel() ? RGB{22, 22, 24} : RGB{0, 0, 0};
            const RGB bg = active ? darkInk : RGB{255, 255, 255};
            const RGB fg = active ? RGB{255, 255, 255} : darkInk;
            gfx_.fillRoundRect(b.rect, 12, bg);
            gfx_.strokeRoundRect(b.rect, 12, active ? darkInk : RGB{188, 188, 192}, 2);

            if (b.action == BtnAction::CycleWidth) {
                const int cx = b.rect.x + b.rect.w / 2;
                const int cy = b.rect.y + b.rect.h / 2;
                const int r = (widthIdx_ == 0) ? 5 : (widthIdx_ == 1 ? 9 : 14);
                gfx_.fillCircle(cx, cy, r, fg);
                continue;
            }
            if (b.action == BtnAction::PageOverview) {
                // Tappable page counter ("1/2", scales smoothly for >= 100 pages)
                char pbuf[24];
                std::snprintf(pbuf, sizeof(pbuf), "%zu/%zu", pageIndex_ + 1, pages_.size());
                const std::string ptxt = pbuf;
                const int scale = (gfx_.measureText(ptxt, 3) <= b.rect.w - 10) ? 3 : 2;
                const int tw = gfx_.measureText(ptxt, scale);
                const int tx = b.rect.x + (b.rect.w - tw) / 2;
                const int ty = b.rect.y + (b.rect.h - 7 * scale) / 2;
                gfx_.drawText(tx, ty, ptxt, scale, fg);
                continue;
            }

            IconKind icon = IconKind::Pen;
            switch (b.action) {
                case BtnAction::ToolPen: icon = IconKind::Pen; break;
                case BtnAction::ToolMarker: icon = IconKind::Marker; break;
                case BtnAction::ToolPencil: icon = IconKind::Pencil; break;
                case BtnAction::ToolHighlighter: icon = IconKind::Highlighter; break;
                case BtnAction::ToolEraser: icon = IconKind::Eraser; break;
                case BtnAction::ToolLasso: icon = IconKind::Lasso; break;
                case BtnAction::ToolLaser: icon = IconKind::Laser; break;
                case BtnAction::CycleTemplate:
                    icon = (templateId_ == 0) ? IconKind::TemplateBlank
                         : (templateId_ == 1) ? IconKind::TemplateRuled
                         : (templateId_ == 2) ? IconKind::TemplateDots
                                              : IconKind::TemplateGraph;
                    break;
                case BtnAction::Undo: icon = IconKind::Undo; break;
                case BtnAction::Redo: icon = IconKind::Redo; break;
                case BtnAction::Clear: icon = IconKind::Clear; break;
                case BtnAction::PagePrev: icon = IconKind::PagePrev; break;
                case BtnAction::PageNext: icon = IconKind::PageNext; break;
                case BtnAction::PageNew: icon = IconKind::PageNew; break;
                case BtnAction::MoreMenu: icon = IconKind::More; break;
                case BtnAction::CloseApp: icon = IconKind::Close; break;
                default: break;
            }
            gfx_.drawIcon(b.rect, icon, fg, bg);
        }
    }

    void redrawToolbar(RefreshMode mode) {
        drawToolbar();
        disp_.present(gfx_, toolbarRect(), mode);
        if (moreOpen_) {
            drawMoreMenu();
            disp_.present(gfx_, moreMenuRect_, mode);
        }
    }

    void redrawCanvas(RefreshMode mode) {
        pendingInkDirty_ = {};
        pendingHiDirty_ = {};
        pendingColorSettle_ = {};
        pendingEraseRedraw_ = false;
        if (overviewOpen_) {
            drawOverview();
        } else {
            drawTemplateOnCanvas();
            drawAllStrokesLayered();
        }
        if (moreOpen_) drawMoreMenu();
        disp_.present(gfx_, canvasRect(), mode);
    }

    void redrawCanvasWithActive(RefreshMode mode) {
        pendingInkDirty_ = {};
        pendingHiDirty_ = {};
        pendingColorSettle_ = {};
        drawTemplateOnCanvas();
        drawAllStrokesLayered();
        if (!activeStroke_.pts.empty()) drawLocalStroke(activeStroke_);
        if (moreOpen_) drawMoreMenu();
        disp_.present(gfx_, canvasRect(), mode);
    }

    void redrawAll(RefreshMode mode) {
        pendingInkDirty_ = {};
        pendingHiDirty_ = {};
        pendingColorSettle_ = {};
        pendingEraseRedraw_ = false;
        drawToolbar();
        if (overviewOpen_) {
            drawOverview();
        } else {
            drawTemplateOnCanvas();
            drawAllStrokesLayered();
        }
        if (moreOpen_) drawMoreMenu();
        disp_.present(gfx_, {0, 0, disp_.width(), disp_.height()}, mode);
    }

    void clearSelection(bool redraw) {
        const bool had = !selectedIdx_.empty();
        selectedIdx_.clear();
        selectionRect_ = {};
        lassoBarRect_ = {};
        lassoDelRect_ = {};
        lassoColRect_ = {};
        lassoCopyRect_ = {};
        lassoPoly_.clear();
        lassoDragging_ = false;
        lassoOnBar_ = false;
        if (had && redraw) redrawCanvas(RefreshMode::Quality);
    }

    void recomputeSelectionRect() {
        selectionRect_ = {};
        lassoBarRect_ = {};
        lassoDelRect_ = {};
        lassoColRect_ = {};
        lassoCopyRect_ = {};
        if (selectedIdx_.empty()) return;
        const Rect cr = canvasRect();
        int minX = cr.x + cr.w, minY = cr.y + cr.h, maxX = cr.x, maxY = cr.y;
        bool any = false;
        for (uint16_t idx : selectedIdx_) {
            if (idx >= page().strokes.size()) continue;
            for (const auto& pt : page().strokes[idx].pts) {
                const int px = canvasX(pt.nx);
                const int py = canvasY(pt.ny);
                minX = std::min(minX, px);
                minY = std::min(minY, py);
                maxX = std::max(maxX, px);
                maxY = std::max(maxY, py);
                any = true;
            }
        }
        if (any) {
            constexpr int pad = 18;
            const int rx0 = std::max(cr.x, minX - pad);
            const int ry0 = std::max(cr.y, minY - pad);
            const int rx1 = std::min(cr.x + cr.w, maxX + pad);
            const int ry1 = std::min(cr.y + cr.h, maxY + pad);
            selectionRect_ = {rx0, ry0, std::max(1, rx1 - rx0), std::max(1, ry1 - ry0)};
            // Place floating Lasso Action Pill above selection (or below if near top of canvas)
            constexpr int barW = 468;
            constexpr int barH = 66;
            constexpr int innerPad = 8;
            constexpr int gap = 8;
            const int bx = std::clamp(selectionRect_.x + (selectionRect_.w - barW) / 2,
                                      cr.x + 16, std::max(cr.x + 16, cr.x + cr.w - barW - 16));
            int by = selectionRect_.y - barH - 14;
            if (by < cr.y + 10) {
                by = std::min(cr.y + cr.h - barH - 16, selectionRect_.y + selectionRect_.h + 14);
            }
            lassoBarRect_ = {bx, by, barW, barH};
            const int btnW = (barW - 2 * innerPad - 2 * gap) / 3;
            const int btnH = barH - 2 * innerPad;
            lassoDelRect_ = {bx + innerPad, by + innerPad, btnW, btnH};
            lassoColRect_ = {bx + innerPad + btnW + gap, by + innerPad, btnW, btnH};
            lassoCopyRect_ = {bx + innerPad + 2 * (btnW + gap), by + innerPad, btnW, btnH};

            // Seed next color cycle slot different from first selected stroke's color
            if (selectedIdx_[0] < page().strokes.size()) {
                lassoColorCycle_ = static_cast<uint8_t>((page().strokes[selectedIdx_[0]].color + 1) % 5);
            }
        }
    }

    bool handleLassoBarTap(int x, int y) {
        if (selectedIdx_.empty() || lassoBarRect_.empty() || !lassoBarRect_.contains(x, y)) return false;

        std::vector<uint16_t> sortedIdx = selectedIdx_;
        std::sort(sortedIdx.begin(), sortedIdx.end());
        sortedIdx.erase(std::unique(sortedIdx.begin(), sortedIdx.end()), sortedIdx.end());

        if (lassoDelRect_.contains(x, y)) {
            pushUndoReplace(page().strokes);
            std::vector<LocalStroke> kept;
            kept.reserve(page().strokes.size());
            size_t si = 0;
            for (size_t i = 0; i < page().strokes.size(); ++i) {
                if (si < sortedIdx.size() && sortedIdx[si] == static_cast<uint16_t>(i)) {
                    ++si;
                } else {
                    kept.push_back(std::move(page().strokes[i]));
                }
            }
            page().strokes = std::move(kept);
            client_->enqueue(wire::encodeEditStrokes(1, 0, sortedIdx));
            clearSelection(false);
            redrawCanvas(RefreshMode::Quality);
            return true;
        }
        if (lassoColRect_.contains(x, y)) {
            const uint8_t nextCol = lassoColorCycle_ % 5;
            lassoColorCycle_ = static_cast<uint8_t>((nextCol + 1) % 5);
            pushUndoReplace(page().strokes);
            for (uint16_t idx : sortedIdx) {
                if (idx < page().strokes.size()) page().strokes[idx].color = nextCol;
            }
            client_->enqueue(wire::encodeEditStrokes(2, nextCol, sortedIdx));
            redrawCanvas(RefreshMode::Quality);
            return true;
        }
        if (lassoCopyRect_.contains(x, y)) {
            pushUndoReplace(page().strokes);
            std::vector<uint16_t> newSel;
            newSel.reserve(sortedIdx.size());
            constexpr float dx = 0.035f;
            constexpr float dy = 0.035f;
            for (uint16_t idx : sortedIdx) {
                if (idx >= page().strokes.size()) continue;
                LocalStroke dup = page().strokes[idx];
                for (auto& pt : dup.pts) {
                    pt.nx = std::clamp(pt.nx + dx, 0.0f, 1.0f);
                    pt.ny = std::clamp(pt.ny + dy, 0.0f, 1.0f);
                }
                dup.recomputeBBox();
                newSel.push_back(static_cast<uint16_t>(page().strokes.size()));
                page().strokes.push_back(std::move(dup));
            }
            client_->enqueue(wire::encodeEditStrokes(3, 0, sortedIdx));
            selectedIdx_ = std::move(newSel);
            recomputeSelectionRect();
            redrawCanvas(RefreshMode::Quality);
            return true;
        }
        return true;  // absorbed tap inside pill frame
    }

    void tryHoldSnapActiveStroke() {
        snapCheckedAtHold_ = true;  // avoid 1 ms busy-loop if this hold isn't a snappable shape
        strokeSnapped_ = true;      // fire at most once per stroke once snapped
        if (activeStroke_.pts.size() < 6) {
            strokeSnapped_ = false;
            return;
        }
        std::vector<GeomPt> raw;
        raw.reserve(activeStroke_.pts.size());
        for (const auto& pt : activeStroke_.pts) raw.push_back({pt.nx, pt.ny, pt.p});
        const Rect pr = paperRect();
        const float aspect = static_cast<float>(std::max(1, pr.w)) /
                             static_cast<float>(std::max(1, pr.h));
        std::vector<GeomPt> snapped;
        if (!snapStrokeGeometry(raw, aspect, snapped)) {
            strokeSnapped_ = false;
            return;
        }
        activeStroke_.pts.clear();
        activeStroke_.pts.reserve(snapped.size());
        for (const auto& gp : snapped) activeStroke_.pts.push_back({gp.nx, gp.ny, gp.p});
        redrawCanvasWithActive(RefreshMode::Quality);
    }

    void pushUndoAdd() {
        UndoEntry e;
        e.kind = UndoEntry::Kind::AddStroke;
        page().undoStack.push_back(std::move(e));
        if (page().undoStack.size() > 100) page().undoStack.erase(page().undoStack.begin());
        page().redoStack.clear();
    }

    void pushUndoReplace(std::vector<LocalStroke> before) {
        UndoEntry e;
        e.kind = UndoEntry::Kind::ReplaceAll;
        e.before = std::move(before);
        page().undoStack.push_back(std::move(e));
        size_t fullCount = 0;
        for (const auto& it : page().undoStack) {
            if (it.kind == UndoEntry::Kind::ReplaceAll) ++fullCount;
        }
        while (fullCount > 12) {
            for (auto it = page().undoStack.begin(); it != page().undoStack.end(); ++it) {
                if (it->kind == UndoEntry::Kind::ReplaceAll) {
                    page().undoStack.erase(it);
                    --fullCount;
                    break;
                }
            }
        }
        page().redoStack.clear();
    }

    void doUndo(bool notifyServer) {
        clearSelection(false);
        if (notifyServer && client_ && client_->connected()) {
            client_->enqueue(wire::encodeCtrl(MsgType::CtrlUndo));
            return;
        }
        if (page().undoStack.empty()) return;
        UndoEntry e = std::move(page().undoStack.back());
        page().undoStack.pop_back();
        if (e.kind == UndoEntry::Kind::AddStroke) {
            if (!page().strokes.empty()) {
                e.stroke = std::move(page().strokes.back());
                page().strokes.pop_back();
                page().redoStack.push_back(std::move(e));
            }
        } else {
            UndoEntry re;
            re.kind = UndoEntry::Kind::ReplaceAll;
            re.before = std::move(page().strokes);
            page().strokes = std::move(e.before);
            page().redoStack.push_back(std::move(re));
        }
        if (notifyServer) client_->enqueue(wire::encodeCtrl(MsgType::CtrlUndo));
        redrawCanvas(RefreshMode::Quality);
    }

    void doRedo(bool notifyServer) {
        clearSelection(false);
        if (notifyServer && client_ && client_->connected()) {
            client_->enqueue(wire::encodeCtrl(MsgType::CtrlRedo));
            return;
        }
        if (page().redoStack.empty()) return;
        UndoEntry e = std::move(page().redoStack.back());
        page().redoStack.pop_back();
        if (e.kind == UndoEntry::Kind::AddStroke) {
            page().strokes.push_back(std::move(e.stroke));
            UndoEntry ue;
            ue.kind = UndoEntry::Kind::AddStroke;
            page().undoStack.push_back(std::move(ue));
        } else {
            UndoEntry ue;
            ue.kind = UndoEntry::Kind::ReplaceAll;
            ue.before = std::move(page().strokes);
            page().strokes = std::move(e.before);
            page().undoStack.push_back(std::move(ue));
        }
        if (notifyServer) client_->enqueue(wire::encodeCtrl(MsgType::CtrlRedo));
        redrawCanvas(RefreshMode::Quality);
    }

    void doClear(bool notifyServer) {
        clearSelection(false);
        if (notifyServer && client_ && client_->connected()) {
            client_->enqueue(wire::encodeCtrl(MsgType::CtrlClear));
            return;
        }
        if (!page().strokes.empty()) {
            pushUndoReplace(std::move(page().strokes));
            page().strokes.clear();
        }
        if (backdropRgb_.empty()) {
            page().aspect = 0.0f;
            syncPaperGeometry();
        }
        if (notifyServer) client_->enqueue(wire::encodeCtrl(MsgType::CtrlClear));
        redrawCanvas(RefreshMode::Quality);
    }

    void doPagePrev(bool notifyServer) {
        clearSelection(false);
        if (notifyServer && client_ && client_->connected()) {
            if (pageIndex_ > 0) client_->enqueue(wire::encodeCtrl(MsgType::CtrlPagePrev));
            return;
        }
        if (pageIndex_ > 0) {
            --pageIndex_;
            std::vector<uint8_t>().swap(backdropRgb_);
            backdropW_ = backdropH_ = 0;
            syncPaperGeometry();
            if (notifyServer) client_->enqueue(wire::encodeCtrl(MsgType::CtrlPagePrev));
            redrawAll(RefreshMode::Quality);
        }
    }

    void doPageNext(bool notifyServer) {
        clearSelection(false);
        if (notifyServer && client_ && client_->connected()) {
            client_->enqueue(wire::encodeCtrl(MsgType::CtrlPageNext));
            return;
        }
        if (pageIndex_ + 1 < pages_.size()) {
            ++pageIndex_;
        } else {
            pages_.emplace_back();
            pageIndex_ = pages_.size() - 1;
        }
        std::vector<uint8_t>().swap(backdropRgb_);
        backdropW_ = backdropH_ = 0;
        syncPaperGeometry();
        if (notifyServer) client_->enqueue(wire::encodeCtrl(MsgType::CtrlPageNext));
        redrawAll(RefreshMode::Quality);
    }

    void doPageNew(bool notifyServer) {
        clearSelection(false);
        if (notifyServer && client_ && client_->connected()) {
            client_->enqueue(wire::encodeCtrl(MsgType::CtrlPageNew));
            return;
        }
        pages_.insert(pages_.begin() + static_cast<std::ptrdiff_t>(pageIndex_ + 1), LocalPage{});
        ++pageIndex_;
        std::vector<uint8_t>().swap(backdropRgb_);
        backdropW_ = backdropH_ = 0;
        syncPaperGeometry();
        if (notifyServer) client_->enqueue(wire::encodeCtrl(MsgType::CtrlPageNew));
        redrawAll(RefreshMode::Quality);
    }

    void doPageGoto(uint16_t targetIdx) {
        clearSelection(false);
        if (client_ && client_->connected()) {
            if (targetIdx == pageIndex_) {
                redrawAll(RefreshMode::Quality);
                return;
            }
            client_->enqueue(wire::encodePageGoto(targetIdx));
            return;
        }
        if (!pages_.empty()) {
            const size_t next = std::min<size_t>(targetIdx, pages_.size() - 1);
            if (next != pageIndex_) {
                std::vector<uint8_t>().swap(backdropRgb_);
                backdropW_ = backdropH_ = 0;
            }
            pageIndex_ = next;
            syncPaperGeometry();
        }
        redrawAll(RefreshMode::Quality);
    }

    void doPageDelete(uint16_t targetIdx) {
        clearSelection(false);
        if (client_ && client_->connected()) {
            client_->enqueue(wire::encodePageDelete(targetIdx));
            if (overviewOpen_) {
                const size_t cap = overviewGridCap();
                client_->enqueue(wire::encodeReqOverview(
                    static_cast<uint16_t>(overviewOffset_), static_cast<uint16_t>(cap)));
            }
            return;
        }
        if (pages_.size() <= 1) {
            pages_[0].strokes.clear();
            pages_[0].undoStack.clear();
            pages_[0].redoStack.clear();
            pages_[0].aspect = 0.0f;
            pageIndex_ = 0;
        } else {
            const size_t idx = (targetIdx == 0xFFFF)
                                   ? pageIndex_
                                   : std::min<size_t>(targetIdx, pages_.size() - 1);
            pages_.erase(pages_.begin() + static_cast<std::ptrdiff_t>(idx));
            if (pageIndex_ >= pages_.size()) pageIndex_ = pages_.size() - 1;
            else if (idx < pageIndex_) --pageIndex_;
        }
        std::vector<uint8_t>().swap(backdropRgb_);
        backdropW_ = backdropH_ = 0;
        syncPaperGeometry();
        if (overviewOpen_) {
            buildLocalOverview();
            redrawAll(RefreshMode::Quality);
        } else {
            redrawAll(RefreshMode::Quality);
        }
    }

    size_t overviewGridCap() const {
        return landscape_ ? 8u : 9u;
    }

    void openOverview() {
        moreOpen_ = false;
        menuConfirmDelete_ = false;
        clearSelection(false);
        overviewOpen_ = true;
        overviewConfirmDeletePage_ = -1;
        const size_t cap = overviewGridCap();
        overviewOffset_ = (pageIndex_ / cap) * cap;
        syncWetInkTool();
        if (client_ && client_->connected()) {
            redrawToolbar(RefreshMode::FastUi);
            requestOverviewWindow();
        } else {
            buildLocalOverview();
            redrawAll(RefreshMode::Quality);
        }
    }

    void closeOverview(bool redraw) {
        if (!overviewOpen_) return;
        overviewOpen_ = false;
        overviewConfirmDeletePage_ = -1;
        std::vector<OverviewCard>().swap(overviewCards_);
        syncWetInkTool();
        if (redraw) redrawAll(RefreshMode::Quality);
    }

    void requestOverviewWindow() {
        const size_t cap = overviewGridCap();
        if (client_ && client_->connected()) {
            client_->enqueue(wire::encodeReqOverview(
                static_cast<uint16_t>(overviewOffset_), static_cast<uint16_t>(cap)));
        } else {
            buildLocalOverview();
            redrawAll(RefreshMode::Quality);
        }
    }

    void buildLocalOverview() {
        overviewTotal_ = std::max<size_t>(1, pages_.size());
        const size_t cap = overviewGridCap();
        if (overviewOffset_ >= overviewTotal_) {
            overviewOffset_ = ((overviewTotal_ - 1) / cap) * cap;
        }
        const size_t end = std::min(overviewTotal_, overviewOffset_ + cap);
        overviewCards_.clear();
        overviewCards_.reserve(end - overviewOffset_);
        for (size_t i = overviewOffset_; i < end; ++i) {
            OverviewCard c{};
            c.pageIndex = static_cast<uint16_t>(i);
            const auto& lp = pages_[i];
            if (lp.aspect > 0.1f) {
                if (lp.aspect < 0.95f) c.flags |= 0x04;
                else if (lp.aspect > 1.05f) c.flags |= 0x08;
            }
            const size_t maxS = std::min<size_t>(lp.strokes.size(), 200);
            c.strokes.reserve(maxS);
            for (size_t s = 0; s < maxS; ++s) {
                OverviewStroke os{};
                os.tool = lp.strokes[s].tool;
                os.color = lp.strokes[s].color;
                const auto& pts = lp.strokes[s].pts;
                const size_t step = pts.size() > 40 ? std::max<size_t>(1, pts.size() / 40) : 1;
                for (size_t k = 0; k < pts.size(); k += step) {
                    const uint8_t ux = static_cast<uint8_t>(std::clamp(pts[k].nx, 0.0f, 1.0f) * 255.0f + 0.5f);
                    const uint8_t uy = static_cast<uint8_t>(std::clamp(pts[k].ny, 0.0f, 1.0f) * 255.0f + 0.5f);
                    os.pts.emplace_back(ux, uy);
                }
                if (!os.pts.empty()) c.strokes.push_back(std::move(os));
            }
            overviewCards_.push_back(std::move(c));
        }
        layoutOverviewCards();
    }

    void layoutOverviewCards() {
        const Rect cr = canvasRect();
        const int cols = landscape_ ? 4 : 3;
        const int rows = landscape_ ? 2 : 3;
        const int headerH = 88;
        const bool needPager = overviewTotal_ > overviewGridCap();
        const int pagerH = needPager ? 92 : 24;
        const int padX = 36;
        const int gapX = 28;
        const int gapY = 26;

        // Header action buttons
        const int btnH = 56;
        const int btnY = cr.y + (headerH - btnH) / 2;
        overviewCloseBtn_ = {cr.x + cr.w - padX - 156, btnY, 156, btnH};
        overviewNewBtn_ = {overviewCloseBtn_.x - 18 - 172, btnY, 172, btnH};

        // Pager buttons
        if (needPager) {
            const int py = cr.y + cr.h - pagerH + (pagerH - btnH) / 2;
            const int midX = cr.x + cr.w / 2;
            overviewPrevBtn_ = {midX - 280, py, 176, btnH};
            overviewNextBtn_ = {midX + 104, py, 176, btnH};
        } else {
            overviewPrevBtn_ = {};
            overviewNextBtn_ = {};
        }

        const int gridY = cr.y + headerH + 6;
        const int availW = cr.w - 2 * padX - (cols - 1) * gapX;
        const int availH = (cr.y + cr.h) - gridY - pagerH - (rows - 1) * gapY;
        const int cardW = std::max(140, availW / cols);
        const int cardH = std::max(160, availH / rows);
        const int footerH = 56;

        const size_t nCards = std::min(overviewCards_.size(), overviewGridCap());
        for (size_t i = 0; i < nCards; ++i) {
            const int col = static_cast<int>(i) % cols;
            const int row = static_cast<int>(i) / cols;
            const int cx = cr.x + padX + col * (cardW + gapX);
            const int cy = gridY + row * (cardH + gapY);
            auto& c = overviewCards_[i];
            c.cardRect = {cx, cy, cardW, cardH};
            c.previewRect = {cx + 10, cy + 10, cardW - 20, cardH - footerH - 14};
            const bool canDelete = (overviewTotal_ > 1) || !c.strokes.empty() || ((c.flags & 0x01) != 0);
            if (canDelete) {
                const bool armed = (overviewConfirmDeletePage_ == static_cast<int>(c.pageIndex));
                const int delW = armed ? 104 : 50;
                const int delH = 42;
                c.deleteRect = {cx + cardW - delW - 10, cy + cardH - footerH + (footerH - delH) / 2, delW, delH};
            } else {
                c.deleteRect = {};
            }
        }
    }

    void drawOverview() {
        const Rect cr = canvasRect();
        layoutOverviewCards();

        // Soft e-ink gray background so white page cards stand out crisply
        gfx_.fillRect(cr, {235, 236, 240});

        // Header title
        const size_t shownStart = overviewCards_.empty() ? 0 : (overviewOffset_ + 1);
        const size_t shownEnd = overviewOffset_ + overviewCards_.size();
        char hbuf[64];
        if (overviewTotal_ > overviewGridCap() && !overviewCards_.empty()) {
            std::snprintf(hbuf, sizeof(hbuf), "PAGES %zu-%zu OF %zu", shownStart, shownEnd, overviewTotal_);
        } else {
            std::snprintf(hbuf, sizeof(hbuf), "PAGES (%zu)", overviewTotal_);
        }
        gfx_.drawText(cr.x + 36, cr.y + 34, hbuf, 3, {24, 24, 28});

        // Header buttons: [+ NEW] and [CLOSE]
        gfx_.fillRoundRect(overviewNewBtn_, 12, {255, 255, 255});
        gfx_.strokeRoundRect(overviewNewBtn_, 12, {130, 132, 138}, 2);
        {
            const std::string lbl = "+ NEW";
            const int tw = gfx_.measureText(lbl, 2);
            gfx_.drawText(overviewNewBtn_.x + (overviewNewBtn_.w - tw) / 2,
                          overviewNewBtn_.y + (overviewNewBtn_.h - 14) / 2, lbl, 2, {22, 22, 26});
        }
        gfx_.fillRoundRect(overviewCloseBtn_, 12, {24, 24, 28});
        gfx_.strokeRoundRect(overviewCloseBtn_, 12, {24, 24, 28}, 2);
        {
            const std::string lbl = "CLOSE";
            const int tw = gfx_.measureText(lbl, 2);
            gfx_.drawText(overviewCloseBtn_.x + (overviewCloseBtn_.w - tw) / 2,
                          overviewCloseBtn_.y + (overviewCloseBtn_.h - 14) / 2, lbl, 2, {255, 255, 255});
        }

        const RGB accentCol = disp_.hasColorPanel() ? RGB{25, 88, 210} : RGB{20, 20, 24};
        const RGB dangerFill = disp_.hasColorPanel() ? RGB{196, 32, 52} : RGB{22, 22, 26};
        const RGB dangerSoftBg = disp_.hasColorPanel() ? RGB{252, 238, 240} : RGB{240, 240, 244};
        const RGB dangerFg = disp_.hasColorPanel() ? RGB{186, 28, 46} : RGB{36, 36, 40};

        // Draw each thumbnail card
        const size_t drawCount = std::min(overviewCards_.size(), overviewGridCap());
        for (size_t ci = 0; ci < drawCount; ++ci) {
            const auto& c = overviewCards_[ci];
            const bool isCurrent = (c.pageIndex == pageIndex_);
            gfx_.fillRoundRect(c.cardRect, 16, {255, 255, 255});
            gfx_.strokeRoundRect(c.cardRect, 16,
                                 isCurrent ? accentCol : RGB{178, 180, 186},
                                 isCurrent ? 5 : 2);

            const Rect& box = c.previewRect;
            Rect pr = box;
            const float cardAspect = (c.flags & 0x04) ? 0.78f : ((c.flags & 0x08) ? 1.40f : 0.0f);
            if (cardAspect > 0.1f) {
                const float boxA = static_cast<float>(std::max(1, box.w)) / static_cast<float>(std::max(1, box.h));
                if (std::fabs(cardAspect / boxA - 1.0f) > 0.15f) {
                    int fw = box.w, fh = box.h;
                    if (boxA > cardAspect) {
                        fh = box.h;
                        fw = std::clamp(static_cast<int>(fh * cardAspect + 0.5f), 40, box.w);
                    } else {
                        fw = box.w;
                        fh = std::clamp(static_cast<int>(fw / cardAspect + 0.5f), 40, box.h);
                    }
                    pr = {box.x + (box.w - fw) / 2, box.y + (box.h - fh) / 2, fw, fh};
                    gfx_.fillRect(box, {238, 240, 244});
                    gfx_.fillRect(pr, {255, 255, 255});
                    gfx_.strokeRoundRect(pr, 4, {196, 198, 204}, 1);
                }
            }
            // 1. Optional slide / LaTeX composite thumbnail
            if (!c.thumbRgb.empty() && c.thumbW > 0 && c.thumbH > 0) {
                gfx_.blitRgbFit(pr, c.thumbRgb.data(), c.thumbW, c.thumbH);
            }

            // 2. Vector strokes preview (highlighters first, then ink)
            auto drawCardStroke = [&](const OverviewStroke& s) {
                if (s.pts.empty()) return;
                const float sx = static_cast<float>(std::max(1, pr.w - 4)) / 255.0f;
                const float sy = static_cast<float>(std::max(1, pr.h - 4)) / 255.0f;
                const float rad = (s.tool == 1) ? 5.5f : (s.tool == 3 ? 2.6f : 1.7f);
                const RGB inkCol = disp_.hasColorPanel() ? kEinkColors[s.color % 5] : RGB{0, 0, 0};
                if (s.pts.size() == 1) {
                    const int x = pr.x + 2 + static_cast<int>(s.pts[0].first * sx + 0.5f);
                    const int y = pr.y + 2 + static_cast<int>(s.pts[0].second * sy + 0.5f);
                    if (s.tool == 1) gfx_.drawSegmentDarken(x, y, x, y, rad, highlighterTint(s.color));
                    else gfx_.drawSegment(x, y, x, y, rad, inkCol);
                    return;
                }
                for (size_t k = 1; k < s.pts.size(); ++k) {
                    const int x0 = pr.x + 2 + static_cast<int>(s.pts[k - 1].first * sx + 0.5f);
                    const int y0 = pr.y + 2 + static_cast<int>(s.pts[k - 1].second * sy + 0.5f);
                    const int x1 = pr.x + 2 + static_cast<int>(s.pts[k].first * sx + 0.5f);
                    const int y1 = pr.y + 2 + static_cast<int>(s.pts[k].second * sy + 0.5f);
                    if (s.tool == 1) gfx_.drawSegmentDarken(x0, y0, x1, y1, rad, highlighterTint(s.color));
                    else gfx_.drawSegment(x0, y0, x1, y1, rad, inkCol);
                }
            };
            for (const auto& s : c.strokes) {
                if (s.tool == 1) drawCardStroke(s);
            }
            for (const auto& s : c.strokes) {
                if (s.tool != 1) drawCardStroke(s);
            }

            if (c.strokes.empty() && c.thumbRgb.empty()) {
                const std::string blank = "BLANK";
                const int bw = gfx_.measureText(blank, 2);
                gfx_.drawText(pr.x + (pr.w - bw) / 2, pr.y + (pr.h - 14) / 2, blank, 2, {182, 184, 190});
            }

            // Footer divider
            const int footY = c.cardRect.y + c.cardRect.h - 56;
            gfx_.fillRect({c.cardRect.x + 8, footY, c.cardRect.w - 16, 2}, {224, 226, 232});

            // Page number badge
            char nbuf[16];
            std::snprintf(nbuf, sizeof(nbuf), "%u", static_cast<unsigned>(c.pageIndex + 1));
            const std::string ntxt = nbuf;
            const int ntw = gfx_.measureText(ntxt, 2);
            const int badgeW = std::max(44, ntw + 20);
            Rect badgeR{c.cardRect.x + 12, footY + 9, badgeW, 38};
            gfx_.fillRoundRect(badgeR, 10, isCurrent ? accentCol : RGB{238, 239, 243});
            gfx_.drawText(badgeR.x + (badgeR.w - ntw) / 2, badgeR.y + (badgeR.h - 14) / 2,
                          ntxt, 2, isCurrent ? RGB{255, 255, 255} : RGB{28, 28, 32});

            // Optional bookmark / slide / pin tag
            std::string tag = c.label;
            if (tag.empty()) {
                if ((c.flags & 0x02) != 0) tag = "PINNED";
                else if ((c.flags & 0x01) != 0) tag = "SLIDE";
            }
            if (!tag.empty()) {
                const int tagX = badgeR.x + badgeR.w + 10;
                const int rightEdge = c.deleteRect.empty() ? (c.cardRect.x + c.cardRect.w - 12)
                                                           : (c.deleteRect.x - 8);
                const int maxTagW = rightEdge - tagX;
                if (maxTagW >= 24) {
                    std::string fit = tag;
                    while (!fit.empty() && gfx_.measureText(fit, 2) > maxTagW) fit.pop_back();
                    if (!fit.empty()) {
                        gfx_.drawText(tagX, footY + 21, fit, 2, {92, 94, 102});
                    }
                }
            }

            // Per-card Delete button ([X] or armed [DEL?])
            if (!c.deleteRect.empty()) {
                const bool armed = (overviewConfirmDeletePage_ == static_cast<int>(c.pageIndex));
                if (armed) {
                    gfx_.fillRoundRect(c.deleteRect, 10, dangerFill);
                    const std::string dlbl = "DEL?";
                    const int dw = gfx_.measureText(dlbl, 2);
                    gfx_.drawText(c.deleteRect.x + (c.deleteRect.w - dw) / 2,
                                  c.deleteRect.y + (c.deleteRect.h - 14) / 2,
                                  dlbl, 2, {255, 255, 255});
                } else {
                    gfx_.fillRoundRect(c.deleteRect, 10, dangerSoftBg);
                    gfx_.strokeRoundRect(c.deleteRect, 10,
                                         disp_.hasColorPanel() ? RGB{220, 145, 152} : RGB{175, 175, 180}, 2);
                    gfx_.drawIcon(c.deleteRect, IconKind::Close, dangerFg, dangerSoftBg);
                }
            }
        }

        // Bottom pager bar if there are more pages than fit on one grid screen
        if (!overviewPrevBtn_.empty()) {
            const size_t cap = overviewGridCap();
            const bool hasPrev = overviewOffset_ > 0;
            const bool hasNext = (overviewOffset_ + cap) < overviewTotal_;
            const size_t curGrid = overviewOffset_ / cap + 1;
            const size_t totalGrids = (overviewTotal_ + cap - 1) / cap;

            auto drawPagerBtn = [&](const Rect& r, const char* lbl, bool enabled) {
                const RGB bg = enabled ? RGB{255, 255, 255} : RGB{226, 227, 232};
                const RGB fg = enabled ? RGB{24, 24, 28} : RGB{148, 150, 156};
                gfx_.fillRoundRect(r, 12, bg);
                gfx_.strokeRoundRect(r, 12, enabled ? RGB{132, 134, 140} : RGB{198, 200, 206}, 2);
                const int tw = gfx_.measureText(lbl, 2);
                gfx_.drawText(r.x + (r.w - tw) / 2, r.y + (r.h - 14) / 2, lbl, 2, fg);
            };
            drawPagerBtn(overviewPrevBtn_, "< PREV", hasPrev);
            drawPagerBtn(overviewNextBtn_, "NEXT >", hasNext);

            char gbuf[32];
            std::snprintf(gbuf, sizeof(gbuf), "%zu / %zu", curGrid, totalGrids);
            const std::string gtxt = gbuf;
            const int gw = gfx_.measureText(gtxt, 2);
            gfx_.drawText(cr.x + cr.w / 2 - gw / 2, overviewPrevBtn_.y + (overviewPrevBtn_.h - 14) / 2,
                          gtxt, 2, {58, 60, 68});
        }
    }

    void handleOverviewTap(int x, int y) {
        if (overviewCloseBtn_.contains(x, y)) {
            closeOverview(true);
            return;
        }
        if (overviewNewBtn_.contains(x, y)) {
            closeOverview(false);
            doPageNew(true);
            return;
        }
        const size_t cap = overviewGridCap();
        if (!overviewPrevBtn_.empty() && overviewPrevBtn_.contains(x, y)) {
            if (overviewOffset_ > 0) {
                overviewOffset_ = (overviewOffset_ > cap) ? (overviewOffset_ - cap) : 0;
                overviewConfirmDeletePage_ = -1;
                requestOverviewWindow();
            }
            return;
        }
        if (!overviewNextBtn_.empty() && overviewNextBtn_.contains(x, y)) {
            if (overviewOffset_ + cap < overviewTotal_) {
                overviewOffset_ += cap;
                overviewConfirmDeletePage_ = -1;
                requestOverviewWindow();
            }
            return;
        }
        for (const auto& c : overviewCards_) {
            if (!c.deleteRect.empty() && c.deleteRect.contains(x, y)) {
                const bool isEmpty = c.strokes.empty() && ((c.flags & 0x01) == 0);
                if (isEmpty || overviewConfirmDeletePage_ == static_cast<int>(c.pageIndex)) {
                    overviewConfirmDeletePage_ = -1;
                    doPageDelete(c.pageIndex);
                } else {
                    overviewConfirmDeletePage_ = static_cast<int>(c.pageIndex);
                    redrawCanvas(RefreshMode::FastUi);
                }
                return;
            }
            if (c.cardRect.contains(x, y)) {
                const uint16_t target = c.pageIndex;
                closeOverview(false);
                doPageGoto(target);
                return;
            }
        }
        // Tapping blank space disarms any pending delete confirmation
        if (overviewConfirmDeletePage_ >= 0) {
            overviewConfirmDeletePage_ = -1;
            redrawCanvas(RefreshMode::FastUi);
        }
    }

    void applySyncOverview(const std::vector<uint8_t>& buf) {
        if (!overviewOpen_ || buf.size() < 8) return;
        auto readU16 = [&](size_t pos) -> uint16_t {
            return static_cast<uint16_t>(buf[pos]) | (static_cast<uint16_t>(buf[pos + 1]) << 8);
        };
        auto readU32 = [&](size_t pos) -> uint32_t {
            return static_cast<uint32_t>(buf[pos]) |
                   (static_cast<uint32_t>(buf[pos + 1]) << 8) |
                   (static_cast<uint32_t>(buf[pos + 2]) << 16) |
                   (static_cast<uint32_t>(buf[pos + 3]) << 24);
        };
        const uint16_t totalPages = std::max<uint16_t>(1, readU16(0));
        const uint16_t curIdx = readU16(2);
        const uint16_t offset = readU16(4);
        const uint16_t cardCount = readU16(6);

        std::vector<OverviewCard> parsed;
        parsed.reserve(std::min<uint16_t>(cardCount, 16));
        size_t off = 8;
        for (uint16_t ci = 0; ci < cardCount; ++ci) {
            if (off + 6 > buf.size()) break;
            OverviewCard c{};
            c.pageIndex = readU16(off);
            c.flags = buf[off + 2];
            const uint8_t labelLen = buf[off + 3];
            const uint16_t strokeCnt = readU16(off + 4);
            off += 6;
            if (labelLen > buf.size() - off) break;
            if (labelLen > 0) {
                c.label.assign(reinterpret_cast<const char*>(buf.data() + off), labelLen);
                off += labelLen;
            }
            c.strokes.reserve(std::min<uint16_t>(strokeCnt, 200));
            for (uint16_t si = 0; si < strokeCnt; ++si) {
                if (4 > buf.size() - off) break;
                OverviewStroke os{};
                os.tool = buf[off];
                os.color = std::min<uint8_t>(4, buf[off + 1]);
                const uint16_t ptCnt = readU16(off + 2);
                off += 4;
                if (static_cast<size_t>(ptCnt) * 2 > buf.size() - off) {
                    off = buf.size();
                    break;
                }
                os.pts.reserve(ptCnt);
                for (uint16_t pi = 0; pi < ptCnt; ++pi) {
                    os.pts.emplace_back(buf[off], buf[off + 1]);
                    off += 2;
                }
                if (!os.pts.empty()) c.strokes.push_back(std::move(os));
            }
            if (9 > buf.size() - off) break;
            const uint16_t tw = readU16(off);
            const uint16_t th = readU16(off + 2);
            const uint8_t tch = buf[off + 4];
            const uint32_t tzlen = readU32(off + 5);
            off += 9;
            if (static_cast<size_t>(tzlen) > buf.size() - off) break;
            if (tzlen > 0 && tw > 0 && th > 0 && tw <= 512 && th <= 512 && (tch == 1 || tch == 3)) {
                const size_t rawLen = static_cast<size_t>(tw) * th * tch;
                std::vector<uint8_t> raw(rawLen);
                uLongf destLen = static_cast<uLongf>(rawLen);
                if (::uncompress(raw.data(), &destLen, buf.data() + off, static_cast<uLong>(tzlen)) == Z_OK &&
                    destLen == rawLen) {
                    if (tch == 3) {
                        c.thumbRgb = std::move(raw);
                    } else {
                        c.thumbRgb.resize(static_cast<size_t>(tw) * th * 3);
                        for (size_t k = 0; k < static_cast<size_t>(tw) * th; ++k) {
                            const uint8_t g = raw[k];
                            c.thumbRgb[k * 3 + 0] = g;
                            c.thumbRgb[k * 3 + 1] = g;
                            c.thumbRgb[k * 3 + 2] = g;
                        }
                    }
                    c.thumbW = tw;
                    c.thumbH = th;
                }
            }
            off += tzlen;
            parsed.push_back(std::move(c));
        }

        const size_t safeTotal = std::max<size_t>(1, std::min<size_t>(totalPages, 2000));
        pages_.resize(safeTotal);
        pageIndex_ = std::min<size_t>(curIdx, safeTotal - 1);
        overviewTotal_ = safeTotal;
        overviewOffset_ = offset;
        overviewCards_ = std::move(parsed);
        redrawAll(RefreshMode::Quality);
    }

    bool handleUiTap(int x, int y, int64_t nowMs) {
        // Debounce rapid duplicate taps (e.g., bouncy finger contact or overlapping evdev/X11)
        if (nowMs - lastUiTapMs_ < 180) return true;

        if (moreOpen_) {
            lastUiTapMs_ = nowMs;
            if (moreMenuRect_.contains(x, y)) {
                for (const auto& mb : menuButtons_) {
                    if (!mb.rect.contains(x, y)) continue;
                    if (mb.action == BtnAction::MenuDeletePage) {
                        const bool isEmpty = page().strokes.empty() && backdropRgb_.empty();
                        if (isEmpty || menuConfirmDelete_) {
                            moreOpen_ = false;
                            menuConfirmDelete_ = false;
                            syncWetInkTool();
                            doPageDelete(0xFFFF);
                        } else {
                            menuConfirmDelete_ = true;
                            drawMoreMenu();
                            disp_.present(gfx_, moreMenuRect_, RefreshMode::FastUi);
                        }
                        return true;
                    }
                    moreOpen_ = false;
                    menuConfirmDelete_ = false;
                    syncWetInkTool();
                    switch (mb.action) {
                        case BtnAction::MenuBarTop:
                            setToolbarEdge(ToolbarEdge::Top);
                            redrawAll(RefreshMode::Quality);
                            return true;
                        case BtnAction::MenuBarBottom:
                            setToolbarEdge(ToolbarEdge::Bottom);
                            redrawAll(RefreshMode::Quality);
                            return true;
                        case BtnAction::MenuBarLeft:
                            setToolbarEdge(ToolbarEdge::Left);
                            redrawAll(RefreshMode::Quality);
                            return true;
                        case BtnAction::MenuBarRight:
                            setToolbarEdge(ToolbarEdge::Right);
                            redrawAll(RefreshMode::Quality);
                            return true;
                        case BtnAction::MenuRotate: {
                            const bool targetLandscape = !landscape_;
                            orientationLockedByUs_ = true;
                            resetTransientPenState();
                            pendingRotateAtMs_ = nowMs;
                            fastRotPollUntilMs_ = nowMs + 1500;
                            disp_.setOrientation(targetLandscape);
                            setWinmgrOrientationLock(targetLandscape ? "R" : "U", true);
                            // Wait for ConfigureNotify (with 850 ms fallback) so we never
                            // deadlock winmgr or refresh stale pre-rotation FBInk bounds.
                            return true;
                        }
                        case BtnAction::MenuLeftHand:
                            leftHanded_ = !leftHanded_;
                            savePrefs();
                            layoutToolbar();
                            redrawAll(RefreshMode::Quality);
                            return true;
                        case BtnAction::MenuHideBar:
                            toolbarHidden_ = true;
                            lastClockStr_ = formatClockHHMM();
                            redrawAll(RefreshMode::Quality);
                            return true;
                        case BtnAction::MenuToggleSnap:
                            snapEnabled_ = !snapEnabled_;
                            redrawAll(RefreshMode::FastUi);
                            return true;
                        case BtnAction::MenuFullRefresh:
                            redrawAll(RefreshMode::Full);
                            return true;
                        default:
                            break;
                    }
                }
                return true;
            }
            // Tap directly on CloseApp (X) exits immediately even while More menu is open
            if (hitCloseBtn(x, y)) {
                moreOpen_ = false;
                menuConfirmDelete_ = false;
                quitRequested_ = true;
                return true;
            }
            // Tap outside popover closes it cleanly
            moreOpen_ = false;
            menuConfirmDelete_ = false;
            syncWetInkTool();
            redrawAll(RefreshMode::FastUi);
            return toolbarRect().contains(x, y);
        }

        if (overviewOpen_) {
            lastUiTapMs_ = nowMs;
            if (!toolbarHidden_ && toolbarRect().contains(x, y)) {
                handleToolbarTap(x, y);
            } else {
                handleOverviewTap(x, y);
            }
            return true;
        }

        if (!selectedIdx_.empty() && !lassoBarRect_.empty() && lassoBarRect_.contains(x, y)) {
            lastUiTapMs_ = nowMs;
            return handleLassoBarTap(x, y);
        }

        if (toolbarHidden_) {
            if (collapsedPillRect_.contains(x, y)) {
                lastUiTapMs_ = nowMs;
                toolbarHidden_ = false;
                redrawAll(RefreshMode::FastUi);
                return true;
            }
            return false;
        }

        if (!toolbarRect().contains(x, y)) return false;
        if (handleToolbarTap(x, y)) {
            lastUiTapMs_ = nowMs;
            return true;
        }
        return false;
    }

    Rect expandedBtnRect(const ToolbarBtn& b) const {
        const Rect tr = toolbarRect();
        if (!toolbarIsVertical()) {
            if (b.action == BtnAction::CloseApp) {
                if (!leftHanded_) {
                    const int lx = std::max(0, b.rect.x - 8);
                    return {lx, tr.y, disp_.width() - lx, tr.h};
                }
                return {0, tr.y, b.rect.x + b.rect.w + 8, tr.h};
            }
            return {b.rect.x - 3, tr.y, b.rect.w + 6, tr.h};
        }
        if (b.action == BtnAction::CloseApp) {
            if (!leftHanded_) {
                const int ty = std::max(0, b.rect.y - 8);
                return {tr.x, ty, tr.w, disp_.height() - ty};
            }
            return {tr.x, 0, tr.w, b.rect.y + b.rect.h + 8};
        }
        return {tr.x, b.rect.y - 3, tr.w, b.rect.h + 6};
    }

    bool hitCloseBtn(int x, int y) const {
        for (const auto& b : buttons_) {
            if (b.action == BtnAction::CloseApp && expandedBtnRect(b).contains(x, y)) return true;
        }
        return false;
    }

    bool handleToolbarTap(int x, int y) {
        const ToolbarBtn* hit = nullptr;
        for (const auto& b : buttons_) {
            if (b.rect.contains(x, y)) {
                hit = &b;
                break;
            }
        }
        if (!hit) {
            for (const auto& b : buttons_) {
                if (expandedBtnRect(b).contains(x, y)) {
                    hit = &b;
                    break;
                }
            }
        }
        if (!hit) return false;
        const auto& b = *hit;
        {
            if (b.action == BtnAction::PageOverview) {
                if (overviewOpen_) closeOverview(true);
                else openOverview();
                return true;
            }
            const bool wasOverview = overviewOpen_;
            if (wasOverview && b.action != BtnAction::CloseApp) {
                closeOverview(false);
            }
            switch (b.action) {
                case BtnAction::ToolPen: selectTool(0); break;
                case BtnAction::ToolHighlighter: selectTool(1); break;
                case BtnAction::ToolEraser: selectTool(2); break;
                case BtnAction::ToolMarker: selectTool(3); break;
                case BtnAction::ToolPencil: selectTool(4); break;
                case BtnAction::ToolLasso: selectTool(5); break;
                case BtnAction::ToolLaser: selectTool(6); break;
                case BtnAction::Color0:
                case BtnAction::Color1:
                case BtnAction::Color2:
                case BtnAction::Color3:
                case BtnAction::Color4:
                    if (tool_ == 2 || tool_ == 5 || tool_ == 6) selectTool(0);
                    color_ = static_cast<uint8_t>(static_cast<int>(b.action) - static_cast<int>(BtnAction::Color0));
                    saveToolMemory();
                    break;
                case BtnAction::CycleWidth:
                    widthIdx_ = (widthIdx_ + 1) % 3;
                    width_ = kWidthPresets[widthIdx_];
                    saveToolMemory();
                    break;
                case BtnAction::CycleTemplate:
                    templateId_ = (templateId_ + 1) % 4;
                    client_->enqueue(wire::encodeSetTemplate(templateId_));
                    redrawAll(RefreshMode::Quality);
                    return true;
                case BtnAction::Undo: doUndo(true); if (wasOverview) redrawAll(RefreshMode::Quality); return true;
                case BtnAction::Redo: doRedo(true); if (wasOverview) redrawAll(RefreshMode::Quality); return true;
                case BtnAction::Clear: doClear(true); if (wasOverview) redrawAll(RefreshMode::Quality); return true;
                case BtnAction::PagePrev: doPagePrev(true); if (wasOverview && pageIndex_ == 0) redrawAll(RefreshMode::Quality); return true;
                case BtnAction::PageNext: doPageNext(true); return true;
                case BtnAction::PageNew: doPageNew(true); return true;
                case BtnAction::MoreMenu:
                    moreOpen_ = !moreOpen_;
                    menuConfirmDelete_ = false;
                    lastClockStr_ = formatClockHHMM();
                    syncWetInkTool();
                    redrawAll(RefreshMode::FastUi);
                    return true;
                case BtnAction::CloseApp: quitRequested_ = true; return true;
                default: return false;
            }
            syncWetInkTool();
            if (tool_ != 5) {
                client_->enqueue(wire::encodeSetTool(tool_, color_, width_));
            }
            if (wasOverview) {
                redrawAll(RefreshMode::Quality);
            } else {
                redrawToolbar(RefreshMode::FastUi);
            }
            return true;
        }
    }

    void applySyncPage(const std::vector<uint8_t>& buf) {
        if (buf.size() < 10) return;
        auto readU16 = [&](size_t pos) -> uint16_t {
            return static_cast<uint16_t>(buf[pos]) | (static_cast<uint16_t>(buf[pos + 1]) << 8);
        };
        const uint16_t pageIdx = readU16(0);
        const uint16_t pageCnt = std::max<uint16_t>(1, readU16(2));
        const uint8_t tpl = buf[4] % 4;
        const uint8_t tool = buf[5];
        const uint8_t color = std::min<uint8_t>(4, buf[6]);
        const float width = std::clamp(buf[7] / 10.0f, 0.8f, 24.0f);
        const uint16_t strokeCount = readU16(8);

        std::vector<LocalStroke> hydrated;
        hydrated.reserve(strokeCount);
        size_t off = 10;
        for (uint16_t i = 0; i < strokeCount; ++i) {
            if (off + 5 > buf.size()) break;
            LocalStroke s{};
            s.tool = buf[off];
            s.color = std::min<uint8_t>(4, buf[off + 1]);
            s.width = std::clamp(buf[off + 2] / 10.0f, 0.8f, 24.0f);
            const uint16_t ptCount = readU16(off + 3);
            off += 5;
            if (off + static_cast<size_t>(ptCount) * 6 > buf.size()) break;
            s.pts.reserve(ptCount);
            for (uint16_t j = 0; j < ptCount; ++j) {
                const float nx = readU16(off) / 65535.0f;
                const float ny = readU16(off + 2) / 65535.0f;
                const float np = readU16(off + 4) / 65535.0f;
                s.pts.push_back({nx, ny, np});
                off += 6;
            }
            s.recomputeBBox();
            hydrated.push_back(std::move(s));
        }

        // Optional backward-compatible footer carrying per-page aspect and causal ack_pen_ms
        float syncedAspect = 0.0f;
        bool hasAspectFooter = false;
        bool hasAckPenMs = false;
        uint64_t ackPenMs = 0;
        if (off + 4 <= buf.size() && buf[off] == 0xA5) {
            const uint8_t fflags = buf[off + 1];
            if ((fflags & 0x01) != 0) {
                hasAspectFooter = true;
                const uint16_t a1000 = readU16(off + 2);
                if (a1000 >= 350 && a1000 <= 3000) {
                    syncedAspect = static_cast<float>(a1000) / 1000.0f;
                }
            }
            if ((fflags & 0x02) != 0 && off + 12 <= buf.size()) {
                hasAckPenMs = true;
                for (int k = 0; k < 8; ++k) {
                    ackPenMs |= static_cast<uint64_t>(buf[off + 4 + k]) << (k * 8);
                }
            }
        }

        const size_t safeCount = std::max<size_t>(1, std::min<size_t>(pageCnt, 2000));
        const size_t prevIdx = pageIndex_;
        const size_t nextIdx = std::min<size_t>(pageIdx, safeCount - 1);
        const bool samePage = (prevIdx == nextIdx && prevIdx < pages_.size());

        // Preserve any locally completed strokes whose PenUp timestamp is newer than what
        // the server had processed when it packed this SYNC_PAGE (eliminates strokes vanishing
        // from Kindle while remaining on the computer during reconnects or pipelined commands!).
        if (samePage && hasAckPenMs) {
            for (auto& ls : pages_[prevIdx].strokes) {
                if (ls.createdMs > 0 && static_cast<uint64_t>(ls.createdMs) > ackPenMs) {
                    hydrated.push_back(std::move(ls));
                }
            }
        }

        if (prevIdx < pages_.size() && prevIdx != nextIdx) {
            // Release off-screen page strokes immediately so Kindle RAM stays O(1 page)
            // even across 200+ page semester files (server re-hydrates on page switch).
            std::vector<LocalStroke>().swap(pages_[prevIdx].strokes);
            std::vector<UndoEntry>().swap(pages_[prevIdx].undoStack);
            std::vector<UndoEntry>().swap(pages_[prevIdx].redoStack);
            // Clear stale slide backdrop from previous page so it doesn't flash before SYNC_BACKDROP
            std::vector<uint8_t>().swap(backdropRgb_);
            backdropW_ = backdropH_ = 0;
        }
        pages_.resize(safeCount);
        pageIndex_ = nextIdx;
        pages_[pageIndex_].strokes = std::move(hydrated);
        if (hasAspectFooter) {
            pages_[pageIndex_].aspect = syncedAspect;
        } else if (pages_[pageIndex_].strokes.empty()) {
            pages_[pageIndex_].aspect = 0.0f;
        }
        pages_[pageIndex_].undoStack.clear();
        pages_[pageIndex_].redoStack.clear();

        const bool keepActiveStroke = samePage && penTouching_ && !activeStroke_.pts.empty();
        if (!keepActiveStroke) {
            activeStroke_ = {};
            activeStrokeDirty_ = {};
        }
        clearSelection(false);

        templateId_ = tpl;
        if (tool_ != 5) {
            tool_ = tool;
            color_ = color;
            width_ = width;
            widthIdx_ = (width_ < 2.3f) ? 0 : (width_ < 3.6f ? 1 : 2);
            saveToolMemory();
        }
        syncPaperGeometry();
        syncWetInkTool();
        if (overviewOpen_) {
            redrawToolbar(RefreshMode::FastUi);
        } else if (keepActiveStroke) {
            drawToolbar();
            redrawCanvasWithActive(RefreshMode::Quality);
            disp_.present(gfx_, toolbarRect(), RefreshMode::FastUi);
        } else {
            redrawAll(RefreshMode::Quality);
        }
    }

    void applySyncBackdrop(const std::vector<uint8_t>& buf) {
        if (buf.size() < 5) {
            const bool had = !backdropRgb_.empty();
            std::vector<uint8_t>().swap(backdropRgb_);
            backdropW_ = backdropH_ = 0;
            if (had && !overviewOpen_) redrawCanvas(RefreshMode::Quality);
            return;
        }
        const uint16_t bw = static_cast<uint16_t>(buf[0]) | (static_cast<uint16_t>(buf[1]) << 8);
        const uint16_t bh = static_cast<uint16_t>(buf[2]) | (static_cast<uint16_t>(buf[3]) << 8);
        const uint8_t ch = buf[4];
        if (bw == 0 || bh == 0 || bw > 2048 || bh > 2048 || (ch != 1 && ch != 3)) return;

        const size_t rawLen = static_cast<size_t>(bw) * bh * ch;
        std::vector<uint8_t> raw(rawLen);
        uLongf destLen = static_cast<uLongf>(rawLen);
        if (::uncompress(raw.data(), &destLen, buf.data() + 5, static_cast<uLong>(buf.size() - 5)) != Z_OK ||
            destLen != rawLen) {
            return;
        }

        if (ch == 3) {
            backdropRgb_ = std::move(raw);
        } else {
            backdropRgb_.resize(static_cast<size_t>(bw) * bh * 3);
            for (size_t i = 0; i < static_cast<size_t>(bw) * bh; ++i) {
                const uint8_t g = raw[i];
                backdropRgb_[i * 3 + 0] = g;
                backdropRgb_[i * 3 + 1] = g;
                backdropRgb_[i * 3 + 2] = g;
            }
        }
        backdropW_ = bw;
        backdropH_ = bh;
        if (!overviewOpen_) redrawCanvas(RefreshMode::Quality);
    }

    void handleServerCmd(const InboundCmd& cmd) {
        switch (static_cast<MsgType>(cmd.type)) {
            case MsgType::SetTool:
                if (cmd.a != 5 && !selectedIdx_.empty()) clearSelection(true);
                tool_ = cmd.a;
                color_ = std::min<uint8_t>(4, cmd.b);
                width_ = std::clamp(cmd.c / 10.0f, 0.8f, 24.0f);
                widthIdx_ = (width_ < 2.3f) ? 0 : (width_ < 3.6f ? 1 : 2);
                saveToolMemory();
                syncWetInkTool();
                redrawToolbar(RefreshMode::FastUi);
                break;
            case MsgType::SetTemplate:
                templateId_ = cmd.a % 4;
                if (overviewOpen_) redrawToolbar(RefreshMode::FastUi);
                else redrawAll(RefreshMode::Quality);
                break;
            case MsgType::SyncPage:
                applySyncPage(cmd.payload);
                break;
            case MsgType::SyncBackdrop:
                applySyncBackdrop(cmd.payload);
                break;
            case MsgType::SyncOverview:
                applySyncOverview(cmd.payload);
                break;
            case MsgType::CtrlUndo: doUndo(false); break;
            case MsgType::CtrlRedo: doRedo(false); break;
            case MsgType::CtrlClear: doClear(false); break;
            case MsgType::CtrlPagePrev: doPagePrev(false); break;
            case MsgType::CtrlPageNext: doPageNext(false); break;
            case MsgType::CtrlPageNew: doPageNew(false); break;
            default: break;
        }
    }

    void eraseLocalAt(float nx, float ny) {
        auto& strokes = page().strokes;
        size_t firstHit = strokes.size();
        for (size_t i = 0; i < strokes.size(); ++i) {
            if (strokeHitTest(strokes[i], nx, ny, 0.018f)) {
                firstHit = i;
                break;
            }
        }
        if (firstHit == strokes.size()) return;  // zero allocations/copies on miss!

        if (!eraseMutated_) {
            eraseBefore_ = strokes;
            eraseMutated_ = true;
        }
        size_t writeIdx = firstHit;
        for (size_t i = firstHit + 1; i < strokes.size(); ++i) {
            if (!strokeHitTest(strokes[i], nx, ny, 0.018f)) {
                strokes[writeIdx++] = std::move(strokes[i]);
            }
        }
        strokes.resize(writeIdx);

        const int64_t now = steadyMs();
        if (now - lastEraseRedrawMs_ >= 55) {
            pendingEraseRedraw_ = false;
            lastEraseRedrawMs_ = now;
            redrawCanvas(RefreshMode::FastUi);
        } else {
            pendingEraseRedraw_ = true;
        }
    }

    void handleLassoPen(const PenEvent& e, float nx, float ny) {
        const Rect pr = paperRect();
        const int cw = std::max(1, pr.w);
        const int ch = std::max(1, pr.h);
        const RGB boxCol = disp_.hasColorPanel() ? RGB{25, 88, 210} : RGB{30, 30, 30};

        if (e.type == PenEvent::Type::Down) {
            penTouching_ = true;
            if (!selectedIdx_.empty() && !lassoBarRect_.empty() && lassoBarRect_.contains(e.pos.x, e.pos.y)) {
                lassoOnBar_ = true;
                handleLassoBarTap(e.pos.x, e.pos.y);
            } else if (!selectedIdx_.empty() && selectionRect_.contains(e.pos.x, e.pos.y)) {
                lassoDragging_ = true;
                lassoDragStart_ = lassoDragCur_ = e.pos;
                lastLassoRedrawMs_ = steadyMs();
            } else {
                clearSelection(true);
                lassoPoly_.push_back({nx, ny, 0.5f});
                lassoLastPt_ = e.pos;
                lassoDashToggle_ = false;
            }
        } else if (e.type == PenEvent::Type::Move) {
            if (lassoOnBar_) return;
            if (lassoDragging_) {
                lassoDragCur_ = e.pos;
                const int64_t now = steadyMs();
                if (now - lastLassoRedrawMs_ >= 65) {
                    lastLassoRedrawMs_ = now;
                    redrawCanvas(RefreshMode::FastUi);
                }
            } else if (!lassoPoly_.empty()) {
                const float d = std::hypot(static_cast<float>(e.pos.x - lassoLastPt_.x),
                                           static_cast<float>(e.pos.y - lassoLastPt_.y));
                if (d >= 10.0f) {
                    lassoPoly_.push_back({nx, ny, 0.5f});
                    lassoDashToggle_ = !lassoDashToggle_;
                    if (lassoDashToggle_) {
                        Rect seg = gfx_.drawSegment(lassoLastPt_.x, lassoLastPt_.y, e.pos.x, e.pos.y, 1.8f, boxCol);
                        pendingInkDirty_.unite(seg);
                    }
                    lassoLastPt_ = e.pos;
                }
            }
        } else if (e.type == PenEvent::Type::Up || e.type == PenEvent::Type::Leave) {
            penTouching_ = false;
            if (lassoOnBar_) {
                lassoOnBar_ = false;
                return;
            }
            if (lassoDragging_) {
                lassoDragging_ = false;
                const float dx = cw > 1 ? static_cast<float>(lassoDragCur_.x - lassoDragStart_.x) / (cw - 1) : 0.0f;
                const float dy = ch > 1 ? static_cast<float>(lassoDragCur_.y - lassoDragStart_.y) / (ch - 1) : 0.0f;
                if (std::fabs(dx) > 0.002f || std::fabs(dy) > 0.002f) {
                    pushUndoReplace(page().strokes);
                    for (uint16_t idx : selectedIdx_) {
                        if (idx >= page().strokes.size()) continue;
                        for (auto& pt : page().strokes[idx].pts) {
                            pt.nx = std::clamp(pt.nx + dx, 0.0f, 1.0f);
                            pt.ny = std::clamp(pt.ny + dy, 0.0f, 1.0f);
                        }
                        page().strokes[idx].recomputeBBox();
                    }
                    recomputeSelectionRect();
                    client_->enqueue(wire::encodeMoveStrokes(dx, dy, selectedIdx_));
                }
                redrawCanvas(RefreshMode::Quality);
            } else if (!lassoPoly_.empty()) {
                selectedIdx_.clear();
                if (lassoPoly_.size() >= 3) {
                    for (size_t i = 0; i < page().strokes.size(); ++i) {
                        const auto& s = page().strokes[i];
                        if (s.pts.empty()) continue;
                        size_t hits = 0;
                        for (const auto& pt : s.pts) {
                            if (pointInPolygon(pt.nx, pt.ny, lassoPoly_)) ++hits;
                        }
                        if ((s.pts.size() <= 2 && hits >= 1) || (hits * 2 >= s.pts.size())) {
                            selectedIdx_.push_back(static_cast<uint16_t>(i));
                        }
                    }
                }
                lassoPoly_.clear();
                recomputeSelectionRect();
                redrawCanvas(RefreshMode::Quality);
            }
        }
    }

    void handlePenEvent(const PenEvent& e) {
        const Rect pr = paperRect();
        const int cw = std::max(1, pr.w);
        const int ch = std::max(1, pr.h);

        if (e.type == PenEvent::Type::DoubleClick) {
            if (opts_.doubleClickUndo) doUndo(true);
            return;
        }

        // Track proximity, rubber-end, and side-button state
        if (e.type == PenEvent::Type::Down || e.type == PenEvent::Type::Move || e.type == PenEvent::Type::Up) {
            lastPenTouchMs_ = e.t_ms;
        }
        if (e.type == PenEvent::Type::Near || e.type == PenEvent::Type::Down || e.type == PenEvent::Type::Move) {
            penInRange_ = true;
            if (e.eraser != penEraserNear_ || e.button != penButtonNear_) {
                penEraserNear_ = e.eraser;
                penButtonNear_ = e.button;
                syncWetInkTool();
            }
        } else if (e.type == PenEvent::Type::Leave) {
            penInRange_ = false;
            penTouching_ = false;
            if (penEraserNear_ || penButtonNear_) {
                penEraserNear_ = false;
                penButtonNear_ = false;
                syncWetInkTool();
            }
        }

        // Tap on toolbar / collapsed pill / open `...` popover / Page Overview with stylus.
        // Never intercept Move/Up/Leave of an active canvas stroke/erase/lasso that drifted into
        // the toolbar band (otherwise PenUp gets swallowed, leaking MTK stylus mode & localErasing_!).
        const bool inUiZone = moreOpen_ || overviewOpen_ || toolbarRect().contains(e.pos.x, e.pos.y);
        const bool activeCanvasOp = penTouching_ && !penOnToolbar_ && !penOutsidePaper_;
        if (penOnToolbar_ || (inUiZone && !activeCanvasOp)) {
            if (e.type == PenEvent::Type::Down) {
                penOnToolbar_ = true;
                penTouching_ = true;
                handleUiTap(e.pos.x, e.pos.y, e.t_ms);
            } else if (e.type == PenEvent::Type::Up || e.type == PenEvent::Type::Leave) {
                penOnToolbar_ = false;
                penTouching_ = false;
            }
            return;
        }

        // Ignore pen touches that begin in the gray margin outside an aspect-fitted paper sheet
        // (except taps on the floating Lasso action pill, which may extend into the margin).
        const bool onLassoBar = (tool_ == 5 && !selectedIdx_.empty() && !lassoBarRect_.empty() &&
                                 lassoBarRect_.contains(e.pos.x, e.pos.y));
        if (e.type == PenEvent::Type::Down && !pr.contains(e.pos.x, e.pos.y) && !onLassoBar) {
            penOutsidePaper_ = true;
            penTouching_ = true;
            return;
        }
        if (penOutsidePaper_) {
            if (e.type == PenEvent::Type::Up || e.type == PenEvent::Type::Leave) {
                penOutsidePaper_ = false;
                penTouching_ = false;
            }
            return;
        }

        const float nx = cw > 1 ? static_cast<float>(std::clamp(e.pos.x - pr.x, 0, cw - 1)) / (cw - 1) : 0.0f;
        const float ny = ch > 1 ? static_cast<float>(std::clamp(e.pos.y - pr.y, 0, ch - 1)) / (ch - 1) : 0.0f;
        const float np = map_.maxPressure > 0 ? static_cast<float>(e.pressure) / map_.maxPressure : 0.65f;

        // Dedicated Laser Pointer tool: hover = glowing red pointer dot, touch/drag = full trace
        // kept on screen until pen is lifted (without marking e-ink!).
        if (tool_ == 6 && !e.eraser) {
            if (e.type == PenEvent::Type::Leave) {
                penTouching_ = false;
                client_->enqueue(wire::encodePen(MsgType::PenLeave, nx, ny, 0.0, 0, static_cast<uint64_t>(e.t_ms)));
            } else if (e.type == PenEvent::Type::Down) {
                penTouching_ = true;
                client_->enqueue(wire::encodePen(MsgType::PenDown, nx, ny, np, 0, static_cast<uint64_t>(e.t_ms)));
            } else if (e.type == PenEvent::Type::Move) {
                penTouching_ = true;
                client_->enqueue(wire::encodePen(MsgType::PenMove, nx, ny, np, 0, static_cast<uint64_t>(e.t_ms)));
            } else if (e.type == PenEvent::Type::Up) {
                penTouching_ = false;
                client_->enqueue(wire::encodePen(MsgType::PenUp, nx, ny, 0.0, 0, static_cast<uint64_t>(e.t_ms)));
            } else if (e.type == PenEvent::Type::Near) {
                penTouching_ = false;
                const uint8_t lf = e.button ? kFlagButton : 0;
                client_->enqueue(wire::encodePen(MsgType::PenNear, nx, ny, 0.0, lf, static_cast<uint64_t>(e.t_ms)));
            }
            return;
        }

        // Lasso tool stays local until a drag finishes (then sends MOVE_STROKES), unless rubber eraser is used
        if (tool_ == 5 && !e.eraser && !(e.type == PenEvent::Type::Near && e.button)) {
            handleLassoPen(e, nx, ny);
            return;
        }

        uint8_t flags = 0;
        if (e.eraser) flags |= kFlagEraser;
        if (e.button) flags |= kFlagButton;

        MsgType mtype = MsgType::PenNear;
        switch (e.type) {
            case PenEvent::Type::Near: mtype = MsgType::PenNear; break;
            case PenEvent::Type::Down: mtype = MsgType::PenDown; break;
            case PenEvent::Type::Move: mtype = MsgType::PenMove; break;
            case PenEvent::Type::Up: mtype = MsgType::PenUp; break;
            case PenEvent::Type::Leave: mtype = MsgType::PenLeave; break;
            case PenEvent::Type::DoubleClick: return;
        }
        client_->enqueue(wire::encodePen(mtype, nx, ny, np, flags, static_cast<uint64_t>(e.t_ms)));

        const bool isErasing = e.eraser || (tool_ == 2);

        if (e.type == PenEvent::Type::Down) {
            penTouching_ = true;
            strokeSnapped_ = false;
            snapCheckedAtHold_ = false;
            strokeTraveledPx_ = 0.0f;
            penStillOrigin_ = e.pos;
            penStillSinceMs_ = e.t_ms;
            if (isErasing) {
                localErasing_ = true;
                eraseMutated_ = false;
                eraseLocalAt(nx, ny);
            } else {
                localErasing_ = false;
                if (page().aspect <= 0.1f) {
                    const Rect cr = canvasRect();
                    page().aspect = static_cast<float>(std::max(1, cr.w)) / static_cast<float>(std::max(1, cr.h));
                }
                const uint8_t effTool = e.button ? 1 : tool_;
                const uint8_t effColor = (effTool == 1 && color_ == 0) ? 2 : color_;
                activeStroke_ = LocalStroke{};
                activeStroke_.tool = effTool;
                activeStroke_.color = effColor;
                activeStroke_.width = width_;
                activeStroke_.pts.push_back({nx, ny, np});
                activeStrokeDirty_ = {};
                const bool wetDrawingThis = (wet_ != nullptr) && (effTool != 1);
                if (!wetDrawingThis) {
                    if (effTool != 1) disp_.setStylusStroke(true);
                    Rect r = drawLocalStroke(activeStroke_);
                    activeStrokeDirty_.unite(r);
                    disp_.present(gfx_, r, effTool == 1 ? RefreshMode::Highlight : RefreshMode::Ink);
                }
            }
        } else if (e.type == PenEvent::Type::Move) {
            if (localErasing_ || isErasing) {
                localErasing_ = true;
                eraseLocalAt(nx, ny);
            } else if (!activeStroke_.pts.empty() && !strokeSnapped_) {
                const auto prev = activeStroke_.pts.back();
                const int x0 = canvasX(prev.nx), y0 = canvasY(prev.ny);
                const int x1 = canvasX(nx), y1 = canvasY(ny);
                strokeTraveledPx_ += std::hypot(static_cast<float>(x1 - x0), static_cast<float>(y1 - y0));
                if (std::hypot(static_cast<float>(e.pos.x - penStillOrigin_.x),
                               static_cast<float>(e.pos.y - penStillOrigin_.y)) > 15.0f) {
                    penStillOrigin_ = e.pos;
                    penStillSinceMs_ = e.t_ms;
                    snapCheckedAtHold_ = false;
                }

                activeStroke_.pts.push_back({nx, ny, np});
                Rect seg = drawLocalSegment(activeStroke_.tool, activeStroke_.color, activeStroke_.width,
                                            x0, y0, x1, y1, 0.5f * (prev.p + np));
                activeStrokeDirty_.unite(seg);
                const bool wetDrawingThis = (wet_ != nullptr) && (activeStroke_.tool != 1);
                if (!wetDrawingThis) {
                    if (activeStroke_.tool == 1) pendingHiDirty_.unite(seg);
                    else pendingInkDirty_.unite(seg);
                }
            }
        } else if (e.type == PenEvent::Type::Up || e.type == PenEvent::Type::Leave) {
            penTouching_ = false;
            if (localErasing_) {
                localErasing_ = false;
                if (pendingEraseRedraw_) {
                    pendingEraseRedraw_ = false;
                    lastEraseRedrawMs_ = steadyMs();
                    redrawCanvas(RefreshMode::FastUi);
                }
                if (eraseMutated_) {
                    pushUndoReplace(std::move(eraseBefore_));
                    eraseMutated_ = false;
                }
            } else if (!activeStroke_.pts.empty()) {
                pushUndoAdd();
                Rect finalDirty = activeStrokeDirty_;
                const bool wasHi = (activeStroke_.tool == 1);
                const bool wasSnapped = strokeSnapped_;
                const bool wetDrawingThis = (wet_ != nullptr) && !wasHi;
                const bool needsSettle =
                    (disp_.hasColorPanel() && (activeStroke_.color != 0 || wasHi)) ||
                    (!wetDrawingThis && !wasHi);
                activeStroke_.createdMs = e.t_ms;
                activeStroke_.recomputeBBox();
                page().strokes.push_back(std::move(activeStroke_));
                if (wasSnapped) {
                    client_->enqueue(wire::encodeSnapStroke(page().strokes.back().pts));
                }
                activeStroke_ = {};
                activeStrokeDirty_ = {};
                strokeSnapped_ = false;
                snapCheckedAtHold_ = false;
                lastPenUpMs_ = steadyMs();

                if (!pendingInkDirty_.empty()) {
                    disp_.present(gfx_, pendingInkDirty_, RefreshMode::Ink);
                    pendingInkDirty_ = {};
                }
                disp_.setStylusStroke(false);
                if (!pendingHiDirty_.empty()) {
                    disp_.present(gfx_, pendingHiDirty_, RefreshMode::Highlight);
                    pendingHiDirty_ = {};
                }
                if (needsSettle && !finalDirty.empty() && !wasSnapped) {
                    const Rect padded{finalDirty.x - 4, finalDirty.y - 4, finalDirty.w + 8, finalDirty.h + 8};
                    pendingColorSettle_.unite(padded);
                }
            } else {
                disp_.setStylusStroke(false);
            }
        }
    }

    AppOptions opts_;
    KindleDisplay& disp_;
    CanvasGfx gfx_;
    PenMapping map_;
    PenDecoder decoder_;
    PenMapping touchMap_;
    TouchGestureRecognizer touchGestures_;
    std::unique_ptr<WetInk> wet_;
    std::unique_ptr<NetClient> client_;

    std::vector<LocalPage> pages_;
    size_t pageIndex_ = 0;

    // Slide / PDF backdrop (synced from laptop via SYNC_BACKDROP 0x31)
    std::vector<uint8_t> backdropRgb_;
    int backdropW_ = 0;
    int backdropH_ = 0;

    // Per-tool memory & active tool state
    ToolMemory toolMem_[5]{};
    uint8_t tool_ = 0;  // 0=pen, 1=highlighter, 2=eraser, 3=marker, 4=pencil, 5=lasso
    uint8_t color_ = 0;
    int widthIdx_ = 1;
    float width_ = 2.8f;
    uint8_t templateId_ = 0;

    // Layout, popover, clock/battery & orientation state
    std::vector<ToolbarBtn> buttons_;
    std::vector<ToolbarBtn> menuButtons_;
    Rect pageCounterRect_{};
    Rect moreBtnRect_{};
    Rect moreMenuRect_{};
    Rect collapsedPillRect_{};
    Point statusDotPos_{22, kToolbarH / 2};
    ToolbarEdge toolbarEdge_ = ToolbarEdge::Top;
    ToolbarEdge portraitEdge_ = ToolbarEdge::Top;
    ToolbarEdge landscapeEdge_ = ToolbarEdge::Top;
    bool leftHanded_ = false;
    bool toolbarHidden_ = false;
    bool moreOpen_ = false;
    bool menuConfirmDelete_ = false;
    bool overviewOpen_ = false;
    size_t overviewOffset_ = 0;
    size_t overviewTotal_ = 1;
    int overviewConfirmDeletePage_ = -1;
    std::vector<OverviewCard> overviewCards_;
    Rect overviewNewBtn_{};
    Rect overviewCloseBtn_{};
    Rect overviewPrevBtn_{};
    Rect overviewNextBtn_{};
    bool snapEnabled_ = true;
    bool landscape_ = false;
    bool orientationLockedByUs_ = false;
    int64_t pendingRotateAtMs_ = 0;
    int64_t fastRotPollUntilMs_ = 0;
    int batteryPct_ = -1;
    bool charging_ = false;
    std::string lastClockStr_ = "00:00";

    // Active stroke + Hold-to-Snap state
    LocalStroke activeStroke_;
    Rect activeStrokeDirty_{};
    Rect pendingInkDirty_{};
    Rect pendingHiDirty_{};
    Rect pendingColorSettle_{};
    int64_t lastPenUpMs_ = 0;
    bool strokeSnapped_ = false;
    bool snapCheckedAtHold_ = false;
    float strokeTraveledPx_ = 0.0f;
    Point penStillOrigin_{};
    int64_t penStillSinceMs_ = 0;
    bool pendingEraseRedraw_ = false;
    int64_t lastEraseRedrawMs_ = 0;

    // Lasso select & move state
    std::vector<GeomPt> lassoPoly_;
    std::vector<uint16_t> selectedIdx_;
    Rect selectionRect_{};
    Rect lassoBarRect_{};
    Rect lassoDelRect_{};
    Rect lassoColRect_{};
    Rect lassoCopyRect_{};
    uint8_t lassoColorCycle_ = 1;
    bool lassoOnBar_ = false;
    bool lassoDragging_ = false;
    Point lassoDragStart_{};
    Point lassoDragCur_{};
    Point lassoLastPt_{};
    bool lassoDashToggle_ = false;
    int64_t lastLassoRedrawMs_ = 0;

    bool localErasing_ = false;
    bool eraseMutated_ = false;
    std::vector<LocalStroke> eraseBefore_;
    bool penInRange_ = false;
    bool penTouching_ = false;
    bool penOnToolbar_ = false;
    bool penOutsidePaper_ = false;
    bool penEraserNear_ = false;
    bool penButtonNear_ = false;
    int64_t lastPenEventMs_ = 0;
    int64_t lastPenTouchMs_ = 0;
    int64_t lastUiTapMs_ = 0;
    bool quitRequested_ = false;
};

}  // namespace

int runKindleApp(const AppOptions& opts) {
    gAppStop.store(false);
    KindleDisplay disp;
    if (!disp.ok()) {
        std::fprintf(stderr, "[slate] X11 display unavailable; pass --shadow for headless mode\n");
        return 3;
    }
    NativeSlateApp app(opts, disp);
    return app.run();
}

}  // namespace slate
