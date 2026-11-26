"""Search a fixed-size window aligned with the paper grain inside the check box.

Coordinates are reference-photo pixels throughout.  The two captures are only
registered by a translation (``dx`` / ``dy``), so the grain direction and the
window are the same on both photos; the window on the impression is simply the
same polygon shifted by that translation.

An ink *stroke* is a connected run of inked pixels on the reference photo.
Ink that continues past the check box still belongs to the same stroke, and a
stroke counts as intact only when the whole run fits inside the window.
"""

import math

import cv2
import numpy as np
from scipy import signal

from image_lab.validation import Invalid, integer, number

from . import analysis, geometry


def grain_angle(value):
    return number(value, "纸纹方向", -90, 90)


def _basis(angle_deg):
    theta = math.radians(angle_deg)
    return math.cos(theta), math.sin(theta)


def window_polygon(center, angle_deg, width, height):
    """Corners of the grain-aligned window in reference pixel coordinates."""
    cx, cy = center
    ux, uy = _basis(angle_deg)
    vx, vy = -uy, ux
    hx, hy = width / 2, height / 2
    return [
        (cx - hx * ux - hy * vx, cy - hx * uy - hy * vy),
        (cx + hx * ux - hy * vx, cy + hx * uy - hy * vy),
        (cx + hx * ux + hy * vx, cy + hx * uy + hy * vy),
        (cx - hx * ux + hy * vx, cy - hx * uy + hy * vy),
    ]


def window_mask(shape, center, angle_deg, width, height):
    """Boolean mask of the pixels belonging to the window."""
    points = np.round(np.asarray(window_polygon(center, angle_deg, width, height))).astype(np.int32)
    mask = np.zeros(shape, dtype=np.uint8)
    cv2.fillConvexPoly(mask, points, 1, lineType=cv2.LINE_8)
    return mask.astype(bool)


def _support_half(angle_deg, width, height):
    """Half spans of the rotated window's axis-aligned bounding square."""
    ux, uy = _basis(angle_deg)
    rx = (width * abs(ux) + height * abs(uy)) / 2
    ry = (width * abs(uy) + height * abs(ux)) / 2
    return rx, ry


def _lattice_span(radius, fractional, low_edge, high_edge):
    """Inclusive integer center bounds for a half-pixel lattice.

    Window centers sit on a half-pixel lattice: the fractional part is 0.5 on
    an even axis (so pixel edges stay at integers) and 0 on an odd axis.  A
    window centered at (n + fractional) spans n + fractional ± radius and must
    stay within [low_edge, high_edge).
    """
    low = math.ceil(low_edge + radius - fractional - 1e-9)
    high = math.floor(high_edge - radius - fractional + 1e-9)
    return low, high


def feasible_centers(box, width, height, angle_deg, paired_bounds, ref_size):
    """Every lattice center whose window stays inside both photos and the box.

    Returns (low_x, high_x, low_y, high_y, fractional_x, fractional_y) or
    raises :class:`Invalid` explaining which boundary blocks the window.
    """
    fx, fy = (width % 2) * 0.5, (height % 2) * 0.5
    rx, ry = _support_half(angle_deg, width, height)
    ref_w, ref_h = ref_size
    regions = [
        ("参考原片", 0, 0, ref_w, ref_h),
        ("检查框", box["left"], box["top"], box["right"], box["bottom"]),
        ("留样原片", -paired_bounds["dx"], -paired_bounds["dy"],
         paired_bounds["print_width"] - paired_bounds["dx"],
         paired_bounds["print_height"] - paired_bounds["dy"]),
    ]
    limits = []
    blockers = []
    for name, left, top, right, bottom in regions:
        lx, hx = _lattice_span(rx, fx, left, right)
        ly, hy = _lattice_span(ry, fy, top, bottom)
        limits.append((lx, hx, ly, hy))
        if hx < lx or hy < ly:
            blockers.append(name)
    if blockers:
        raise Invalid("纸纹窗在" + "、".join(blockers) +
                      "内放不下：按当前纸纹角度与裁样宽高，没有能完整落在两张照片内的窗。")
    low_x, high_x = max(item[0] for item in limits), min(item[1] for item in limits)
    low_y, high_y = max(item[2] for item in limits), min(item[3] for item in limits)
    if high_x < low_x or high_y < low_y:
        # Every region could hold the window alone, but their intersection
        # cannot; report the region whose feasible range is excluded last.
        names = [region[0] for region in regions]
        if high_x < low_x:
            x_ranges = [(limits[i][0], limits[i][1], names[i]) for i in range(len(regions))]
            x_ranges.sort(key=lambda item: item[1])
            blockers.append(x_ranges[0][2])
        if high_y < low_y:
            y_ranges = [(limits[i][2], limits[i][3], names[i]) for i in range(len(regions))]
            y_ranges.sort(key=lambda item: item[1])
            tail = y_ranges[0][2]
            if tail not in blockers:
                blockers.append(tail)
        raise Invalid("检查框与" + "、".join(blockers) +
                      "的可落窗范围没有交集：按当前纸纹角度与裁样宽高，没有能同时完整落在两张照片内的窗。")
    return low_x, high_x, low_y, high_y, fx, fy


def _lattice(low, high, fractional, step):
    return np.arange(low + fractional, high + fractional + 1e-9, step)


def _kernel_mask(angle_deg, width, height, fx, fy):
    """Rasterized window with its center placed on the lattice origin."""
    ux, uy = _basis(angle_deg)
    span_x = math.ceil((width * abs(ux) + height * abs(uy)) / 2) + 1
    span_y = math.ceil((width * abs(uy) + height * abs(ux)) / 2) + 1
    return window_mask((2 * span_y + 1, 2 * span_x + 1),
                       (span_x + fx, span_y + fy), angle_deg, width, height)


def _dense_loss(loss_mask, kernel):
    """Windowed loss-pixel counts for every center via FFT convolution."""
    convolved = signal.fftconvolve(loss_mask.astype(np.float32), kernel.astype(np.float32),
                                   mode="same")
    return np.rint(convolved).astype(np.int64)


def _component_center_polygons(ink_mask, angle_deg, width, height, fx, fy):
    """Lattice-center polygons inside which a whole connected stroke fits."""
    count, labels = cv2.connectedComponents(ink_mask.astype(np.uint8), connectivity=8)
    ux, uy = _basis(angle_deg)
    hx, hy = width / 2, height / 2
    polygons = []
    for label in range(1, count):
        ys, xs = np.nonzero(labels == label)
        if xs.size == 0:
            continue
        us = xs * ux + ys * uy
        vs = -xs * uy + ys * ux
        umin, umax, vmin, vmax = us.min(), us.max(), vs.min(), vs.max()
        if umax - umin > width - 1 + 1e-9 or vmax - vmin > height - 1 + 1e-9:
            continue
        # cu must satisfy cu - hx <= umin and cu + hx >= umax (inclusive pixels).
        cu0, cu1 = umax - hx, umin + hx
        cv0, cv1 = vmax - hy, vmin + hy
        corners_u = np.array((cu0, cu1, cu1, cu0))
        corners_v = np.array((cv0, cv0, cv1, cv1))
        # Scaled lattice coordinates (center × LATTICE_SCALE, fractional offset
        # removed) so the slanted center polygon rasterizes on an integer grid.
        polygon = np.empty((4, 2), dtype=np.int64)
        polygon[:, 0] = np.round(LATTICE_SCALE * (corners_u * ux - corners_v * uy - fx)).astype(np.int64)
        polygon[:, 1] = np.round(LATTICE_SCALE * (corners_u * uy + corners_v * ux - fy)).astype(np.int64)
        polygons.append(polygon)
    return polygons, max(0, count - 1), labels


LATTICE_SCALE = 8


def _dense_intact(polygons, band_shape, x_low, y_low, fx, fy):
    """Count of fully contained strokes for every lattice center in the band.

    Each stroke contributes a slanted polygon of feasible centers on a
    LATTICE_SCALE× integer grid; polygons crossing the band edge clip there
    (those centers are infeasible anyway), nothing is dropped wholesale.
    """
    complete = np.zeros(band_shape, dtype=np.int32)
    band_h, band_w = band_shape
    scale = LATTICE_SCALE
    origin_x = scale * x_low + (scale // 2 if fx else 0)
    origin_y = scale * y_low + (scale // 2 if fy else 0)
    for polygon in polygons:
        shifted = polygon - np.array([origin_x, origin_y], dtype=np.int64)
        if shifted[:, 0].max() < 0 or shifted[:, 0].min() >= scale * band_w or \
                shifted[:, 1].max() < 0 or shifted[:, 1].min() >= scale * band_h:
            continue
        tile = np.zeros((scale * band_h, scale * band_w), dtype=np.uint8)
        cv2.fillConvexPoly(tile, shifted.astype(np.int32), 1, lineType=cv2.LINE_8)
        complete += tile[::scale, ::scale].astype(np.int32)
    return complete


def _candidate_metrics(center, angle_deg, width, height, ink_labels, loss_mask, component_count):
    """Exact counts for one chosen window."""
    mask = window_mask(loss_mask.shape, center, angle_deg, width, height)
    inside = np.unique(ink_labels[mask & (ink_labels > 0)])
    cut = 0
    for label in inside:
        if np.any((ink_labels == label) & ~mask):
            cut += 1
    return {
        "intact_strokes": int(inside.size) - cut,
        "cut_strokes": cut,
        "loss_pixels": int(loss_mask[mask].sum()),
        "window_pixels": int(mask.sum()),
        "component_count": component_count,
    }


def search(images, settings):
    """Recommend grain-aligned window positions and score them."""
    angle = grain_angle(settings["grain_angle"])
    cut = settings["cut"]
    width, height = cut["right"] - cut["left"], cut["bottom"] - cut["top"]
    papers = analysis.paper_levels(images, settings)
    if min(papers.values()) <= 1:
        raise Invalid("纸底参照框亮度异常，无法识别着墨点。")
    box = settings["box"]
    print_h, print_w = images["impression"].shape[:2]
    paired_bounds = {
        "dx": settings["dx"], "dy": settings["dy"],
        "print_width": print_w, "print_height": print_h,
    }
    lx, hx, ly, hy, fx, fy = feasible_centers(
        box, width, height, angle, paired_bounds,
        (images["reference"].shape[1], images["reference"].shape[0]))

    ref_ink = analysis.relative_ink(analysis.luminance(images["reference"]),
                                    papers["reference"]) >= settings["ink_threshold"]
    # Loss is only meaningful where both photos exist; feasible windows never
    # leave that region, so zero is a safe fill outside it.
    loss = np.zeros_like(ref_ink)
    common = geometry.overlap(box, (print_w, print_h), settings["dx"], settings["dy"])
    if common is not None:
        ref_part = images["reference"][geometry.box_slice(common)]
        imp_part = images["impression"][geometry.box_slice(
            geometry.shift(common, settings["dx"], settings["dy"]))]
        a = analysis.relative_ink(analysis.luminance(ref_part),
                                  papers["reference"]) >= settings["ink_threshold"]
        b = analysis.relative_ink(analysis.luminance(imp_part),
                                  papers["impression"]) >= settings["ink_threshold"]
        loss[geometry.box_slice(common)] = a & ~b

    polygons, component_count, ink_labels = _component_center_polygons(
        ref_ink, angle, width, height, fx, fy)

    step = max(1, min(6, int(math.ceil(min(hx - lx, hy - ly) / 60))))
    cx_values = _lattice(lx, hx, fx, step)
    cy_values = _lattice(ly, hy, fy, step)
    kernel = _kernel_mask(angle, width, height, fx, fy)
    loss_dense = _dense_loss(loss, kernel)
    band_shape = (hy - ly + 1, hx - lx + 1)
    intact_dense = _dense_intact(polygons, band_shape, lx, ly, fx, fy)

    rows = []
    max_intact = max_loss = 1
    for cy in cy_values:
        gy = int(round(cy - fy))
        band_y = int(round(cy - fy)) - ly
        for cx in cx_values:
            gx = int(round(cx - fx))
            band_x = int(round(cx - fx)) - lx
            intact = int(intact_dense[band_y, band_x])
            lost = int(loss_dense[gy, gx])
            max_intact = max(max_intact, intact)
            max_loss = max(max_loss, lost)
            rows.append((float(cx), float(cy), intact, lost))
    current_cx = (cut["left"] + cut["right"] - 1) / 2
    current_cy = (cut["top"] + cut["bottom"] - 1) / 2

    scored = []
    for cx, cy, intact, lost in rows:
        balance = intact / max_intact - lost / max_loss
        distance = math.hypot(cx - current_cx, cy - current_cy)
        scored.append(dict(cx=cx, cy=cy, intact=intact, lost=lost,
                           balance=balance, distance=distance))
    scored.sort(key=lambda item: (-item["balance"], item["distance"]))

    # Alternatives surface genuine trade-offs first: the closest candidate for
    # every distinct (intact, loss) score, best balance first.  When scores tie
    # everywhere (e.g. a region with no full strokes and no loss) this yields too
    # few entries, so spatially spread top-balance windows are appended to still
    # offer several distinct locations to choose from.
    def signature(item):
        return item["intact"], item["lost"]

    alternatives = []
    seen_signatures = set()
    seen_centers = set()
    for item in scored:
        sig = signature(item)
        center_key = (item["cx"], item["cy"])
        if sig not in seen_signatures:
            alternatives.append(item)
            seen_signatures.add(sig)
            seen_centers.add(center_key)
        if len(alternatives) >= 8:
            break

    if len(alternatives) < 8:
        spread = max(1.0, 0.12 * math.hypot(hx - lx, hy - ly))
        for item in scored:
            center_key = (item["cx"], item["cy"])
            if center_key in seen_centers:
                continue
            if all(math.hypot(item["cx"] - other["cx"], item["cy"] - other["cy"]) >= spread
                   for other in alternatives):
                alternatives.append(item)
                seen_centers.add(center_key)
            if len(alternatives) >= 8:
                break

    showcased = [scored[0]] + [item for item in alternatives
                               if (item["cx"], item["cy"]) != (scored[0]["cx"], scored[0]["cy"])][:7]
    exact_by_center = {}
    for candidate in showcased:
        exact_by_center[(candidate["cx"], candidate["cy"])] = _candidate_metrics(
            (candidate["cx"], candidate["cy"]), angle, width, height,
            ink_labels, loss, component_count)

    def describe(candidate):
        exact = exact_by_center[(candidate["cx"], candidate["cy"])]
        scale2 = settings["scale"] ** 2
        return {
            "center": {"x": candidate["cx"], "y": candidate["cy"]},
            "polygon": [[round(x, 3), round(y, 3)]
                        for x, y in window_polygon((candidate["cx"], candidate["cy"]),
                                                   angle, width, height)],
            "intact_strokes": exact["intact_strokes"],
            "cut_strokes": exact["cut_strokes"],
            "loss_pixels": exact["loss_pixels"],
            "loss_area_mm2": round(exact["loss_pixels"] * scale2, 3),
            "window_pixels": exact["window_pixels"],
        }

    recommended = describe(scored[0])
    alternatives = [describe(candidate) for candidate in showcased[1:]]
    return {
        "feasible": True,
        "angle": angle,
        "window_width": width,
        "window_height": height,
        "search_step": step,
        "candidate_count": len(scored),
        "total_strokes": component_count,
        "recommended": recommended,
        "alternatives": alternatives,
        "bounds": {"center_x": [lx + fx, hx + fx], "center_y": [ly + fy, hy + fy]},
    }


def resolve_grain(settings, source_sizes):
    """Validate an adopted grain window and return its reference/impression data."""
    window = settings.get("grain_window")
    if not isinstance(window, dict):
        raise Invalid("还没有采用纸纹窗，请先寻窗并采用推荐位置。")
    width = integer(window.get("width"), "纸纹窗宽", 1)
    height = integer(window.get("height"), "纸纹窗高", 1)
    ref_w, ref_h = source_sizes["reference"]
    cx = number(window.get("center_x"), "纸纹窗中心 X", -ref_w, ref_w)
    cy = number(window.get("center_y"), "纸纹窗中心 Y", -ref_h, ref_h)
    angle = grain_angle(window.get("angle", settings["grain_angle"]))
    if abs(angle - grain_angle(settings["grain_angle"])) > 1e-9:
        raise Invalid("纸纹方向已改动，原斜窗失效，请按新方向重新寻窗并采用。")
    cut = settings["cut"]
    if width != cut["right"] - cut["left"] or height != cut["bottom"] - cut["top"]:
        raise Invalid("纸纹窗宽高与裁样框不一致，请重新寻窗。")
    if (cx * 2) != int(cx * 2) or (cy * 2) != int(cy * 2):
        raise Invalid("纸纹窗中心必须落在半像素格点上。")
    mask = window_mask((ref_h, ref_w), (cx, cy), angle, width, height)
    ys, xs = np.nonzero(mask)
    if not np.all((xs >= 0) & (xs < ref_w) & (ys >= 0) & (ys < ref_h)):
        raise Invalid("纸纹窗跨出参考原片，请重新寻窗。")
    imp_w, imp_h = source_sizes["impression"]
    imp_polygon = [(x + settings["dx"], y + settings["dy"])
                   for x, y in window_polygon((cx, cy), angle, width, height)]
    if any(not (0 <= x < imp_w and 0 <= y < imp_h) for x, y in imp_polygon):
        raise Invalid("纸纹窗跨出留样原片，请重新寻窗。")
    box = settings["box"]
    if not np.all((xs >= box["left"]) & (xs < box["right"]) &
                  (ys >= box["top"]) & (ys < box["bottom"])):
        raise Invalid("纸纹窗跨出检查框，请重新寻窗。")
    return {"center": (cx, cy), "angle": angle, "width": width, "height": height,
            "polygon": window_polygon((cx, cy), angle, width, height)}


def rotated_cut(image, center, angle_deg, width, height):
    """Sample the window and return an upright width × height image.

    Output rows follow the paper grain (window u-axis), so both photos produce
    identically sized, rotation-corrected samples with no bounding-box padding.
    Output pixel (i, j) samples source point
    center + R(angle) · (i - (w-1)/2, j - (h-1)/2).  remap is used because
    warpAffine in this headless OpenCV build ignores the translation column.
    """
    cx, cy = float(center[0]), float(center[1])
    theta = math.radians(angle_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    ox, oy = (width - 1) / 2, (height - 1) / 2
    grid_i, grid_j = np.meshgrid(np.arange(width, dtype=np.float64) - ox,
                                 np.arange(height, dtype=np.float64) - oy)
    map_x = (cx + cos_t * grid_i - sin_t * grid_j).astype(np.float32)
    map_y = (cy + sin_t * grid_i + cos_t * grid_j).astype(np.float32)
    return cv2.remap(image, map_x, map_y, cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_CONSTANT)
