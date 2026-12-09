#include "kindle_display.h"

#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XShm.h>
#include <fbink.h>
#include <linux/fb.h>
#include <sys/ioctl.h>
#include <sys/ipc.h>
#include <sys/shm.h>
#include <unistd.h>

#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstring>

namespace slate {

namespace {

int64_t dispSteadyMs() {
    using namespace std::chrono;
    return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

int maskShift(unsigned long mask) {
    if (mask == 0) return 0;
    int s = 0;
    while ((mask & 1UL) == 0) {
        mask >>= 1;
        ++s;
    }
    return s;
}

int gShmErr = 0;
int onShmErr(Display*, XErrorEvent*) {
    gShmErr = 1;
    return 0;
}

volatile sig_atomic_t gStylusFb = -1;
constexpr unsigned long kMxcfbSetStylusMode = 0x4004464cu;  // _IOW('F', 0x4C, uint32_t)

}  // namespace

void KindleDisplay::emergencyOff() {
    const int fb = gStylusFb;
    if (fb >= 0) {
        gStylusFb = -1;
        uint32_t mode = 0;
        ::ioctl(fb, kMxcfbSetStylusMode, &mode);
    }
}

KindleDisplay::KindleDisplay() {
    dpy_ = XOpenDisplay(nullptr);
    if (!dpy_) {
        std::fprintf(stderr, "[slate] error: XOpenDisplay failed (is DISPLAY=:0 set?)\n");
        return;
    }

    fb_ = fbink_open();
    FBInkConfig cfg{};
    cfg.is_quiet = true;
    if (fb_ >= 0 && fbink_init(fb_, &cfg) >= 0) {
        fbOk_ = true;
        FBInkState st{};
        fbink_get_state(&cfg, &st);
        hasColorPanel_ = st.has_color_panel;
        isMtk_ = st.is_mtk;
        fbInverted_ = st.inverted_grayscale;
        deviceName_ = st.device_name;
        horiOrigin_ = st.view_hori_origin;
        vertOrigin_ = st.view_vert_origin;
        vertOffset_ = st.view_vert_offset;
        viewW_ = static_cast<int>(st.view_width);
        viewH_ = static_cast<int>(st.view_height);
        std::fprintf(stderr, "[slate] FBInk: %s (%s) %ux%u color=%d mtk=%d\n",
                     st.device_name, st.device_codename, st.view_width, st.view_height,
                     hasColorPanel_ ? 1 : 0, isMtk_ ? 1 : 0);
    }

    const int scr = DefaultScreen(dpy_);
    Visual* vis = DefaultVisual(dpy_, scr);
    const int depth = DefaultDepth(dpy_, scr);
    rmask_ = vis->red_mask;
    gmask_ = vis->green_mask;
    bmask_ = vis->blue_mask;
    x32_ = (depth >= 24 && vis->c_class == TrueColor &&
            ((rmask_ | gmask_ | bmask_) == 0xffffff));

    w_ = DisplayWidth(dpy_, scr);
    h_ = DisplayHeight(dpy_, scr);
    win_ = XCreateSimpleWindow(dpy_, RootWindow(dpy_, scr), 0, 0, w_, h_, 0, 0, WhitePixel(dpy_, scr));

    // Allow all orientations (U/R/L/D) so turning the Scribe sideways or tapping Rotate works natively!
    XStoreName(dpy_, win_, "L:A_N:application_PC:N_ID:org.slate.kindle_O:URLD");
    XSelectInput(dpy_, win_,
                 ExposureMask | StructureNotifyMask | ButtonPressMask | ButtonReleaseMask | KeyPressMask);
    XMapWindow(dpy_, win_);
    gc_ = XCreateGC(dpy_, win_, 0, nullptr);
    XFlush(dpy_);

    for (int i = 0; i < 20; ++i) {
        if (XPending(dpy_) > 0) {
            XEvent ev;
            XNextEvent(dpy_, &ev);
            if (ev.type == ConfigureNotify && ev.xconfigure.width > 0 && ev.xconfigure.height > 0) {
                w_ = ev.xconfigure.width;
                h_ = ev.xconfigure.height;
            }
            if (ev.type == MapNotify) break;
        } else {
            ::usleep(10000);
        }
    }

    updateOrigin();
    initBacking();
    std::fprintf(stderr, "[slate] X11 window 0x%lx ready (%dx%d at %d,%d, depth=%d, x32=%d, shm=%d)\n",
                 win_, w_, h_, originX_, originY_, depth, x32_ ? 1 : 0, shmActive_ ? 1 : 0);
}

KindleDisplay::~KindleDisplay() {
    closeWindow();
    if (fb_ >= 0) {
        fbink_close(fb_);
        fb_ = -1;
    }
}

void KindleDisplay::closeWindow() {
    endStylusMode();
    freeBacking();
    if (dpy_) {
        if (gc_) {
            XFreeGC(dpy_, gc_);
            gc_ = nullptr;
        }
        if (win_) {
            XUnmapWindow(dpy_, win_);
            XDestroyWindow(dpy_, win_);
            win_ = 0;
        }
        XSync(dpy_, False);
        XCloseDisplay(dpy_);
        dpy_ = nullptr;
    }
}

void KindleDisplay::updateOrigin() {
    originX_ = 0;
    originY_ = 0;
    if (!dpy_ || !win_) return;
    Window child = 0;
    int nx = 0, ny = 0;
    if (XTranslateCoordinates(dpy_, win_, RootWindow(dpy_, DefaultScreen(dpy_)), 0, 0, &nx, &ny, &child)) {
        originX_ = nx;
        originY_ = ny;
    }
}

void KindleDisplay::initDirectFb() {
    fbPtr_ = nullptr;
    fbSize_ = 0;
    fbLineLen_ = 0;
    fbBpp_ = 0;
    fbXres_ = fbYres_ = 0;
    fbRShift_ = 16;
    fbGShift_ = 8;
    fbBShift_ = 0;
    fbAlphaMask_ = 0;
    if (!fbOk_ || fb_ < 0 || !isMtk_) return;
    size_t sz = 0;
    unsigned char* p = fbink_get_fb_pointer(fb_, &sz);
    if (!p || sz == 0) return;
    struct fb_var_screeninfo vinfo {};
    struct fb_fix_screeninfo finfo {};
    fbink_get_fb_info(&vinfo, &finfo);
    if ((vinfo.bits_per_pixel != 32 && vinfo.bits_per_pixel != 8) || finfo.line_length == 0) return;
    if (vinfo.bits_per_pixel == 8 && fbInverted_) return;
    const size_t panOff =
        static_cast<size_t>(vinfo.yoffset) * finfo.line_length +
        static_cast<size_t>(vinfo.xoffset) * (vinfo.bits_per_pixel / 8);
    const size_t needed = panOff + static_cast<size_t>(finfo.line_length) * vinfo.yres;
    if (needed > sz) return;
    fbPtr_ = p + panOff;
    fbSize_ = sz - panOff;
    fbLineLen_ = static_cast<int>(finfo.line_length);
    fbBpp_ = static_cast<int>(vinfo.bits_per_pixel);
    fbXres_ = static_cast<int>(vinfo.xres);
    fbYres_ = static_cast<int>(vinfo.yres);
    fbRShift_ = vinfo.red.offset;
    fbGShift_ = vinfo.green.offset;
    fbBShift_ = vinfo.blue.offset;
    fbAlphaMask_ =
        vinfo.transp.length ? (((1u << vinfo.transp.length) - 1u) << vinfo.transp.offset) : 0u;
    std::fprintf(stderr, "[slate] direct fb0 ready (%dx%d, %d bpp, stride %d, rgb %u/%u/%u)\n",
                 fbXres_, fbYres_, fbBpp_, fbLineLen_, fbRShift_, fbGShift_, fbBShift_);
}

bool KindleDisplay::canDirectFb(Rect r) const {
    if (!fbPtr_) return false;
    if ((w_ > h_) != (fbXres_ > fbYres_)) return false;
    return originX_ + r.x >= 0 && originY_ + r.y >= 0 &&
           originX_ + r.x + r.w <= fbXres_ && originY_ + r.y + r.h <= fbYres_;
}

void KindleDisplay::blitDirectFb(const CanvasGfx& gfx, Rect r) {
    const uint8_t* src = gfx.rgbData();
    const int srcW = gfx.width();
    const int dstX0 = r.x + originX_;
    const int dstY0 = r.y + originY_;
    if (fbBpp_ == 32) {
        const uint32_t aMask = fbAlphaMask_;
        const bool mono = !hasColorPanel_;
        for (int row = 0; row < r.h; ++row) {
            const uint8_t* srow = src + (static_cast<size_t>(r.y + row) * srcW + r.x) * 3;
            uint32_t* drow =
                reinterpret_cast<uint32_t*>(fbPtr_ + static_cast<size_t>(dstY0 + row) * fbLineLen_) + dstX0;
            if (mono) {
                for (int x = 0; x < r.w; ++x) {
                    const uint32_t g =
                        (77u * srow[x * 3 + 0] + 150u * srow[x * 3 + 1] + 29u * srow[x * 3 + 2]) >> 8;
                    drow[x] = (g << fbRShift_) | (g << fbGShift_) | (g << fbBShift_) | aMask;
                }
            } else {
                for (int x = 0; x < r.w; ++x) {
                    drow[x] = (static_cast<uint32_t>(srow[x * 3 + 0]) << fbRShift_) |
                              (static_cast<uint32_t>(srow[x * 3 + 1]) << fbGShift_) |
                              (static_cast<uint32_t>(srow[x * 3 + 2]) << fbBShift_) | aMask;
                }
            }
        }
    } else if (fbBpp_ == 8) {
        for (int row = 0; row < r.h; ++row) {
            const uint8_t* srow = src + (static_cast<size_t>(r.y + row) * srcW + r.x) * 3;
            uint8_t* drow = fbPtr_ + static_cast<size_t>(dstY0 + row) * fbLineLen_ + dstX0;
            for (int x = 0; x < r.w; ++x) {
                drow[x] = static_cast<uint8_t>(
                    (77 * srow[x * 3 + 0] + 150 * srow[x * 3 + 1] + 29 * srow[x * 3 + 2]) >> 8);
            }
        }
    }
}

void KindleDisplay::enableMtkStylusMode() {
    stylusSupported_ = false;
    if (!fbOk_ || fb_ < 0 || !isMtk_) return;
    initDirectFb();
    const int rc = fbink_mtk_toggle_pen_mode(fb_, true);
    if (rc >= 0) {
        fbink_mtk_toggle_pen_mode(fb_, false);
        stylusSupported_ = true;
        std::fprintf(stderr, "[slate] MTK hardware stylus mode enabled%s\n",
                     fbPtr_ ? " (direct fb0)" : " (X11)");
    }
}

void KindleDisplay::setStylusStroke(bool active) {
    if (!stylusSupported_) return;
    stylusStrokeWanted_ = active;
    if (!active && (stylusModeActive_ || !stylusXDirty_.empty())) endStylusMode();
}

void KindleDisplay::setOrientation(bool landscape) {
    if (!dpy_ || !win_) return;
    // lab126 winmgr rotates our window when the title's O: field changes, then sends ConfigureNotify.
    const char* title = landscape
                            ? "L:A_N:application_PC:N_ID:org.slate.kindle_O:LR"
                            : "L:A_N:application_PC:N_ID:org.slate.kindle_O:U";
    XStoreName(dpy_, win_, title);
    XFlush(dpy_);
}

bool KindleDisplay::reinitFb() {
    if (!fbOk_ || fb_ < 0) return false;
    const int oldW = viewW_;
    const int oldH = viewH_;
    FBInkConfig cfg{};
    cfg.is_quiet = true;
    const int rc = fbink_reinit(fb_, &cfg);
    (void)rc;
    FBInkState st{};
    fbink_get_state(&cfg, &st);
    fbInverted_ = st.inverted_grayscale;
    horiOrigin_ = st.view_hori_origin;
    vertOrigin_ = st.view_vert_origin;
    vertOffset_ = st.view_vert_offset;
    viewW_ = static_cast<int>(st.view_width);
    viewH_ = static_cast<int>(st.view_height);
    if (stylusSupported_) initDirectFb();
    return (viewW_ != oldW || viewH_ != oldH);
}

void KindleDisplay::beginStylusMode() {
    if (stylusModeActive_ || !stylusSupported_ || fb_ < 0) return;
    if (fbink_mtk_toggle_pen_mode(fb_, true) >= 0) {
        stylusModeActive_ = true;
        gStylusFb = fb_;
    } else {
        stylusSupported_ = false;
    }
}

void KindleDisplay::endStylusMode() {
    if (stylusModeActive_) {
        gStylusFb = -1;
        if (fb_ >= 0) fbink_mtk_toggle_pen_mode(fb_, false);
        stylusModeActive_ = false;
    }
    if (!stylusXDirty_.empty() && dpy_ && win_ && ximg_) {
        const Rect sr = stylusXDirty_.clipped(w_, h_);
        if (!sr.empty()) {
            if (shmActive_) {
                XShmPutImage(dpy_, win_, gc_, ximg_, sr.x, sr.y, sr.x, sr.y, sr.w, sr.h, False);
            } else {
                XPutImage(dpy_, win_, gc_, ximg_, sr.x, sr.y, sr.x, sr.y, sr.w, sr.h);
            }
            XSync(dpy_, False);
        }
        stylusXDirty_ = {};
    }
}

int KindleDisplay::x11Fd() const {
    return dpy_ ? ConnectionNumber(dpy_) : -1;
}

void KindleDisplay::freeBacking() {
    if (shmActive_ && dpy_ && shmInfo_) {
        auto* info = static_cast<XShmSegmentInfo*>(shmInfo_);
        XShmDetach(dpy_, info);
        XSync(dpy_, False);
    }
    if (ximg_) {
        ximg_->data = nullptr;
        XDestroyImage(ximg_);
        ximg_ = nullptr;
    }
    if (shmAddr_) {
        ::shmdt(shmAddr_);
        shmAddr_ = nullptr;
    }
    if (shmInfo_) {
        delete static_cast<XShmSegmentInfo*>(shmInfo_);
        shmInfo_ = nullptr;
    }
    shmActive_ = false;
    shmId_ = -1;
    pix8Ptr_ = nullptr;
    pix32Ptr_ = nullptr;
    fallback8_.clear();
    fallback32_.clear();
}

void KindleDisplay::initBacking() {
    freeBacking();
    const int scr = DefaultScreen(dpy_);
    Visual* vis = DefaultVisual(dpy_, scr);
    const int depth = x32_ ? DefaultDepth(dpy_, scr) : 8;

    // Try MIT-SHM first for zero-copy, sub-millisecond dirty-rect blitting
    if (XShmQueryExtension(dpy_)) {
        auto* info = new XShmSegmentInfo{};
        XImage* img = XShmCreateImage(dpy_, vis, depth, ZPixmap, nullptr, info, w_, h_);
        if (img) {
            img->byte_order = LSBFirst;
            const size_t bytes = static_cast<size_t>(img->bytes_per_line) * img->height;
            info->shmid = ::shmget(IPC_PRIVATE, bytes, IPC_CREAT | 0600);
            if (info->shmid >= 0) {
                void* addr = ::shmat(info->shmid, nullptr, 0);
                if (addr != reinterpret_cast<void*>(-1)) {
                    info->shmaddr = img->data = static_cast<char*>(addr);
                    info->readOnly = False;
                    XSync(dpy_, False);
                    gShmErr = 0;
                    XErrorHandler old = XSetErrorHandler(onShmErr);
                    const bool ok = XShmAttach(dpy_, info) && (XSync(dpy_, False), !gShmErr);
                    XSetErrorHandler(old);
                    ::shmctl(info->shmid, IPC_RMID, nullptr);
                    if (ok) {
                        ximg_ = img;
                        shmInfo_ = info;
                        shmAddr_ = addr;
                        shmId_ = info->shmid;
                        shmActive_ = true;
                        strideBytes_ = img->bytes_per_line;
                        std::memset(addr, 0xff, bytes);
                        if (x32_) pix32Ptr_ = reinterpret_cast<uint32_t*>(addr);
                        else pix8Ptr_ = reinterpret_cast<uint8_t*>(addr);
                        return;
                    }
                    ::shmdt(addr);
                } else {
                    ::shmctl(info->shmid, IPC_RMID, nullptr);
                }
            }
            img->data = nullptr;
            XDestroyImage(img);
        }
        delete info;
    }

    // Plain XPutImage fallback
    if (x32_) {
        fallback32_.assign(static_cast<size_t>(w_) * h_, 0x00ffffffU);
        ximg_ = XCreateImage(dpy_, vis, depth, ZPixmap, 0,
                             reinterpret_cast<char*>(fallback32_.data()), w_, h_, 32, w_ * 4);
        if (ximg_) ximg_->byte_order = LSBFirst;
        pix32Ptr_ = fallback32_.data();
        strideBytes_ = w_ * 4;
    } else {
        fallback8_.assign(static_cast<size_t>(w_) * h_, 0xff);
        ximg_ = XCreateImage(dpy_, vis, 8, ZPixmap, 0,
                             reinterpret_cast<char*>(fallback8_.data()), w_, h_, 8, w_);
        pix8Ptr_ = fallback8_.data();
        strideBytes_ = w_;
    }
}

void KindleDisplay::present(const CanvasGfx& gfx, Rect rect, RefreshMode mode) {
    if (!dpy_ || !ximg_) return;
    rect = rect.clipped(std::min(w_, gfx.width()), std::min(h_, gfx.height()));
    if (rect.empty()) return;

    const int64_t t0 = dispSteadyMs();
    const uint8_t* src = gfx.rgbData();
    const int srcW = gfx.width();

    if (x32_) {
        const int rs = maskShift(rmask_), gs = maskShift(gmask_), bs = maskShift(bmask_);
        const int rowU32 = strideBytes_ / 4;
        for (int y = rect.y; y < rect.y + rect.h; ++y) {
            const uint8_t* srow = src + (static_cast<size_t>(y) * srcW + rect.x) * 3;
            uint32_t* drow = pix32Ptr_ + static_cast<size_t>(y) * rowU32 + rect.x;
            for (int x = 0; x < rect.w; ++x) {
                drow[x] = (static_cast<uint32_t>(srow[x * 3 + 0]) << rs) |
                          (static_cast<uint32_t>(srow[x * 3 + 1]) << gs) |
                          (static_cast<uint32_t>(srow[x * 3 + 2]) << bs);
            }
        }
    } else {
        for (int y = rect.y; y < rect.y + rect.h; ++y) {
            const uint8_t* srow = src + (static_cast<size_t>(y) * srcW + rect.x) * 3;
            uint8_t* drow = pix8Ptr_ + static_cast<size_t>(y) * strideBytes_ + rect.x;
            for (int x = 0; x < rect.w; ++x) {
                drow[x] = static_cast<uint8_t>((77 * srow[x * 3 + 0] + 150 * srow[x * 3 + 1] + 29 * srow[x * 3 + 2]) >> 8);
            }
        }
    }

    if (fbOk_ && viewW_ > 0 && viewH_ > 0 && ((w_ > h_) != (viewW_ > viewH_))) {
        reinitFb();
    }

    auto safeRefresh = [&](int left, int top, int rw, int rh, const FBInkConfig& rcfg) {
        if (viewW_ > 0 && viewH_ > 0) {
            if (left < 0) { rw += left; left = 0; }
            if (top < 0) { rh += top; top = 0; }
            if (left + rw > viewW_) rw = viewW_ - left;
            if (top + rh > viewH_) rh = viewH_ - top;
            if (rw <= 0 || rh <= 0) return;
        }
        fbink_refresh(fb_, static_cast<uint32_t>(top), static_cast<uint32_t>(left),
                      static_cast<uint32_t>(rw), static_cast<uint32_t>(rh), &rcfg);
    };

    // Fast path for live ink on MTK Kindles (Scribe / Scribe Colorsoft): write straight to
    // mmap(/dev/fb0) and trigger a non-colliding WFM_DU refresh with ZERO X11 round-trip
    // (eliminates Xorg double-updates & LUT queue stalls during fast continuous writing!).
    if (mode == RefreshMode::Ink && stylusSupported_ && stylusStrokeWanted_) {
        if (!stylusModeActive_) beginStylusMode();
        if (stylusModeActive_ && canDirectFb(rect)) {
            blitDirectFb(gfx, rect);
            stylusXDirty_.unite(rect);
            FBInkConfig rcfg{};
            rcfg.is_quiet = true;
            rcfg.wfm_mode = WFM_DU;
            safeRefresh(rect.x + originX_, rect.y + originY_, rect.w, rect.h, rcfg);
            lastPresentMs_ = dispSteadyMs() - t0;
            return;
        }
    } else if (stylusModeActive_ || !stylusXDirty_.empty()) {
        endStylusMode();
    }

    const bool colored = hasColorPanel_ && gfx.regionHasColor(rect);

    // Never stall fast live Ink or FastUi on fbink_wait_for_complete (eliminates first-stroke delay!).
    // Only wait before a new full/quality color update if another color update ran < 450 ms ago.
    if (fbOk_ && (mode == RefreshMode::Quality || mode == RefreshMode::Full) &&
        lastColorRefreshMs_ > 0 && (dispSteadyMs() - lastColorRefreshMs_ < 450)) {
        fbink_wait_for_complete(fb_, LAST_MARKER);
    }

    if (shmActive_) {
        XShmPutImage(dpy_, win_, gc_, ximg_, rect.x, rect.y, rect.x, rect.y, rect.w, rect.h, False);
    } else {
        XPutImage(dpy_, win_, gc_, ximg_, rect.x, rect.y, rect.x, rect.y, rect.w, rect.h);
    }
    XSync(dpy_, False);

    if (!fbOk_) {
        lastPresentMs_ = dispSteadyMs() - t0;
        return;
    }

    if (colored && !x32_ && mode != RefreshMode::Ink) {
        packedRgb_.resize(static_cast<size_t>(rect.w) * rect.h * 3);
        for (int y = 0; y < rect.h; ++y) {
            std::memcpy(packedRgb_.data() + static_cast<size_t>(y) * rect.w * 3,
                        src + (static_cast<size_t>(rect.y + y) * srcW + rect.x) * 3,
                        static_cast<size_t>(rect.w) * 3);
        }
        FBInkConfig rawCfg{};
        rawCfg.is_quiet = true;
        rawCfg.no_refresh = true;
        rawCfg.ignore_alpha = true;
        const short fx = static_cast<short>(rect.x + originX_ - horiOrigin_);
        const short fy = static_cast<short>(rect.y + originY_ - (vertOrigin_ - vertOffset_));
        fbink_print_raw_data(fb_, packedRgb_.data(), rect.w, rect.h, packedRgb_.size(), fx, fy, &rawCfg);
    }

    FBInkConfig rcfg{};
    rcfg.is_quiet = true;
    switch (mode) {
        case RefreshMode::Ink:
            // On MTK Kindles (all Scribes), WFM_DU is cleaner and avoids A2 quantization artefacts.
            rcfg.wfm_mode = isMtk_ ? WFM_DU : WFM_A2;
            break;
        case RefreshMode::Highlight:
            rcfg.wfm_mode = WFM_GL16;
            break;
        case RefreshMode::FastUi:
            // Always use WFM_GL16 for UI refreshes: WFM_DU skips non-pure-B&W gray levels (1..14)
            // on B&W Scribe, which leaves toolbar buttons blank white when switching tools!
            rcfg.wfm_mode = WFM_GL16;
            break;
        case RefreshMode::Quality:
            rcfg.wfm_mode = colored ? WFM_GCC16 : WFM_GL16;
            break;
        case RefreshMode::Full:
            rcfg.wfm_mode = colored ? WFM_GCC16 : WFM_GC16;
            rcfg.is_flashing = true;
            break;
    }
    safeRefresh(rect.x + originX_, rect.y + originY_, rect.w, rect.h, rcfg);
    if (colored && (mode == RefreshMode::Quality || mode == RefreshMode::Full)) {
        lastColorRefreshMs_ = dispSteadyMs();
    }
    lastPresentMs_ = dispSteadyMs() - t0;
}

bool KindleDisplay::hasPendingX11() const {
    return dpy_ != nullptr && XEventsQueued(dpy_, QueuedAlready) > 0;
}

std::vector<TouchEvent> KindleDisplay::pollX11(bool& exposed, bool& resized, bool& closed) {
    std::vector<TouchEvent> out;
    if (!dpy_) return out;
    while (XPending(dpy_) > 0) {
        XEvent ev;
        XNextEvent(dpy_, &ev);
        if (ev.type == Expose && ev.xexpose.count == 0) {
            exposed = true;
        } else if (ev.type == ConfigureNotify) {
            if (ev.xconfigure.width > 0 && ev.xconfigure.height > 0 &&
                (ev.xconfigure.width != w_ || ev.xconfigure.height != h_)) {
                endStylusMode();
                stylusStrokeWanted_ = false;
                lastColorRefreshMs_ = 0;
                w_ = ev.xconfigure.width;
                h_ = ev.xconfigure.height;
                updateOrigin();
                reinitFb();
                initBacking();
                resized = true;
            } else {
                updateOrigin();
            }
        } else if (ev.type == ButtonPress) {
            out.push_back({TouchEvent::Type::Down, ev.xbutton.x, ev.xbutton.y});
        } else if (ev.type == ButtonRelease) {
            out.push_back({TouchEvent::Type::Up, ev.xbutton.x, ev.xbutton.y});
        } else if (ev.type == DestroyNotify) {
            closed = true;
        }
    }
    return out;
}

}  // namespace slate
