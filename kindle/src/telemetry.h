#pragma once
// Lightweight Kindle hardware telemetry: battery level, charging state, fb0 rotation.

namespace slate {

struct DeviceTelemetry {
    int batteryPct = -1;  // 0..100, or -1 if unavailable
    bool charging = false;
    int rssiDbm = 0;      // negative dBm, or 0 if unavailable
};

DeviceTelemetry readDeviceTelemetry();
int readFbQuarterTurns();

}  // namespace slate
