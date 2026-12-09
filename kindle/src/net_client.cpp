#include "net_client.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>

#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>

namespace slate {

namespace {

constexpr size_t kMaxQueueFrames = 4096;

void makeNonBlockingPipe(int fds[2]) {
    if (::pipe(fds) != 0) {
        fds[0] = fds[1] = -1;
        return;
    }
    for (int i = 0; i < 2; ++i) {
        int fl = ::fcntl(fds[i], F_GETFL, 0);
        if (fl >= 0) ::fcntl(fds[i], F_SETFL, fl | O_NONBLOCK);
        ::fcntl(fds[i], F_SETFD, FD_CLOEXEC);
    }
}

void drainPipe(int fd) {
    if (fd < 0) return;
    char tmp[64];
    while (::read(fd, tmp, sizeof(tmp)) > 0) {}
}

void pingPipe(int fd) {
    if (fd < 0) return;
    const char b = 1;
    ssize_t rc = ::write(fd, &b, 1);
    (void)rc;
}

int64_t steadyMs() {
    using namespace std::chrono;
    return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

bool pollInbound(int fd, std::vector<uint8_t>& rxBuf, std::vector<InboundCmd>& outCmds) {
    pollfd pfd{};
    pfd.fd = fd;
    pfd.events = POLLIN | POLLHUP | POLLERR;
    if (::poll(&pfd, 1, 0) <= 0) return true;
    if (pfd.revents & (POLLHUP | POLLERR | POLLNVAL)) return false;
    if (pfd.revents & POLLIN) {
        uint8_t tmp[4096];
        for (;;) {
            ssize_t n = ::recv(fd, tmp, sizeof(tmp), MSG_DONTWAIT);
            if (n == 0) return false;
            if (n < 0) {
                if (errno == EAGAIN || errno == EWOULDBLOCK || errno == EINTR) break;
                return false;
            }
            rxBuf.insert(rxBuf.end(), tmp, tmp + n);
        }
        size_t off = 0;
        while (off < rxBuf.size()) {
            const uint8_t t = rxBuf[off];
            if (t == 0x30 || t == 0x31 || t == 0x32) {  // SYNC_PAGE / SYNC_BACKDROP / SYNC_OVERVIEW: 1B type + 4B LE length + payload
                if (off + 5 > rxBuf.size()) break;
                const uint32_t plen = static_cast<uint32_t>(rxBuf[off + 1]) |
                                      (static_cast<uint32_t>(rxBuf[off + 2]) << 8) |
                                      (static_cast<uint32_t>(rxBuf[off + 3]) << 16) |
                                      (static_cast<uint32_t>(rxBuf[off + 4]) << 24);
                if (plen > 4u * 1024u * 1024u) return false;
                if (off + 5 + static_cast<size_t>(plen) > rxBuf.size()) break;
                InboundCmd cmd{};
                cmd.type = t;
                cmd.payload.assign(rxBuf.begin() + static_cast<std::ptrdiff_t>(off + 5),
                                   rxBuf.begin() + static_cast<std::ptrdiff_t>(off + 5 + plen));
                outCmds.push_back(std::move(cmd));
                off += 5 + static_cast<size_t>(plen);
                continue;
            }
            size_t need = 1;
            if (t == 0x20) need = 4;       // SET_TOOL
            else if (t == 0x23) need = 2;  // SET_TEMPLATE
            if (off + need > rxBuf.size()) break;
            InboundCmd cmd{};
            cmd.type = t;
            if (need >= 2) cmd.a = rxBuf[off + 1];
            if (need >= 3) cmd.b = rxBuf[off + 2];
            if (need >= 4) cmd.c = rxBuf[off + 3];
            outCmds.push_back(std::move(cmd));
            off += need;
        }
        if (off > 0) rxBuf.erase(rxBuf.begin(), rxBuf.begin() + static_cast<std::ptrdiff_t>(off));
    }
    return true;
}

bool parseSocks5Url(const std::string& url, std::string& host, uint16_t& port) {
    std::string rest = url;
    if (rest.rfind("socks5h://", 0) == 0) rest = rest.substr(10);
    else if (rest.rfind("socks5://", 0) == 0) rest = rest.substr(9);
    else return false;
    // Strip optional trailing slash
    while (!rest.empty() && rest.back() == '/') rest.pop_back();
    return parseHostPort(rest, host, port, 1080);
}

void tuneSocket(int fd) {
    int one = 1;
    ::setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
    ::setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &one, sizeof(one));
#ifdef SO_NOSIGPIPE
    ::setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
#endif
    timeval tv{};
    tv.tv_sec = 5;
    tv.tv_usec = 0;
    ::setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    ::setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
}

}  // namespace

bool parseHostPort(const std::string& spec, std::string& host, uint16_t& port, uint16_t defaultPort) {
    if (spec.empty()) return false;
    port = defaultPort;
    if (spec.front() == '[') {
        const auto close = spec.find(']');
        if (close == std::string::npos) return false;
        host = spec.substr(1, close - 1);
        if (close + 1 < spec.size() && spec[close + 1] == ':') {
            int p = std::atoi(spec.c_str() + close + 2);
            if (p <= 0 || p > 65535) return false;
            port = static_cast<uint16_t>(p);
        }
        return !host.empty();
    }
    const auto colon = spec.rfind(':');
    if (colon != std::string::npos && spec.find(':') == colon) {
        host = spec.substr(0, colon);
        int p = std::atoi(spec.c_str() + colon + 1);
        if (p <= 0 || p > 65535) return false;
        port = static_cast<uint16_t>(p);
    } else {
        host = spec;
    }
    return !host.empty();
}

NetClient::NetClient(NetConfig cfg, std::vector<uint8_t> helloFrame)
    : cfg_(std::move(cfg)), hello_(std::move(helloFrame)), lastConnectedMs_(steadyMs()) {
    makeNonBlockingPipe(netPipe_);
    makeNonBlockingPipe(uiPipe_);
}

NetClient::~NetClient() {
    stop();
    for (int i = 0; i < 2; ++i) {
        if (netPipe_[i] >= 0) ::close(netPipe_[i]);
        if (uiPipe_[i] >= 0) ::close(uiPipe_[i]);
    }
}

void NetClient::wakeNet() { pingPipe(netPipe_[1]); }
void NetClient::notifyUi() { pingPipe(uiPipe_[1]); }
void NetClient::clearNotify() { drainPipe(uiPipe_[0]); }

void NetClient::start() {
    stop_ = false;
    stopRequested_.store(false);
    lastConnectedMs_.store(steadyMs());
    thread_ = std::thread(&NetClient::run, this);
}

void NetClient::stop() {
    stopRequested_.store(true);
    {
        std::lock_guard<std::mutex> lk(mu_);
        stop_ = true;
    }
    cv_.notify_all();
    wakeNet();
    emptyCv_.notify_all();
    if (thread_.joinable()) thread_.join();
}

void NetClient::updateHello(std::vector<uint8_t> helloFrame) {
    std::lock_guard<std::mutex> lk(mu_);
    hello_ = std::move(helloFrame);
}

int64_t NetClient::disconnectedMs() const {
    if (connected_.load()) return 0;
    const int64_t delta = steadyMs() - lastConnectedMs_.load();
    return delta > 0 ? delta : 0;
}

std::vector<InboundCmd> NetClient::drainInbound() {
    std::lock_guard<std::mutex> lk(mu_);
    std::vector<InboundCmd> out;
    out.swap(inbound_);
    return out;
}

void NetClient::enqueue(std::vector<uint8_t> frame) {
    {
        std::lock_guard<std::mutex> lk(mu_);
        if (queue_.size() >= kMaxQueueFrames) queue_.pop_front();
        queue_.push_back(std::move(frame));
    }
    cv_.notify_one();
    wakeNet();
}

bool NetClient::flush(int timeoutMs) {
    std::unique_lock<std::mutex> lk(mu_);
    return emptyCv_.wait_for(lk, std::chrono::milliseconds(timeoutMs), [&] {
        return stop_ || (queue_.empty() && !sending_);
    });
}

bool NetClient::sendAll(int fd, const uint8_t* data, size_t len) {
    size_t off = 0;
    while (off < len) {
        int flags = 0;
#ifdef MSG_NOSIGNAL
        flags = MSG_NOSIGNAL;
#endif
        ssize_t n = ::send(fd, data + off, len - off, flags);
        if (n <= 0) return false;
        off += static_cast<size_t>(n);
    }
    return true;
}

bool NetClient::recvAll(int fd, uint8_t* data, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t n = ::recv(fd, data + off, len - off, 0);
        if (n <= 0) return false;
        off += static_cast<size_t>(n);
    }
    return true;
}

int NetClient::connectRaw(const std::string& host, uint16_t port) {
    if (stopRequested_.load()) return -1;
    addrinfo hints{};
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    char portStr[16];
    std::snprintf(portStr, sizeof(portStr), "%u", static_cast<unsigned>(port));

    addrinfo* res = nullptr;
    if (::getaddrinfo(host.c_str(), portStr, &hints, &res) != 0 || !res) return -1;

    int fd = -1;
    for (addrinfo* p = res; p; p = p->ai_next) {
        if (stopRequested_.load()) break;
        fd = ::socket(p->ai_family, p->ai_socktype, p->ai_protocol);
        if (fd < 0) continue;
        tuneSocket(fd);

        const int flags = ::fcntl(fd, F_GETFL, 0);
        if (flags >= 0) ::fcntl(fd, F_SETFL, flags | O_NONBLOCK);

        int rc = ::connect(fd, p->ai_addr, p->ai_addrlen);
        if (rc == 0) {
            if (flags >= 0) ::fcntl(fd, F_SETFL, flags);
            break;
        }
        if (errno == EINPROGRESS) {
            pollfd pfds[2] = {};
            pfds[0].fd = fd;
            pfds[0].events = POLLOUT;
            pfds[1].fd = netPipe_[0];
            pfds[1].events = POLLIN;
            const nfds_t nfds = (netPipe_[0] >= 0) ? 2 : 1;
            const int64_t deadline = steadyMs() + 3000;
            bool connectedOk = false;
            while (!stopRequested_.load()) {
                const int64_t rem = deadline - steadyMs();
                if (rem <= 0) break;
                int pr = ::poll(pfds, nfds, static_cast<int>(rem));
                if (pr <= 0) break;
                if (nfds == 2 && (pfds[1].revents & POLLIN)) {
                    drainPipe(netPipe_[0]);
                    if (stopRequested_.load()) break;
                }
                if (pfds[0].revents & (POLLOUT | POLLERR | POLLHUP)) {
                    int soErr = 0;
                    socklen_t slen = sizeof(soErr);
                    if (::getsockopt(fd, SOL_SOCKET, SO_ERROR, &soErr, &slen) == 0 && soErr == 0) {
                        connectedOk = true;
                    }
                    break;
                }
            }
            if (connectedOk) {
                if (flags >= 0) ::fcntl(fd, F_SETFL, flags);
                break;
            }
        }
        ::close(fd);
        fd = -1;
    }
    ::freeaddrinfo(res);
    return fd;
}

int NetClient::connectViaSocks5(const std::string& proxyHost, uint16_t proxyPort,
                                const std::string& targetHost, uint16_t targetPort) {
    if (targetHost.size() > 255) return -1;
    int fd = connectRaw(proxyHost, proxyPort);
    if (fd < 0) return -1;

    // 1. Greeting: VER=5, NMETHODS=1, NO AUTH (0x00)
    const uint8_t greet[3] = {0x05, 0x01, 0x00};
    uint8_t greetResp[2] = {};
    if (!sendAll(fd, greet, sizeof(greet)) || !recvAll(fd, greetResp, sizeof(greetResp)) ||
        greetResp[0] != 0x05 || greetResp[1] != 0x00) {
        ::close(fd);
        return -1;
    }

    // 2. CONNECT request using ATYP=DOMAINNAME (0x03) so proxy resolves MagicDNS / hostnames
    std::vector<uint8_t> req;
    req.reserve(7 + targetHost.size());
    req.push_back(0x05);
    req.push_back(0x01);  // CONNECT
    req.push_back(0x00);  // RSV
    req.push_back(0x03);  // DOMAINNAME
    req.push_back(static_cast<uint8_t>(targetHost.size()));
    req.insert(req.end(), targetHost.begin(), targetHost.end());
    req.push_back(static_cast<uint8_t>((targetPort >> 8) & 0xFF));
    req.push_back(static_cast<uint8_t>(targetPort & 0xFF));

    uint8_t respHead[4] = {};
    if (!sendAll(fd, req.data(), req.size()) || !recvAll(fd, respHead, sizeof(respHead)) ||
        respHead[0] != 0x05 || respHead[1] != 0x00) {
        ::close(fd);
        return -1;
    }

    // Drain BND.ADDR + BND.PORT
    size_t skip = 0;
    if (respHead[3] == 0x01) skip = 4 + 2;
    else if (respHead[3] == 0x04) skip = 16 + 2;
    else if (respHead[3] == 0x03) {
        uint8_t dlen = 0;
        if (!recvAll(fd, &dlen, 1)) {
            ::close(fd);
            return -1;
        }
        skip = static_cast<size_t>(dlen) + 2;
    }
    if (skip > 0) {
        std::vector<uint8_t> drain(skip);
        if (!recvAll(fd, drain.data(), drain.size())) {
            ::close(fd);
            return -1;
        }
    }
    return fd;
}

int NetClient::openSocket() {
    if (!cfg_.proxyUrl.empty()) {
        std::string pHost;
        uint16_t pPort = 1080;
        if (parseSocks5Url(cfg_.proxyUrl, pHost, pPort)) {
            return connectViaSocks5(pHost, pPort, cfg_.host, cfg_.port);
        }
    }
    return connectRaw(cfg_.host, cfg_.port);
}

void NetClient::run() {
    int backoffMs = 400;
    while (true) {
        {
            std::lock_guard<std::mutex> lk(mu_);
            if (stop_) break;
        }
        int fd = openSocket();
        if (fd < 0) {
            std::unique_lock<std::mutex> lk(mu_);
            cv_.wait_for(lk, std::chrono::milliseconds(backoffMs), [&] { return stop_; });
            backoffMs = std::min(backoffMs * 2, 4000);
            continue;
        }

        std::vector<uint8_t> helloCopy;
        {
            std::lock_guard<std::mutex> lk(mu_);
            helloCopy = hello_;
        }
        if (!sendAll(fd, helloCopy.data(), helloCopy.size())) {
            ::close(fd);
            std::unique_lock<std::mutex> lk(mu_);
            cv_.wait_for(lk, std::chrono::milliseconds(backoffMs), [&] { return stop_; });
            backoffMs = std::min(backoffMs * 2, 4000);
            continue;
        }

        const int64_t connectedAtMs = steadyMs();
        connected_.store(true);
        everConnected_.store(true);
        lastConnectedMs_.store(connectedAtMs);
        notifyUi();
        std::fprintf(stderr, "[slate] connected to %s:%u%s\n", cfg_.host.c_str(),
                     static_cast<unsigned>(cfg_.port),
                     cfg_.proxyUrl.empty() ? "" : (" via " + cfg_.proxyUrl).c_str());

        bool alive = true;
        std::vector<uint8_t> rxBuf;
        int64_t lastKeepaliveMs = steadyMs();
        while (alive) {
            std::vector<std::vector<uint8_t>> batch;
            bool shouldStop = false;
            {
                std::lock_guard<std::mutex> lk(mu_);
                shouldStop = stop_;
                if (!queue_.empty()) {
                    sending_ = true;
                    while (!queue_.empty() && batch.size() < 64) {
                        batch.push_back(std::move(queue_.front()));
                        queue_.pop_front();
                    }
                }
            }

            bool isKeepaliveOnly = false;
            if (batch.empty()) {
                if (shouldStop) break;
                // Sleep deeply on BOTH socket (inbound / peer FIN) and netPipe_ (new outbound frame / stop)
                // -> 0.0% idle CPU! Only wakes on actual traffic or 8 s keepalive ping.
                pollfd pfds[2] = {};
                pfds[0].fd = fd;
                pfds[0].events = POLLIN | POLLHUP | POLLERR;
                pfds[1].fd = netPipe_[0];
                pfds[1].events = POLLIN;
                const nfds_t nfds = (netPipe_[0] >= 0) ? 2 : 1;
                const int64_t rem = std::max<int64_t>(100, 8000 - (steadyMs() - lastKeepaliveMs));
                int pr = ::poll(pfds, nfds, static_cast<int>(rem));
                drainPipe(netPipe_[0]);

                if (pr > 0 && (pfds[0].revents & (POLLIN | POLLHUP | POLLERR | POLLNVAL))) {
                    std::vector<InboundCmd> freshCmds;
                    if (!pollInbound(fd, rxBuf, freshCmds)) {
                        alive = false;
                        break;
                    }
                    if (!freshCmds.empty()) {
                        {
                            std::lock_guard<std::mutex> lk(mu_);
                            inbound_.insert(inbound_.end(),
                                            std::make_move_iterator(freshCmds.begin()),
                                            std::make_move_iterator(freshCmds.end()));
                        }
                        notifyUi();
                    }
                }
                if (steadyMs() - lastKeepaliveMs >= 8000) {
                    lastKeepaliveMs = steadyMs();
                    batch.push_back({0x1F});
                    isKeepaliveOnly = true;
                } else {
                    continue;
                }
            }

            // Coalesce batch into a single write for minimal packet overhead
            std::vector<uint8_t> wireBuf;
            size_t total = 0;
            for (const auto& f : batch) total += f.size();
            wireBuf.reserve(total);
            for (const auto& f : batch) wireBuf.insert(wireBuf.end(), f.begin(), f.end());

            if (!wireBuf.empty() && !sendAll(fd, wireBuf.data(), wireBuf.size())) {
                alive = false;
                // Put unsent frames back at the front of queue_ so strokes/PenUp are never silently lost!
                if (!isKeepaliveOnly) {
                    std::lock_guard<std::mutex> lk(mu_);
                    for (auto it = batch.rbegin(); it != batch.rend(); ++it) {
                        if (it->size() == 1 && (*it)[0] == 0x1F) continue;
                        if (queue_.size() < kMaxQueueFrames) {
                            queue_.push_front(std::move(*it));
                        }
                    }
                }
            } else {
                lastKeepaliveMs = steadyMs();
            }

            {
                std::lock_guard<std::mutex> lk(mu_);
                sending_ = false;
                if (queue_.empty()) emptyCv_.notify_all();
            }
        }

        const int64_t livedMs = steadyMs() - connectedAtMs;
        if (livedMs >= 1500) {
            backoffMs = 400;
        } else {
            backoffMs = std::min(backoffMs * 2, 4000);
        }
        connected_.store(false);
        lastConnectedMs_.store(steadyMs());
        notifyUi();
        ::close(fd);
        std::fprintf(stderr, "[slate] disconnected\n");
        if (livedMs < 1500 && !stopRequested_.load()) {
            std::unique_lock<std::mutex> lk(mu_);
            cv_.wait_for(lk, std::chrono::milliseconds(backoffMs), [&] { return stop_; });
        }
    }
}

}  // namespace slate
