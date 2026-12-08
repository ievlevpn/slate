#pragma once
// Outbound TCP client with TCP_NODELAY, background send queue, auto-reconnect,
// and built-in RFC 1928 SOCKS5h proxy support (for Tailscale userspace networking
// on rootless Kindle Scribe Colorsoft).

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace slate {

struct InboundCmd {
    uint8_t type = 0;
    uint8_t a = 0;
    uint8_t b = 0;
    uint8_t c = 0;
    std::vector<uint8_t> payload;
};

struct NetConfig {
    std::string host = "127.0.0.1";
    uint16_t port = 9876;
    std::string proxyUrl;  // optional: socks5h://127.0.0.1:1055
};

class NetClient {
public:
    NetClient(NetConfig cfg, std::vector<uint8_t> helloFrame);
    ~NetClient();

    NetClient(const NetClient&) = delete;
    NetClient& operator=(const NetClient&) = delete;

    void start();
    void stop();

    // Non-blocking enqueue; drops oldest frame if queue exceeds capacity so
    // the digitizer reader thread never stalls on a flaky Wi-Fi link.
    void enqueue(std::vector<uint8_t> frame);
    void updateHello(std::vector<uint8_t> helloFrame);

    // Block until all currently queued frames have been written to the socket
    // (or timeout expires). Handy for short-lived simulator runs.
    bool flush(int timeoutMs = 5000);

    bool connected() const { return connected_.load(); }
    bool everConnected() const { return everConnected_.load(); }
    // Milliseconds elapsed since we were last connected (0 while connected).
    int64_t disconnectedMs() const;

    // Drain any reverse control frames sent by the laptop server (SET_TOOL, UNDO, PAGE_*, etc.).
    std::vector<InboundCmd> drainInbound();

    // Event-driven wakeup fd (readable whenever inbound commands or connection state changes).
    // Allows the UI event loop to sleep deeply in poll() with 0% idle CPU!
    int notifyFd() const { return uiPipe_[0]; }
    void clearNotify();

private:
    void run();
    void wakeNet();
    void notifyUi();
    int openSocket();
    int connectRaw(const std::string& host, uint16_t port);
    int connectViaSocks5(const std::string& proxyHost, uint16_t proxyPort,
                         const std::string& targetHost, uint16_t targetPort);
    static bool sendAll(int fd, const uint8_t* data, size_t len);
    static bool recvAll(int fd, uint8_t* data, size_t len);

    NetConfig cfg_;
    std::vector<uint8_t> hello_;

    std::mutex mu_;
    std::condition_variable cv_;
    std::condition_variable emptyCv_;
    std::deque<std::vector<uint8_t>> queue_;
    std::vector<InboundCmd> inbound_;
    bool stop_ = false;
    bool sending_ = false;

    std::atomic<bool> stopRequested_{false};
    std::atomic<bool> connected_{false};
    std::atomic<bool> everConnected_{false};
    std::atomic<int64_t> lastConnectedMs_{0};
    int netPipe_[2] = {-1, -1};  // wakes NetClient thread immediately on enqueue/stop
    int uiPipe_[2] = {-1, -1};   // wakes UI thread immediately on inbound cmd/connect change
    std::thread thread_;
};

// Parse "host:port" or "[ipv6]:port". If no port is given, keeps defaultPort.
bool parseHostPort(const std::string& spec, std::string& host, uint16_t& port, uint16_t defaultPort = 9876);

}  // namespace slate
