#pragma once
// Pure C++17 geometric shape recognizer (hold-to-snap) and polygon hit-testing (lasso).
// Aspect-ratio aware so circles, rectangles, axes, and arrows stay geometrically true
// in both Portrait and Landscape orientations.

#include <vector>

namespace slate {

struct GeomPt {
    float nx = 0.0f;
    float ny = 0.0f;
    float p = 0.65f;
};

// Attempts to recognize a clean geometric shape (Arrow, Line/Axis, Circle, or Rectangle)
// from a drawn stroke. Returns true and populates `out` if snapped.
bool snapStrokeGeometry(const std::vector<GeomPt>& raw, float aspectWOverH, std::vector<GeomPt>& out);

// Ray-casting point-in-polygon test for Lasso selection.
bool pointInPolygon(float px, float py, const std::vector<GeomPt>& poly);

}  // namespace slate
