#pragma once
// SLTE v1 binary wire encoder (see protocol/SPEC.md).
// Header-only, little-endian, zero external dependencies.

#include <algorithm>
#include <cstdint>
#include <string>
#include <vector>

namespace slate {

constexpr uint8_t kProtoVersion = 1;

enum class MsgType : uint8_t {
    PenNear = 0x01,
    PenDown = 0x02,
    PenMove = 0x03,
    PenUp = 0x04,
    PenLeave = 0x05,

    CtrlUndo = 0x10,
    CtrlRedo = 0x11,
    CtrlClear = 0x12,
    CtrlPageNext = 0x13,
    CtrlPagePrev = 0x14,
    CtrlPageNew = 0x15,
    CtrlPing = 0x1F,

    SetTool = 0x20,
    SetCanvas = 0x21,
    DeviceStatus = 0x22,
    SetTemplate = 0x23,
    SnapStroke = 0x24,
    MoveStrokes = 0x25,
    PageGoto = 0x26,
    PageDelete = 0x27,
    ReqOverview = 0x28,
    EditStrokes = 0x29,
    SyncPage = 0x30,
    SyncBackdrop = 0x31,
    SyncOverview = 0x32,
};

constexpr uint8_t kFlagEraser = 0x01;
constexpr uint8_t kFlagButton = 0x02;
constexpr uint8_t kFlagCharging = 0x01;
constexpr uint8_t kFlagHelloShadow = 0x01;
constexpr uint8_t kFlagHelloColor = 0x02;

namespace wire {

inline void putU16(std::vector<uint8_t>& out, uint16_t v) {
    out.push_back(static_cast<uint8_t>(v & 0xFF));
    out.push_back(static_cast<uint8_t>((v >> 8) & 0xFF));
}

inline void putU64(std::vector<uint8_t>& out, uint64_t v) {
    for (int i = 0; i < 8; ++i) {
        out.push_back(static_cast<uint8_t>((v >> (i * 8)) & 0xFF));
    }
}

inline uint16_t normU16(double unit) {
    const double c = std::clamp(unit, 0.0, 1.0);
    return static_cast<uint16_t>(c * 65535.0 + 0.5);
}

inline std::vector<uint8_t> encodeHello(uint16_t width, uint16_t height, uint16_t maxPressure,
                                        bool shadowMode, const std::string& deviceName,
                                        bool colorPanel = false) {
    std::string name = deviceName.substr(0, 128);
    std::vector<uint8_t> buf;
    buf.reserve(14 + name.size());
    buf.push_back('S');
    buf.push_back('L');
    buf.push_back('T');
    buf.push_back('E');
    buf.push_back(kProtoVersion);
    uint8_t flags = 0;
    if (shadowMode) flags |= kFlagHelloShadow;
    if (colorPanel) flags |= kFlagHelloColor;
    buf.push_back(flags);
    putU16(buf, width);
    putU16(buf, height);
    putU16(buf, maxPressure);
    putU16(buf, static_cast<uint16_t>(name.size()));
    buf.insert(buf.end(), name.begin(), name.end());
    return buf;
}

inline std::vector<uint8_t> encodePen(MsgType type, double nx, double ny, double np,
                                      uint8_t flags, uint64_t t_ms) {
    std::vector<uint8_t> buf;
    buf.reserve(16);
    buf.push_back(static_cast<uint8_t>(type));
    putU16(buf, normU16(nx));
    putU16(buf, normU16(ny));
    putU16(buf, normU16(np));
    buf.push_back(flags);
    putU64(buf, t_ms);
    return buf;
}

inline std::vector<uint8_t> encodeCtrl(MsgType type) {
    return {static_cast<uint8_t>(type)};
}

inline std::vector<uint8_t> encodeSetTool(uint8_t toolId, uint8_t colorIdx, double width) {
    const int w10 = std::clamp(static_cast<int>(width * 10.0 + 0.5), 5, 250);
    return {
        static_cast<uint8_t>(MsgType::SetTool),
        toolId,
        colorIdx,
        static_cast<uint8_t>(w10),
    };
}

inline std::vector<uint8_t> encodeSetCanvas(uint16_t width, uint16_t height) {
    std::vector<uint8_t> buf;
    buf.reserve(5);
    buf.push_back(static_cast<uint8_t>(MsgType::SetCanvas));
    putU16(buf, width);
    putU16(buf, height);
    return buf;
}

inline std::vector<uint8_t> encodeDeviceStatus(int batteryPct, int rssiDbm, bool charging) {
    const uint8_t batt = (batteryPct >= 0 && batteryPct <= 100)
                             ? static_cast<uint8_t>(batteryPct)
                             : static_cast<uint8_t>(255);
    const int8_t rssi = static_cast<int8_t>(std::clamp(rssiDbm, -127, 0));
    const uint8_t flags = charging ? kFlagCharging : 0;
    return {
        static_cast<uint8_t>(MsgType::DeviceStatus),
        batt,
        static_cast<uint8_t>(rssi),
        flags,
    };
}

inline std::vector<uint8_t> encodeSetTemplate(uint8_t templateId) {
    return {static_cast<uint8_t>(MsgType::SetTemplate), templateId};
}

template <typename PtT>
inline std::vector<uint8_t> encodeSnapStroke(const std::vector<PtT>& pts) {
    const uint16_t cnt = static_cast<uint16_t>(std::min<size_t>(pts.size(), 4096));
    std::vector<uint8_t> buf;
    buf.reserve(3 + static_cast<size_t>(cnt) * 6);
    buf.push_back(static_cast<uint8_t>(MsgType::SnapStroke));
    putU16(buf, cnt);
    for (uint16_t i = 0; i < cnt; ++i) {
        putU16(buf, normU16(pts[i].nx));
        putU16(buf, normU16(pts[i].ny));
        putU16(buf, normU16(pts[i].p));
    }
    return buf;
}

inline std::vector<uint8_t> encodeMoveStrokes(float dx, float dy, const std::vector<uint16_t>& indices) {
    const int16_t qx = static_cast<int16_t>(std::clamp(static_cast<int>(dx * 32767.0f), -32767, 32767));
    const int16_t qy = static_cast<int16_t>(std::clamp(static_cast<int>(dy * 32767.0f), -32767, 32767));
    const uint16_t cnt = static_cast<uint16_t>(std::min<size_t>(indices.size(), 4096));
    std::vector<uint8_t> buf;
    buf.reserve(7 + static_cast<size_t>(cnt) * 2);
    buf.push_back(static_cast<uint8_t>(MsgType::MoveStrokes));
    putU16(buf, static_cast<uint16_t>(qx));
    putU16(buf, static_cast<uint16_t>(qy));
    putU16(buf, cnt);
    for (uint16_t i = 0; i < cnt; ++i) putU16(buf, indices[i]);
    return buf;
}

inline std::vector<uint8_t> encodePageGoto(uint16_t pageIndex) {
    std::vector<uint8_t> buf;
    buf.reserve(3);
    buf.push_back(static_cast<uint8_t>(MsgType::PageGoto));
    putU16(buf, pageIndex);
    return buf;
}

inline std::vector<uint8_t> encodePageDelete(uint16_t pageIndex) {
    std::vector<uint8_t> buf;
    buf.reserve(3);
    buf.push_back(static_cast<uint8_t>(MsgType::PageDelete));
    putU16(buf, pageIndex);
    return buf;
}

inline std::vector<uint8_t> encodeReqOverview(uint16_t offset, uint16_t limit) {
    std::vector<uint8_t> buf;
    buf.reserve(5);
    buf.push_back(static_cast<uint8_t>(MsgType::ReqOverview));
    putU16(buf, offset);
    putU16(buf, limit);
    return buf;
}

inline std::vector<uint8_t> encodeEditStrokes(uint8_t op, uint8_t arg, const std::vector<uint16_t>& indices) {
    const uint16_t cnt = static_cast<uint16_t>(std::min<size_t>(indices.size(), 4096));
    std::vector<uint8_t> buf;
    buf.reserve(5 + static_cast<size_t>(cnt) * 2);
    buf.push_back(static_cast<uint8_t>(MsgType::EditStrokes));
    buf.push_back(op);
    buf.push_back(arg);
    putU16(buf, cnt);
    for (uint16_t i = 0; i < cnt; ++i) putU16(buf, indices[i]);
    return buf;
}

}  // namespace wire
}  // namespace slate
