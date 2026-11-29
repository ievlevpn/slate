#pragma once
// Hardware WetInkHandler client for Kindle Scribe (adapted from zotero-for-kindle).
// Provides ~15 ms direct-to-framebuffer pen ink inside the active canvas region,
// with safe emergencyOff / forceOff cleanup so WetInkHandler is never left wedged.

#include <atomic>
#include <cstdint>
#include <memory>
#include <thread>

namespace slate {

class WetInk {
public:
    static std::unique_ptr<WetInk> open();
    ~WetInk();

    // Connects and registers `window` (full-screen X11 window) with canvas rect (x, y, w, h).
    bool connect(unsigned long window, int x, int y, int w, int h);
    enum class Mode { Pen, Paused };
    bool setMode(Mode m);
    void setCanvas(int x, int y, int w, int h);
    void setThickness(float t);
    bool connected() const { return connected_.load(); }
    void disconnect();

    static void emergencyOff();
    static void forceOff();

private:
    WetInk(int sem, int queue) : sem_(sem), queue_(queue) {}
    bool post(int num, int delta);
    bool take(int num, int timeoutMs);
    bool send(long type, const void* data, size_t n);
    bool sendMode(uint8_t m);
    bool handshake();
    void ackLoop();

    int sem_, queue_;
    std::atomic<bool> connected_{false}, stop_{false};
    std::thread acker_;
    Mode mode_ = Mode::Paused;
    float thickness_ = 3.5f;
};

}  // namespace slate
