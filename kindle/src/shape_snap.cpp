#include "shape_snap.h"

#include <algorithm>
#include <cmath>

namespace slate {

namespace {

constexpr float kPi = 3.14159265358979323846f;

struct Vec2 {
    float x = 0.0f;
    float y = 0.0f;
};

float dist(Vec2 a, Vec2 b) {
    return std::hypot(b.x - a.x, b.y - a.y);
}

float distPointSeg(Vec2 p, Vec2 a, Vec2 b) {
    const float dx = b.x - a.x;
    const float dy = b.y - a.y;
    const float l2 = dx * dx + dy * dy;
    if (l2 < 1e-10f) return dist(p, a);
    const float t = std::clamp(((p.x - a.x) * dx + (p.y - a.y) * dy) / l2, 0.0f, 1.0f);
    return std::hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy));
}

Vec2 snapAxisAngle(Vec2 a, Vec2 b) {
    const float dx = b.x - a.x;
    const float dy = b.y - a.y;
    const float len = std::hypot(dx, dy);
    if (len < 1e-5f) return b;
    const float ang = std::atan2(dy, dx);
    // Snap within 6 degrees of horizontal or vertical (ideal for coordinate axes & tables)
    constexpr float kTol = 6.0f * kPi / 180.0f;
    const float kHalfPi = kPi * 0.5f;
    const float nearest = std::round(ang / kHalfPi) * kHalfPi;
    if (std::fabs(ang - nearest) <= kTol) {
        return {a.x + std::cos(nearest) * len, a.y + std::sin(nearest) * len};
    }
    return b;
}

void emitSegment(std::vector<GeomPt>& out, Vec2 a, Vec2 b, int steps, float invAspect, float avgP, bool skipFirst) {
    const int start = skipFirst ? 1 : 0;
    for (int i = start; i <= steps; ++i) {
        const float t = static_cast<float>(i) / static_cast<float>(steps);
        const float x = a.x + (b.x - a.x) * t;
        const float y = a.y + (b.y - a.y) * t;
        out.push_back({std::clamp(x * invAspect, 0.0f, 1.0f), std::clamp(y, 0.0f, 1.0f), avgP});
    }
}

}  // namespace

bool snapStrokeGeometry(const std::vector<GeomPt>& raw, float aspectWOverH, std::vector<GeomPt>& out) {
    out.clear();
    if (raw.size() < 6) return false;
    const float asp = std::clamp(aspectWOverH, 0.3f, 3.5f);
    const float invAsp = 1.0f / asp;

    std::vector<Vec2> pts;
    pts.reserve(raw.size());
    float pSum = 0.0f;
    for (const auto& r : raw) {
        pts.push_back({r.nx * asp, r.ny});
        pSum += r.p;
    }
    const float avgP = std::clamp(pSum / static_cast<float>(raw.size()), 0.35f, 0.9f);

    float totalLen = 0.0f;
    float minX = pts[0].x, maxX = pts[0].x, minY = pts[0].y, maxY = pts[0].y;
    for (size_t i = 0; i < pts.size(); ++i) {
        minX = std::min(minX, pts[i].x);
        maxX = std::max(maxX, pts[i].x);
        minY = std::min(minY, pts[i].y);
        maxY = std::max(maxY, pts[i].y);
        if (i > 0) totalLen += dist(pts[i - 1], pts[i]);
    }
    if (totalLen < 0.045f) return false;

    const Vec2 a = pts.front();
    const Vec2 b = pts.back();
    const float direct = dist(a, b);

    // 1. Straight Line (with exact horizontal/vertical axis snap)
    if (direct > 0.045f && direct / totalLen > 0.88f) {
        float maxDev = 0.0f;
        for (const auto& p : pts) maxDev = std::max(maxDev, distPointSeg(p, a, b));
        if (maxDev / direct < 0.048f) {
            const Vec2 bSnap = snapAxisAngle(a, b);
            emitSegment(out, a, bSnap, 24, invAsp, avgP, false);
            return true;
        }
    }

    // 2. Single-stroke Arrow (straight shaft to furthest tip + short return barb at end)
    size_t tipIdx = 0;
    float tipDist = 0.0f;
    for (size_t i = 1; i < pts.size(); ++i) {
        const float d = dist(a, pts[i]);
        if (d > tipDist) {
            tipDist = d;
            tipIdx = i;
        }
    }
    if (tipDist > 0.06f && tipIdx >= 4 && tipIdx + 2 < pts.size()) {
        float shaftLen = 0.0f;
        float shaftDev = 0.0f;
        const Vec2 tip = pts[tipIdx];
        for (size_t i = 1; i <= tipIdx; ++i) {
            shaftLen += dist(pts[i - 1], pts[i]);
            shaftDev = std::max(shaftDev, distPointSeg(pts[i], a, tip));
        }
        const float tailLen = totalLen - shaftLen;
        const float barbSpan = dist(tip, b);
        if (shaftLen > 0.05f && tipDist / shaftLen > 0.88f && shaftDev / tipDist < 0.055f &&
            tailLen >= 0.015f && tailLen <= shaftLen * 0.45f && barbSpan >= 0.012f && barbSpan <= tipDist * 0.35f) {
            const Vec2 tipSnap = snapAxisAngle(a, tip);
            const float ux = (tipSnap.x - a.x) / std::max(1e-5f, dist(a, tipSnap));
            const float uy = (tipSnap.y - a.y) / std::max(1e-5f, dist(a, tipSnap));
            const float headLen = std::clamp(tipDist * 0.14f, 0.018f, 0.055f);
            const float ca = std::cos(0.48f), sa = std::sin(0.48f);
            const Vec2 wing1{tipSnap.x - headLen * (ux * ca - uy * sa), tipSnap.y - headLen * (uy * ca + ux * sa)};
            const Vec2 wing2{tipSnap.x - headLen * (ux * ca + uy * sa), tipSnap.y - headLen * (uy * ca - ux * sa)};
            emitSegment(out, a, tipSnap, 20, invAsp, avgP, false);
            emitSegment(out, tipSnap, wing1, 6, invAsp, avgP, true);
            emitSegment(out, wing1, tipSnap, 2, invAsp, avgP, true);
            emitSegment(out, tipSnap, wing2, 6, invAsp, avgP, true);
            return true;
        }
    }

    // Closed-shape checks (Circle & Rectangle)
    const float bw = maxX - minX;
    const float bh = maxY - minY;
    if (bw < 0.035f || bh < 0.035f) return false;
    const float diag = std::hypot(bw, bh);
    if (direct > std::max(0.28f * totalLen, 0.38f * diag)) return false;

    // 3. Circle / Ellipse
    const Vec2 center{0.5f * (minX + maxX), 0.5f * (minY + maxY)};
    const float rx = 0.5f * bw;
    const float ry = 0.5f * bh;
    float meanR = 0.0f;
    std::vector<float> radii;
    radii.reserve(pts.size());
    for (const auto& p : pts) {
        const float r = dist(p, center);
        radii.push_back(r);
        meanR += r;
    }
    meanR /= static_cast<float>(pts.size());
    float var = 0.0f;
    for (float r : radii) var += (r - meanR) * (r - meanR);
    const float cv = std::sqrt(var / static_cast<float>(pts.size())) / std::max(1e-5f, meanR);
    const float circRatio = std::min(rx, ry) / std::max(1e-5f, std::max(rx, ry));

    // Check Rectangle fit first so squares don't get swallowed as circles!
    const float tol = 0.14f * std::min(bw, bh);
    int nearEdge = 0;
    bool hitTop = false, hitBot = false, hitLeft = false, hitRight = false;
    for (const auto& p : pts) {
        const float dL = std::fabs(p.x - minX);
        const float dR = std::fabs(p.x - maxX);
        const float dT = std::fabs(p.y - minY);
        const float dB = std::fabs(p.y - maxY);
        const float dMin = std::min({dL, dR, dT, dB});
        if (dMin <= tol) ++nearEdge;
        if (dT <= tol && p.x > minX + bw * 0.2f && p.x < maxX - bw * 0.2f) hitTop = true;
        if (dB <= tol && p.x > minX + bw * 0.2f && p.x < maxX - bw * 0.2f) hitBot = true;
        if (dL <= tol && p.y > minY + bh * 0.2f && p.y < maxY - bh * 0.2f) hitLeft = true;
        if (dR <= tol && p.y > minY + bh * 0.2f && p.y < maxY - bh * 0.2f) hitRight = true;
    }
    const float rectFit = static_cast<float>(nearEdge) / static_cast<float>(pts.size());
    const float perim = 2.0f * (bw + bh);
    // Corner presence distinguishes rectangles from circles (a true circle stays >= 0.207*bw from corners!)
    int cornerHits = 0;
    const Vec2 corners[4] = {{minX, minY}, {maxX, minY}, {maxX, maxY}, {minX, maxY}};
    const float cornerRad = 0.13f * std::min(bw, bh);
    for (const auto& c : corners) {
        for (const auto& p : pts) {
            if (dist(p, c) <= cornerRad) {
                ++cornerHits;
                break;
            }
        }
    }

    if (rectFit >= 0.80f && hitTop && hitBot && hitLeft && hitRight && cornerHits >= 3 &&
        totalLen >= perim * 0.72f && totalLen <= perim * 1.45f) {
        emitSegment(out, corners[0], corners[1], 10, invAsp, avgP, false);
        emitSegment(out, corners[1], corners[2], 10, invAsp, avgP, true);
        emitSegment(out, corners[2], corners[3], 10, invAsp, avgP, true);
        emitSegment(out, corners[3], corners[0], 10, invAsp, avgP, true);
        return true;
    }

    if (cv < 0.22f && circRatio >= 0.72f) {
        constexpr int kSteps = 48;
        const float r = meanR;
        for (int i = 0; i <= kSteps; ++i) {
            const float ang = (2.0f * kPi * static_cast<float>(i)) / kSteps;
            const float x = center.x + std::cos(ang) * r;
            const float y = center.y + std::sin(ang) * r;
            out.push_back({std::clamp(x * invAsp, 0.0f, 1.0f), std::clamp(y, 0.0f, 1.0f), avgP});
        }
        return true;
    }

    return false;
}

bool pointInPolygon(float px, float py, const std::vector<GeomPt>& poly) {
    if (poly.size() < 3) return false;
    bool inside = false;
    for (size_t i = 0, j = poly.size() - 1; i < poly.size(); j = i++) {
        const float xi = poly[i].nx, yi = poly[i].ny;
        const float xj = poly[j].nx, yj = poly[j].ny;
        const bool intersect = ((yi > py) != (yj > py)) &&
                               (px < (xj - xi) * (py - yi) / ((yj - yi) + 1e-12f) + xi);
        if (intersect) inside = !inside;
    }
    return inside;
}

}  // namespace slate
