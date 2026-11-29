// Slate Kindle Scribe streamer (Linux / evdev).
// Reads the raw Wacom EMR digitizer non-exclusively (O_RDONLY, no EVIOCGRAB) so it works
// silently in Shadow Mode alongside Amazon's stock Kindle Notebook or Zotero for Kindle.

#include <dirent.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/input.h>
#include <poll.h>
#include <signal.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cctype>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "kindle_app.h"
#include "net_client.h"
#include "pen_decoder.h"
#include "protocol.h"
#include "telemetry.h"
#include "wet_ink.h"

namespace {

std::atomic<bool> gStop{false};

void onSignal(int) {
    gStop.store(true);
}

int64_t monotonicMs() {
    using namespace std::chrono;
    return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

bool hasBit(const unsigned long* bits, int bit) {
    constexpr int kBits = static_cast<int>(sizeof(unsigned long) * 8);
    return ((bits[bit / kBits] >> (bit % kBits)) & 1UL) != 0;
}

int scoreStylus(int fd, std::string& name, bool raw) {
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

void detectFramebufferSize(int& panelW, int& panelH) {
    int fb = ::open("/dev/fb0", O_RDONLY | O_CLOEXEC);
    if (fb < 0) return;
    fb_var_screeninfo vinfo{};
    if (::ioctl(fb, FBIOGET_VSCREENINFO, &vinfo) == 0 && vinfo.xres > 0 && vinfo.yres > 0) {
        int a = static_cast<int>(vinfo.xres);
        int b = static_cast<int>(vinfo.yres);
        panelW = std::min(a, b);
        panelH = std::max(a, b);
    }
    ::close(fb);
}

void touchKeepAwake() {
    // Resets powerd's idle timer WITHOUT blocking the physical power button
    // (unlike preventScreenSaver 1, which locks out short-press sleep).
    int rc = std::system("lipc-set-prop com.lab126.powerd touchScreenSaverTimeout 1 >/dev/null 2>&1");
    (void)rc;
}

int openPowerKeyDevice() {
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
            // Skip virtual passthrough devices that claim all keys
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

slate::MsgType mapType(slate::PenEvent::Type t) {
    switch (t) {
        case slate::PenEvent::Type::Near: return slate::MsgType::PenNear;
        case slate::PenEvent::Type::Down: return slate::MsgType::PenDown;
        case slate::PenEvent::Type::Move: return slate::MsgType::PenMove;
        case slate::PenEvent::Type::Up: return slate::MsgType::PenUp;
        case slate::PenEvent::Type::Leave: return slate::MsgType::PenLeave;
        case slate::PenEvent::Type::DoubleClick: return slate::MsgType::CtrlUndo;
    }
    return slate::MsgType::PenNear;
}

void printUsage(const char* prog) {
    std::fprintf(stderr,
                 "Usage: %s <host[:port]> [options]\n"
                 "Modes:\n"
                 "  (default)                    Native full-screen Kindle Slate Canvas App (X11 + WetInk + toolbox)\n"
                 "  --shadow                     Headless Shadow Mode (stream underneath Kindle Notebook / Zotero)\n"
                 "  --no-wet-ink                 Disable hardware WetInk in native mode (use local A2 ink)\n"
                 "Options:\n"
                 "  --proxy <url>                SOCKS5h proxy (defaults to ALL_PROXY env if set)\n"
                 "  --device <path>              Explicit /dev/input/eventX device\n"
                 "  --raw-pen                    Read raw WacomDigitizer (default, required for Notebook)\n"
                 "  --custom-pen                 Read firmware stylus-custom instead of raw Wacom\n"
                 "  --size <WxH>                 Override native panel size (default: auto /dev/fb0)\n"
                 "  --landscape                  Lock 90 deg clockwise (disables fb0 auto-rotate)\n"
                 "  --turns <0..3>               Lock clockwise quarter turns (disables fb0 auto-rotate)\n"
                 "  --swap-xy <0|1>              Override axis swap\n"
                 "  --flip-x / --flip-y          Flip X or Y axis\n"
                 "  --name <label>               Device label shown in browser UI\n"
                 "  --disconnect-timeout <sec>   Auto-exit if server unreachable for N s (default: 30, 0=never)\n"
                 "  --idle-timeout <sec>         Auto-exit after N s of zero pen activity (default: 1200, 0=never)\n"
                 "  --no-double-click-undo       Disable stylus hover side-button double-click Undo\n"
                 "  --no-wake                    Do not call lipc-set-prop touchScreenSaverTimeout\n",
                 prog);
}

}  // namespace

int main(int argc, char** argv) {
    if (argc < 2) {
        printUsage(argv[0]);
        return 1;
    }

    slate::NetConfig netCfg;
    std::string targetSpec;
    std::string forcedDevice;
    std::string deviceLabel = "Kindle Scribe";
    bool rawPen = true;
    bool shadowMode = false;
    bool allowWetInk = true;
    bool keepAwake = true;
    bool doubleClickUndo = true;
    int panelW = 1860, panelH = 2480;
    bool sizeOverridden = false;
    int turns = 0;
    bool turnsLocked = false;
    int swapOverride = -1;
    bool flipX = false, flipY = false;
    int disconnectTimeoutSec = 30;
    int idleTimeoutSec = 1200;

    if (const char* envProxy = std::getenv("ALL_PROXY"); envProxy && *envProxy) {
        netCfg.proxyUrl = envProxy;
    }

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "-h" || a == "--help") {
            printUsage(argv[0]);
            return 0;
        } else if (a == "--proxy" && i + 1 < argc) {
            netCfg.proxyUrl = argv[++i];
        } else if (a == "--device" && i + 1 < argc) {
            forcedDevice = argv[++i];
        } else if (a == "--name" && i + 1 < argc) {
            deviceLabel = argv[++i];
        } else if (a == "--raw-pen") {
            rawPen = true;
        } else if (a == "--custom-pen") {
            rawPen = false;
        } else if (a == "--no-wake") {
            keepAwake = false;
        } else if (a == "--no-double-click-undo") {
            doubleClickUndo = false;
        } else if (a == "--landscape") {
            turns = 1;
            turnsLocked = true;
        } else if (a == "--turns" && i + 1 < argc) {
            turns = std::atoi(argv[++i]);
            turnsLocked = true;
        } else if (a == "--swap-xy" && i + 1 < argc) {
            swapOverride = std::atoi(argv[++i]) != 0 ? 1 : 0;
        } else if (a == "--flip-x") {
            flipX = true;
        } else if (a == "--flip-y") {
            flipY = true;
        } else if (a == "--disconnect-timeout" && i + 1 < argc) {
            disconnectTimeoutSec = std::max(0, std::atoi(argv[++i]));
        } else if (a == "--idle-timeout" && i + 1 < argc) {
            idleTimeoutSec = std::max(0, std::atoi(argv[++i]));
        } else if (a == "--size" && i + 1 < argc) {
            int w = 0, h = 0;
            if (std::sscanf(argv[++i], "%dx%d", &w, &h) == 2 && w > 0 && h > 0) {
                panelW = w;
                panelH = h;
                sizeOverridden = true;
            }
        } else if (a == "--shadow") {
            shadowMode = true;
        } else if (a == "--no-wet-ink") {
            allowWetInk = false;
        } else if (a == "--reset-wet-ink") {
            slate::WetInk::forceOff();
            return 0;
        } else if (!a.empty() && a[0] != '-' && targetSpec.empty()) {
            targetSpec = a;
        } else {
            std::fprintf(stderr, "Unknown option: %s\n", a.c_str());
            return 1;
        }
    }

    if (!slate::parseHostPort(targetSpec, netCfg.host, netCfg.port, 9876)) {
        std::fprintf(stderr, "Invalid target host[:port]: %s\n", targetSpec.c_str());
        return 1;
    }

    // Default: Native full-screen Kindle Slate Canvas App (with full toolbox & bi-directional sync)
    if (!shadowMode) {
        slate::AppOptions appOpts;
        appOpts.net = netCfg;
        appOpts.deviceLabel = deviceLabel;
        appOpts.forcedPenDevice = forcedDevice;
        appOpts.rawPen = rawPen;
        appOpts.allowWetInk = allowWetInk;
        appOpts.keepAwake = keepAwake;
        appOpts.doubleClickUndo = doubleClickUndo;
        appOpts.disconnectTimeoutSec = disconnectTimeoutSec;
        appOpts.idleTimeoutSec = idleTimeoutSec;
        return slate::runKindleApp(appOpts);
    }

    if (!sizeOverridden) detectFramebufferSize(panelW, panelH);
    if (!turnsLocked && rawPen) turns = slate::readFbQuarterTurns();

    int fd = -1;
    std::string devPath, devName;
    if (!forcedDevice.empty()) {
        fd = ::open(forcedDevice.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd >= 0) {
            devPath = forcedDevice;
            scoreStylus(fd, devName, rawPen);
        }
    } else if (DIR* d = ::opendir("/dev/input")) {
        int best = 0;
        while (dirent* e = ::readdir(d)) {
            if (std::strncmp(e->d_name, "event", 5) != 0) continue;
            std::string p = std::string("/dev/input/") + e->d_name;
            int cand = ::open(p.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
            if (cand < 0) continue;
            std::string n;
            int s = scoreStylus(cand, n, rawPen);
            if (s > best) {
                if (fd >= 0) ::close(fd);
                fd = cand;
                best = s;
                devPath = p;
                devName = n;
            } else {
                ::close(cand);
            }
        }
        ::closedir(d);
    }

    if (fd < 0) {
        std::fprintf(stderr, "[slate] error: no stylus digitizer found under /dev/input/event*\n");
        return 2;
    }

    slate::PenMapping m;
    input_absinfo ax{}, ay{}, ap{};
    ::ioctl(fd, EVIOCGABS(ABS_X), &ax);
    ::ioctl(fd, EVIOCGABS(ABS_Y), &ay);
    if (::ioctl(fd, EVIOCGABS(ABS_PRESSURE), &ap) == 0) m.maxPressure = ap.maximum;
    m.minX = ax.minimum;
    m.maxX = ax.maximum;
    m.minY = ay.minimum;
    m.maxY = ay.maximum;
    m.panelW = panelW;
    m.panelH = panelH;
    m.guessSwap();
    if (swapOverride >= 0) m.swapXY = (swapOverride != 0);
    m.flipX = flipX;
    m.flipY = flipY;
    m.quarterTurns = turns;

    int logW = m.logicalWidth();
    int logH = m.logicalHeight();
    std::fprintf(stderr,
                 "[slate] pen=%s (%s) raw x=%d..%d y=%d..%d p_max=%d panel=%dx%d logical=%dx%d swap=%d turns=%d disc=%ds idle=%ds\n",
                 devPath.c_str(), devName.c_str(), m.minX, m.maxX, m.minY, m.maxY, m.maxPressure,
                 panelW, panelH, logW, logH, m.swapXY ? 1 : 0, m.quarterTurns,
                 disconnectTimeoutSec, idleTimeoutSec);

    slate::PenDecoder decoder(m);

    ::signal(SIGINT, onSignal);
    ::signal(SIGTERM, onSignal);
    ::signal(SIGHUP, onSignal);
    ::signal(SIGPIPE, SIG_IGN);

    if (keepAwake) touchKeepAwake();

    int pwrFd = openPowerKeyDevice();
    if (pwrFd >= 0) {
        std::fprintf(stderr, "[slate] watching power button (press to sleep & stop Slate)\n");
    }

    auto makeHello = [&]() {
        return slate::wire::encodeHello(
            static_cast<uint16_t>(logW),
            static_cast<uint16_t>(logH),
            static_cast<uint16_t>(std::max(0, m.maxPressure)),
            true,
            deviceLabel);
    };

    slate::NetClient client(netCfg, makeHello());
    client.start();

    int64_t lastActivityMs = monotonicMs();
    int64_t lastRotCheckMs = lastActivityMs;
    int64_t lastWakeTouchMs = lastActivityMs;
    int64_t lastTelemetryMs = 0;

    auto sendTelemetry = [&]() {
        const auto tel = slate::readDeviceTelemetry();
        client.enqueue(slate::wire::encodeDeviceStatus(tel.batteryPct, tel.rssiDbm, tel.charging));
    };

    auto emit = [&](const std::vector<slate::PenEvent>& events) {
        if (!events.empty()) lastActivityMs = monotonicMs();
        const double invW = logW > 1 ? 1.0 / (logW - 1) : 0.0;
        const double invH = logH > 1 ? 1.0 / (logH - 1) : 0.0;
        const double invP = m.maxPressure > 0 ? 1.0 / m.maxPressure : 0.0;
        for (const auto& e : events) {
            if (e.type == slate::PenEvent::Type::DoubleClick) {
                if (doubleClickUndo) {
                    client.enqueue(slate::wire::encodeCtrl(slate::MsgType::CtrlUndo));
                }
                continue;
            }
            const double nx = e.pos.x * invW;
            const double ny = e.pos.y * invH;
            const double np = m.maxPressure > 0 ? (e.pressure * invP) : 0.65;
            uint8_t flags = 0;
            if (e.eraser) flags |= slate::kFlagEraser;
            if (e.button) flags |= slate::kFlagButton;
            client.enqueue(slate::wire::encodePen(
                mapType(e.type), nx, ny, np, flags, static_cast<uint64_t>(e.t_ms)));
        }
    };

    pollfd pfds[2] = {};
    pfds[0].fd = fd;
    pfds[0].events = POLLIN;
    pfds[1].fd = pwrFd;
    pfds[1].events = POLLIN;
    const nfds_t nfds = (pwrFd >= 0) ? 2 : 1;
    input_event buf[64];

    while (!gStop.load()) {
        int r = ::poll(pfds, nfds, 1000);
        const int64_t now = monotonicMs();

        // Guard 1: Server closed or unreachable -> auto-stop
        if (disconnectTimeoutSec > 0 && !client.connected() &&
            client.disconnectedMs() >= static_cast<int64_t>(disconnectTimeoutSec) * 1000) {
            std::fprintf(stderr, "[slate] server unreachable for %ds; auto-stopping to save battery\n",
                         disconnectTimeoutSec);
            break;
        }

        // Guard 2: Long pen inactivity -> auto-stop
        if (idleTimeoutSec > 0 && (now - lastActivityMs) >= static_cast<int64_t>(idleTimeoutSec) * 1000) {
            std::fprintf(stderr, "[slate] no pen activity for %ds; auto-stopping to save battery\n",
                         idleTimeoutSec);
            break;
        }

        // Gently nudge idle timeout every 180 s while actively connected (never blocks power button)
        if (keepAwake && client.connected() && (now - lastWakeTouchMs >= 180000)) {
            lastWakeTouchMs = now;
            touchKeepAwake();
        }

        // Periodic battery telemetry (immediately on connect + every 30 s)
        if (client.connected() && (lastTelemetryMs == 0 || now - lastTelemetryMs >= 30000)) {
            lastTelemetryMs = now;
            sendTelemetry();
        } else if (!client.connected()) {
            lastTelemetryMs = 0;
        }

        // Track live fb0 rotation (left-hand 180 deg / landscape 90 deg)
        if (!turnsLocked && rawPen && now - lastRotCheckMs >= 500) {
            lastRotCheckMs = now;
            int newTurns = slate::readFbQuarterTurns();
            if (newTurns != m.quarterTurns) {
                m.quarterTurns = newTurns;
                logW = m.logicalWidth();
                logH = m.logicalHeight();
                decoder.setMapping(m);
                client.updateHello(makeHello());
                client.enqueue(slate::wire::encodeSetCanvas(
                    static_cast<uint16_t>(logW), static_cast<uint16_t>(logH)));
                std::fprintf(stderr, "[slate] rotated -> turns=%d logical=%dx%d\n",
                             m.quarterTurns, logW, logH);
            }
        }

        if (r <= 0) continue;

        // Guard 3: Physical power button pressed -> exit cleanly immediately as Kindle sleeps
        if (pwrFd >= 0 && (pfds[1].revents & POLLIN)) {
            bool powerPressed = false;
            for (;;) {
                ssize_t n = ::read(pwrFd, buf, sizeof buf);
                if (n <= 0) break;
                const size_t count = static_cast<size_t>(n) / sizeof(input_event);
                for (size_t i = 0; i < count; ++i) {
                    if (buf[i].type == EV_KEY && buf[i].code == KEY_POWER && buf[i].value == 1) {
                        powerPressed = true;
                    }
                }
            }
            if (powerPressed) {
                std::fprintf(stderr, "[slate] power button pressed; stopping cleanly\n");
                break;
            }
        }

        if (!(pfds[0].revents & POLLIN)) continue;

        for (;;) {
            ssize_t n = ::read(fd, buf, sizeof buf);
            if (n <= 0) break;
            const size_t count = static_cast<size_t>(n) / sizeof(input_event);
            for (size_t i = 0; i < count; ++i) {
                emit(decoder.feed(buf[i].type, buf[i].code, buf[i].value, now));
                if (decoder.needsResync()) {
                    unsigned long keys[KEY_MAX / (sizeof(unsigned long) * 8) + 1] = {};
                    input_absinfo rx{}, ry{}, rp{};
                    ::ioctl(fd, EVIOCGKEY(sizeof keys), keys);
                    ::ioctl(fd, EVIOCGABS(ABS_X), &rx);
                    ::ioctl(fd, EVIOCGABS(ABS_Y), &ry);
                    ::ioctl(fd, EVIOCGABS(ABS_PRESSURE), &rp);
                    emit(decoder.resync(hasBit(keys, BTN_TOOL_PEN), hasBit(keys, BTN_TOOL_RUBBER),
                                        hasBit(keys, BTN_TOUCH), hasBit(keys, BTN_STYLUS),
                                        rx.value, ry.value, rp.value, now));
                }
            }
        }
    }

    client.stop();
    if (pwrFd >= 0) ::close(pwrFd);
    ::close(fd);
    std::fprintf(stderr, "[slate] stopped cleanly\n");
    return 0;
}
