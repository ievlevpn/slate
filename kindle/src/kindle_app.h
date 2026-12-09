#pragma once
// Native full-screen Kindle Scribe Canvas App (default mode).
// Combines X11 + FBInk (Colorsoft RGB + fast A2/DU) + hardware WetInk + full
// 5-tool Kindle toolbox + bi-directional sync with the Mac Slate server.

#include <string>

#include "net_client.h"

namespace slate {

struct AppOptions {
    NetConfig net;
    std::string deviceLabel = "Kindle Scribe";
    std::string forcedPenDevice;
    bool rawPen = true;
    bool allowWetInk = true;
    bool keepAwake = true;
    bool doubleClickUndo = false;
    int disconnectTimeoutSec = 30;
    int idleTimeoutSec = 1200;
};

// Runs the native full-screen X11 + WetInk canvas app until user taps Close (X),
// presses the Kindle power button, or hits a battery/signal exit condition.
int runKindleApp(const AppOptions& opts);

}  // namespace slate
