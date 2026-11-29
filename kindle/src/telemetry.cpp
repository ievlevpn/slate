#include "telemetry.h"

#include <dirent.h>

#include <cstdio>
#include <cstring>
#include <string>

namespace slate {

namespace {

bool readIntFile(const std::string& path, int& out) {
    FILE* f = std::fopen(path.c_str(), "r");
    if (!f) return false;
    bool ok = std::fscanf(f, "%d", &out) == 1;
    std::fclose(f);
    return ok;
}

bool readStrFile(const std::string& path, std::string& out) {
    FILE* f = std::fopen(path.c_str(), "r");
    if (!f) return false;
    char buf[128] = "";
    bool ok = std::fgets(buf, sizeof(buf), f) != nullptr;
    std::fclose(f);
    if (!ok) return false;
    size_t n = std::strlen(buf);
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ')) --n;
    out.assign(buf, n);
    return true;
}

}  // namespace

DeviceTelemetry readDeviceTelemetry() {
    DeviceTelemetry t;
    DIR* d = ::opendir("/sys/class/power_supply");
    if (d) {
        while (dirent* e = ::readdir(d)) {
            if (e->d_name[0] == '.') continue;
            std::string base = std::string("/sys/class/power_supply/") + e->d_name;
            std::string type;
            if (readStrFile(base + "/type", type) && type != "Battery") continue;
            int cap = -1;
            if (readIntFile(base + "/capacity", cap) && cap >= 0 && cap <= 100) {
                t.batteryPct = cap;
                std::string st;
                if (readStrFile(base + "/status", st)) {
                    t.charging = (st == "Charging" || st == "Full");
                }
                break;
            }
        }
        ::closedir(d);
    }
    return t;
}

int readFbQuarterTurns() {
    FILE* f = std::fopen("/sys/class/graphics/fb0/rotate", "r");
    if (!f) return 0;
    int r = 3;
    int turns = 0;
    if (std::fscanf(f, "%d", &r) == 1) {
        turns = ((3 - r) % 4 + 4) % 4;
    }
    std::fclose(f);
    return turns;
}

}  // namespace slate
