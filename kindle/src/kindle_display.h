#pragma once
// Full-screen X11 (with MIT-SHM zero-copy blitting) + FBInk display wrapper
// for Kindle Scribe / Scribe Colorsoft.

#include <cstdint>
#include <vector>

#include "canvas_gfx.h"

struct _XDisplay;
struct _XImage;
typedef struct _XDisplay Display;
typedef unsigned long Window;
typedef struct _XGC* GC;

namespace slate {

enum class RefreshMode {
    Ink,        // WFM_A2 (~100 ms fastest 1-bit ink, zero boxes on pure white)
    Highlight,  // WFM_GL16 (smooth translucent highlighter without 1-bit A2 trails)
    FastUi,     // WFM_DU / GL16 (snappy toolbar button update)
    Quality,    // WFM_GL16 / WFM_GCC16 (crisp dry ink + vibrant Colorsoft colors)
    Full,       // Flashing WFM_GC16 / WFM_GCC16 (clears all ghosting)
};

struct TouchEvent {
    enum class Type { None, Down, Up };
    Type type = Type::None;
    int x = 0, y = 0;
};

class KindleDisplay {
public:
    KindleDisplay();
    ~KindleDisplay();

    KindleDisplay(const KindleDisplay&) = delete;
    KindleDisplay& operator=(const KindleDisplay&) = delete;

    bool ok() const { return dpy_ != nullptr; }
    int width() const { return w_; }
    int height() const { return h_; }
    bool hasColorPanel() const { return hasColorPanel_; }
    Window window() const { return win_; }
    int x11Fd() const;

    void present(const CanvasGfx& gfx, Rect rect, RefreshMode mode);
    std::vector<TouchEvent> pollX11(bool& exposed, bool& resized, bool& closed);

private:
    void initBacking();
    void freeBacking();

    Display* dpy_ = nullptr;
    Window win_ = 0;
    GC gc_ = nullptr;
    _XImage* ximg_ = nullptr;
    bool shmActive_ = false;
    int shmId_ = -1;
    void* shmAddr_ = nullptr;
    void* shmInfo_ = nullptr;  // opaque XShmSegmentInfo*

    int fb_ = -1;
    bool fbOk_ = false;
    bool hasColorPanel_ = false;
    bool x32_ = false;
    int64_t lastColorRefreshMs_ = 0;
    unsigned long rmask_ = 0, gmask_ = 0, bmask_ = 0;
    int horiOrigin_ = 0, vertOrigin_ = 0, vertOffset_ = 0;

    int w_ = 1860, h_ = 2480;
    uint8_t* pix8Ptr_ = nullptr;
    uint32_t* pix32Ptr_ = nullptr;
    int strideBytes_ = 0;
    std::vector<uint8_t> fallback8_;
    std::vector<uint32_t> fallback32_;
    std::vector<uint8_t> packedRgb_;
};

}  // namespace slate
