#include "wet_ink.h"

#include <fcntl.h>
#include <sys/ipc.h>
#include <sys/msg.h>
#include <sys/sem.h>
#include <unistd.h>

#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <initializer_list>

namespace slate {

namespace {

constexpr key_t kSemKey = 0x537a70;
constexpr key_t kQueueKey = 0x537a6f;
constexpr int kSemCount = 13;

constexpr int kWake = 0, kConnect = 2, kDisconnect = 4, kStrokeDone = 6, kContextDone = 9, kMessages = 10;
constexpr int kNews = 1, kConnected = 3, kStroke = 5, kContext = 8, kIdle = 11;

constexpr long kSetMode = 1, kSetCanvas = 6, kSetWindow = 7, kSetParam = 8, kSetScale = 9, kReply = 15;
constexpr uint8_t kModePen = 0x00, kModeDisabled = 0x0a, kModeOff = 0x0b;

constexpr const char* kSessionMark = "/tmp/slate-wet-ink-session";

volatile sig_atomic_t gSem = -1, gQueue = -1;

void offAndDisconnect(int sem, int queue) {
    auto op = [sem](int num, int delta) {
        sembuf b{static_cast<unsigned short>(num), static_cast<short>(delta), IPC_NOWAIT};
        return ::semop(sem, &b, 1) == 0;
    };
    while (op(kStroke, -1)) op(kStrokeDone, 1);
    while (op(kContext, -1)) op(kContextDone, 1);
    struct {
        long type;
        unsigned char mode;
    } m{kSetMode, kModeOff};
    ::msgsnd(queue, &m, 1, IPC_NOWAIT);
    for (int num : {kMessages, kWake, kDisconnect, kWake}) op(num, 1);
}

void onFatalSignal(int sig) {
    WetInk::emergencyOff();
    std::signal(sig, SIG_DFL);
    std::raise(sig);
}

}  // namespace

void WetInk::emergencyOff() {
    const int sem = gSem, queue = gQueue;
    if (sem < 0 || queue < 0) return;
    gSem = gQueue = -1;
    offAndDisconnect(sem, queue);
    ::unlink(kSessionMark);
}

void WetInk::forceOff() {
    if (::access(kSessionMark, F_OK) != 0) return;
    const int sem = ::semget(kSemKey, kSemCount, 0666);
    const int queue = ::msgget(kQueueKey, 0666);
    if (sem >= 0 && queue >= 0) offAndDisconnect(sem, queue);
    ::unlink(kSessionMark);
    std::fprintf(stderr, "[slate] wet-ink: cleaned up stale session\n");
}

std::unique_ptr<WetInk> WetInk::open() {
    const int sem = ::semget(kSemKey, kSemCount, 0666);
    const int queue = ::msgget(kQueueKey, 0666);
    if (sem < 0 || queue < 0) return nullptr;
    return std::unique_ptr<WetInk>(new WetInk(sem, queue));
}

WetInk::~WetInk() { disconnect(); }

bool WetInk::post(int num, int delta) {
    sembuf op{static_cast<unsigned short>(num), static_cast<short>(delta), IPC_NOWAIT};
    return ::semop(sem_, &op, 1) == 0;
}

bool WetInk::take(int num, int timeoutMs) {
    sembuf op{static_cast<unsigned short>(num), -1, static_cast<short>(timeoutMs ? 0 : IPC_NOWAIT)};
    if (!timeoutMs) return ::semop(sem_, &op, 1) == 0;
    timespec ts{timeoutMs / 1000, (timeoutMs % 1000) * 1000000L};
    return ::semtimedop(sem_, &op, 1, &ts) == 0;
}

bool WetInk::send(long type, const void* data, size_t n) {
    struct {
        long type;
        unsigned char data[64];
    } m{};
    m.type = type;
    std::memcpy(m.data, data, n);
    return ::msgsnd(queue_, &m, n, IPC_NOWAIT) == 0;
}

bool WetInk::sendMode(uint8_t m) {
    const bool ok = send(kSetMode, &m, 1);
    post(kMessages, 1);
    post(kWake, 1);
    return ok;
}

bool WetInk::handshake() {
    post(kConnect, 1);
    post(kWake, 1);
    if (take(kConnected, 500)) return true;
    take(kConnect, 0);
    take(kWake, 0);
    return false;
}

bool WetInk::connect(unsigned long window, int x, int y, int w, int h) {
    if (connected_.load()) disconnect();
    if (!handshake()) {
        std::fprintf(stderr, "[slate] wet-ink: handler did not answer (using local A2 ink)\n");
        return false;
    }
    connected_.store(true);
    if (int fd = ::open(kSessionMark, O_CREAT | O_WRONLY | O_TRUNC | O_CLOEXEC, 0644); fd >= 0) ::close(fd);
    gSem = sem_;
    gQueue = queue_;
    for (int sig : {SIGSEGV, SIGABRT, SIGBUS}) std::signal(sig, onFatalSignal);
    stop_.store(false);
    acker_ = std::thread([this] { ackLoop(); });

    uint8_t disabled = kModeDisabled;
    send(kSetMode, &disabled, 1);
    const uint32_t id = static_cast<uint32_t>(window);
    send(kSetWindow, &id, 4);
    unsigned char thickness[5] = {0};
    std::memcpy(thickness + 1, &thickness_, 4);
    send(kSetParam, thickness, 5);
    const uint16_t canvas[4] = {
        static_cast<uint16_t>(x), static_cast<uint16_t>(y),
        static_cast<uint16_t>(w), static_cast<uint16_t>(h)};
    send(kSetCanvas, canvas, 8);
    const float scale[2] = {1.0f, 1.0f};
    send(kSetScale, scale, 8);
    post(kMessages, 1);
    post(kWake, 1);
    mode_ = Mode::Paused;
    std::fprintf(stderr, "[slate] wet-ink: connected win=0x%lx canvas=%d,%d %dx%d\n", window, x, y, w, h);
    return true;
}

void WetInk::setThickness(float t) {
    if (connected_.load() && std::fabs(t - thickness_) < 1e-3f) return;
    thickness_ = t;
    if (!connected_.load()) return;
    unsigned char m[5] = {0};
    std::memcpy(m + 1, &t, 4);
    send(kSetParam, m, 5);
    post(kMessages, 1);
    post(kWake, 1);
}

void WetInk::setCanvas(int x, int y, int w, int h) {
    if (!connected_.load()) return;
    const uint16_t canvas[4] = {
        static_cast<uint16_t>(x), static_cast<uint16_t>(y),
        static_cast<uint16_t>(w), static_cast<uint16_t>(h)};
    send(kSetCanvas, canvas, 8);
    post(kMessages, 1);
    post(kWake, 1);
}

bool WetInk::setMode(Mode m) {
    if (!connected_.load()) return false;
    if (m == mode_) return true;
    if (!sendMode(m == Mode::Pen ? kModePen : kModeDisabled)) return false;
    mode_ = m;
    return true;
}

void WetInk::disconnect() {
    if (!connected_.load()) return;
    gSem = gQueue = -1;
    ::unlink(kSessionMark);
    stop_.store(true);
    post(kNews, 1);
    if (acker_.joinable()) acker_.join();
    take(kNews, 0);
    while (take(kStroke, 0)) post(kStrokeDone, 1);
    while (take(kContext, 0)) post(kContextDone, 1);
    sendMode(kModeOff);
    post(kDisconnect, 1);
    post(kWake, 1);
    connected_.store(false);
    std::fprintf(stderr, "[slate] wet-ink: disconnected\n");
}

void WetInk::ackLoop() {
    constexpr int kAckMaxMs = 1000;
    struct {
        long type;
        unsigned char data[512];
    } reply;
    while (!stop_.load()) {
        take(kNews, kAckMaxMs);
        if (stop_.load()) break;
        while (take(kStroke, 0)) {
            post(kStrokeDone, 1);
            post(kWake, 1);
        }
        while (take(kContext, 0)) {
            post(kContextDone, 1);
            post(kWake, 1);
        }
        while (take(kIdle, 0)) {}
        while (take(kConnected, 0)) {}
        while (::msgrcv(queue_, &reply, sizeof reply.data, kReply, IPC_NOWAIT | MSG_NOERROR) >= 0) {}
    }
}

}  // namespace slate
