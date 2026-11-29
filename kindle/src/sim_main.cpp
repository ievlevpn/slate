// Slate Desktop Simulator (slate-sim).
// Connects to the laptop server over TCP using the exact SLTE v1 wire protocol and
// plays a realistic animated blackboard lecture (pressure-sensitive curves, chalk
// colors, glowing red laser pointer, eraser, undo, and multi-page deck).

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <string>
#include <thread>
#include <vector>

#include "net_client.h"
#include "protocol.h"

namespace {

constexpr double kPi = 3.14159265358979323846;

uint64_t nowMs() {
    using namespace std::chrono;
    return static_cast<uint64_t>(duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count());
}

struct DemoRunner {
    slate::NetClient& client;
    double speed = 1.0;

    void pauseMs(int ms) {
        if (speed <= 0.0) return;
        int actual = static_cast<int>(ms / speed);
        if (actual > 0) std::this_thread::sleep_for(std::chrono::milliseconds(actual));
    }

    void drawPolyline(const std::vector<std::pair<double, double>>& pts, int stepMs = 14,
                      uint8_t flags = 0, double baseP = 0.65) {
        if (pts.empty()) return;
        const size_t n = pts.size();
        for (size_t i = 0; i < n; ++i) {
            const double t = n > 1 ? static_cast<double>(i) / (n - 1) : 0.5;
            // Tapered natural writing pressure envelope (soft entry & release)
            const double taper = std::sin(t * kPi);
            const double p = baseP * (0.45 + 0.55 * std::pow(std::max(0.0, taper), 0.35));
            const auto mtype = (i == 0) ? slate::MsgType::PenDown : slate::MsgType::PenMove;
            client.enqueue(slate::wire::encodePen(mtype, pts[i].first, pts[i].second, p, flags, nowMs()));
            pauseMs(stepMs);
        }
        client.enqueue(slate::wire::encodePen(
            slate::MsgType::PenUp, pts.back().first, pts.back().second, 0.0, flags, nowMs()));
        pauseMs(60);
    }

    void hoverLaserOrbit(double cx, double cy, double rx, double ry, int steps = 55) {
        for (int i = 0; i <= steps; ++i) {
            const double a = (2.0 * kPi * i) / steps - kPi * 0.5;
            const double x = cx + rx * std::cos(a);
            const double y = cy + ry * std::sin(a);
            client.enqueue(slate::wire::encodePen(
                slate::MsgType::PenNear, x, y, 0.0, slate::kFlagButton, nowMs()));
            pauseMs(16);
        }
        client.enqueue(slate::wire::encodePen(slate::MsgType::PenLeave, cx, cy, 0.0, 0, nowMs()));
        pauseMs(120);
    }

    // Simple vector stroke glyph helper for crisp handwritten-style headers
    void drawLetter(char c, double x, double y, double w, double h) {
        auto seg = [&](std::initializer_list<std::pair<double, double>> rel) {
            std::vector<std::pair<double, double>> pts;
            for (auto it = rel.begin(); it != rel.end(); ++it) {
                auto next = std::next(it);
                if (next == rel.end()) {
                    pts.push_back({x + it->first * w, y + it->second * h});
                } else {
                    for (int k = 0; k < 6; ++k) {
                        double t = k / 6.0;
                        double px = it->first + (next->first - it->first) * t;
                        double py = it->second + (next->second - it->second) * t;
                        pts.push_back({x + px * w, y + py * h});
                    }
                }
            }
            drawPolyline(pts, 7);
        };
        switch (c) {
            case 'S': seg({{0.9, 0.15}, {0.5, 0.0}, {0.1, 0.2}, {0.2, 0.45}, {0.8, 0.58}, {0.9, 0.82}, {0.5, 1.0}, {0.08, 0.85}}); break;
            case 'L': seg({{0.15, 0.05}, {0.15, 0.95}, {0.9, 0.95}}); break;
            case 'A': seg({{0.1, 0.95}, {0.5, 0.05}, {0.9, 0.95}}); seg({{0.26, 0.62}, {0.74, 0.62}}); break;
            case 'T': seg({{0.05, 0.08}, {0.95, 0.08}}); seg({{0.5, 0.08}, {0.5, 0.95}}); break;
            case 'E': seg({{0.85, 0.08}, {0.15, 0.08}, {0.15, 0.95}, {0.88, 0.95}}); seg({{0.15, 0.5}, {0.72, 0.5}}); break;
            case 'N': seg({{0.15, 0.95}, {0.15, 0.08}, {0.85, 0.95}, {0.85, 0.08}}); break;
            case '(': seg({{0.7, 0.05}, {0.35, 0.35}, {0.35, 0.65}, {0.7, 0.95}}); break;
            case ')': seg({{0.3, 0.05}, {0.65, 0.35}, {0.65, 0.65}, {0.3, 0.95}}); break;
            case '0': seg({{0.5, 0.05}, {0.15, 0.35}, {0.15, 0.65}, {0.5, 0.95}, {0.85, 0.65}, {0.85, 0.35}, {0.5, 0.05}}); break;
            case '1': seg({{0.3, 0.22}, {0.55, 0.06}, {0.55, 0.95}}); break;
            case ',': seg({{0.5, 0.82}, {0.42, 1.05}}); break;
            default: break;
        }
    }

    void drawWord(const std::string& word, double x, double y, double charW, double charH, double gap) {
        double cx = x;
        for (char c : word) {
            if (c != ' ') drawLetter(c, cx, y, charW, charH);
            cx += charW + gap;
        }
    }

    void runLectureDemo() {
        client.enqueue(slate::wire::encodeDeviceStatus(88, -54, false));

        // Page 1: Title + Gaussian distribution plot + laser pointer highlight
        client.enqueue(slate::wire::encodeSetTool(0, 0, 3.0));  // Primary chalk
        drawWord("SLATE", 0.08, 0.08, 0.038, 0.075, 0.014);

        // Subtle underline in sky blue
        client.enqueue(slate::wire::encodeSetTool(0, 1, 2.2));
        {
            std::vector<std::pair<double, double>> line;
            for (int i = 0; i <= 26; ++i) {
                double t = i / 26.0;
                line.push_back({0.075 + 0.265 * t, 0.175 + 0.004 * std::sin(t * kPi)});
            }
            drawPolyline(line, 9);
        }

        // Coordinate axes (primary chalk)
        client.enqueue(slate::wire::encodeSetTool(0, 0, 2.4));
        {
            std::vector<std::pair<double, double>> xAxis, yAxis;
            for (int i = 0; i <= 32; ++i) xAxis.push_back({0.14 + 0.72 * (i / 32.0), 0.76});
            for (int i = 0; i <= 24; ++i) yAxis.push_back({0.50, 0.80 - 0.52 * (i / 24.0)});
            drawPolyline(xAxis, 9);
            drawPolyline(yAxis, 9);
            // Arrowheads
            drawPolyline({{0.84, 0.745}, {0.865, 0.76}, {0.84, 0.775}}, 10);
            drawPolyline({{0.488, 0.305}, {0.50, 0.275}, {0.512, 0.305}}, 10);
        }

        // Gaussian bell curve in warm gold chalk
        client.enqueue(slate::wire::encodeSetTool(0, 2, 3.6));
        {
            std::vector<std::pair<double, double>> bell;
            for (int i = 0; i <= 72; ++i) {
                double u = -3.2 + 6.4 * (i / 72.0);
                double yVal = std::exp(-0.5 * u * u);
                double sx = 0.50 + (u / 3.4) * 0.34;
                double sy = 0.76 - yVal * 0.42;
                bell.push_back({sx, sy});
            }
            drawPolyline(bell, 12, 0, 0.82);
        }

        // Label "N(0,1)" in mint chalk + warm highlighter sweep underneath it!
        client.enqueue(slate::wire::encodeSetTool(0, 4, 2.6));
        drawWord("N(0,1)", 0.62, 0.32, 0.028, 0.058, 0.010);
        client.enqueue(slate::wire::encodeSetTool(1, 2, 3.2));  // Highlighter (renders BELOW ink!)
        drawPolyline({{0.61, 0.35}, {0.72, 0.35}, {0.84, 0.35}}, 10, 0, 0.7);

        // Draw a stray coral scribble, then erase it with stylus rubber end!
        client.enqueue(slate::wire::encodeSetTool(0, 3, 2.8));
        drawPolyline({{0.18, 0.36}, {0.26, 0.42}, {0.20, 0.46}}, 12);
        pauseMs(350);
        // Flip stylus to rubber end and swipe across the stray mark
        drawPolyline({{0.17, 0.42}, {0.27, 0.41}}, 16, slate::kFlagEraser, 0.5);
        pauseMs(300);

        // Circle the Gaussian peak using the glowing red EMR Laser Pointer!
        hoverLaserOrbit(0.50, 0.36, 0.085, 0.065, 58);

        pauseMs(450);

        // Page 2: Fresh slide with a quick vector pipeline sketch
        client.enqueue(slate::wire::encodeCtrl(slate::MsgType::CtrlPageNew));
        pauseMs(300);
        client.enqueue(slate::wire::encodeSetTool(0, 0, 2.8));
        drawWord("SLATE", 0.08, 0.08, 0.036, 0.072, 0.013);

        // Three boxes connected by arrows
        auto drawBox = [&](double x0, double y0, double w, double h, uint8_t col) {
            client.enqueue(slate::wire::encodeSetTool(0, col, 2.8));
            std::vector<std::pair<double, double>> box;
            auto edge = [&](double ax, double ay, double bx, double by) {
                for (int i = 0; i < 10; ++i) {
                    double t = i / 10.0;
                    box.push_back({ax + (bx - ax) * t, ay + (by - ay) * t});
                }
            };
            edge(x0, y0, x0 + w, y0);
            edge(x0 + w, y0, x0 + w, y0 + h);
            edge(x0 + w, y0 + h, x0, y0 + h);
            edge(x0, y0 + h, x0, y0);
            box.push_back({x0, y0});
            drawPolyline(box, 8);
        };
        drawBox(0.10, 0.40, 0.20, 0.22, 1);  // Kindle
        drawBox(0.40, 0.40, 0.20, 0.22, 2);  // Bridge
        drawBox(0.70, 0.40, 0.20, 0.22, 4);  // Zoom

        // Connecting arrows
        client.enqueue(slate::wire::encodeSetTool(0, 0, 2.4));
        drawPolyline({{0.31, 0.51}, {0.39, 0.51}}, 12);
        drawPolyline({{0.37, 0.49}, {0.39, 0.51}, {0.37, 0.53}}, 10);
        drawPolyline({{0.61, 0.51}, {0.69, 0.51}}, 12);
        drawPolyline({{0.67, 0.49}, {0.69, 0.51}, {0.67, 0.53}}, 10);

        // Return to Page 1 so the Gaussian board is visible at rest
        pauseMs(600);
        client.enqueue(slate::wire::encodeCtrl(slate::MsgType::CtrlPagePrev));
        pauseMs(200);
    }
};

}  // namespace

int main(int argc, char** argv) {
    slate::NetConfig cfg;
    cfg.host = "127.0.0.1";
    cfg.port = 9876;
    double speed = 1.0;
    bool loop = false;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--host" && i + 1 < argc) cfg.host = argv[++i];
        else if (a == "--port" && i + 1 < argc) cfg.port = static_cast<uint16_t>(std::atoi(argv[++i]));
        else if (a == "--fast") speed = 1000.0;
        else if (a == "--speed" && i + 1 < argc) speed = std::atof(argv[++i]);
        else if (a == "--loop") loop = true;
        else if (a == "--demo") {
            // Default action
        } else if (a == "-h" || a == "--help") {
            std::fprintf(stderr, "Usage: %s [--host 127.0.0.1] [--port 9876] [--demo] [--fast] [--loop]\n", argv[0]);
            return 0;
        }
    }

    auto hello = slate::wire::encodeHello(2480, 1860, 4095, true, "Kindle Scribe (Simulator)");
    slate::NetClient client(cfg, std::move(hello));
    client.start();

    // Wait up to 3s for initial TCP connect
    for (int i = 0; i < 60 && !client.connected(); ++i) {
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    if (!client.connected()) {
        std::fprintf(stderr, "[slate-sim] could not connect to %s:%u (is server/slate_server.py running?)\n",
                     cfg.host.c_str(), static_cast<unsigned>(cfg.port));
        client.stop();
        return 1;
    }

    DemoRunner runner{client, speed};
    do {
        runner.runLectureDemo();
        if (loop) {
            runner.pauseMs(1200);
            client.enqueue(slate::wire::encodeCtrl(slate::MsgType::CtrlClear));
        }
    } while (loop);

    client.flush(5000);
    client.stop();
    std::fprintf(stderr, "[slate-sim] demo finished cleanly\n");
    return 0;
}
