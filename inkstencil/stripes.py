"""Direction-consistent ink-strip bundle selection and perpendicular measurement.

The functions in this module only inspect the caller-supplied check box.  Coordinates
are native reference-image pixels; angles are image-plane degrees modulo 180.
"""

from __future__ import annotations

import math
from typing import Any

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter1d, map_coordinates
from scipy.signal import find_peaks, peak_widths

from image_lab.validation import Invalid

LUMA = np.array((0.2126, 0.7152, 0.0722), dtype=np.float32)


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (np.floating,)):
        return float(value)
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, np.ndarray):
        return value.tolist()
    return value


def angle_vectors(angle_deg: float) -> tuple[np.ndarray, np.ndarray]:
    """Return along-strip ``u`` and right-normal ``n`` unit vectors."""
    theta = math.radians(float(angle_deg) % 180.0)
    u = np.array((math.cos(theta), math.sin(theta)), dtype=float)
    n = np.array((-math.sin(theta), math.cos(theta)), dtype=float)
    return u, n


def angle_delta(angle: float, reference: float) -> float:
    """Signed smallest angle difference on the 180-degree line orientation circle."""
    return (float(angle) - float(reference) + 90.0) % 180.0 - 90.0


def luma(image: np.ndarray) -> np.ndarray:
    return np.asarray(image, dtype=np.float32) @ LUMA


def _coerce_box(box: Any) -> dict:
    if isinstance(box, dict) and isinstance(box.get("box"), dict):
        box = box["box"]
    if isinstance(box, dict):
        return {key: int(box[key]) for key in ("left", "top", "right", "bottom")}
    if isinstance(box, (list, tuple)) and len(box) == 4:
        left, top, right, bottom = (int(value) for value in box)
        return {"left": left, "top": top, "right": right, "bottom": bottom}
    raise Invalid("墨条检查框格式不正确")


def ink_field(image: np.ndarray, box: dict, paper_level: float | None = None) -> tuple[np.ndarray, float]:
    crop = image[box["top"]:box["bottom"], box["left"]:box["right"]]
    if crop.size == 0:
        raise Invalid("检查框内没有原片像素")
    gray = luma(crop)
    if paper_level is None or paper_level <= 1:
        # A check box is mostly paper in the intended use; the high median is a
        # conservative fallback when no separate paper box has been measured.
        paper_level = max(1.0, float(np.percentile(gray, 72)))
    darkness = np.clip(1.0 - gray / float(paper_level), 0.0, 1.0)
    return darkness, float(paper_level)


def _weighted_median(values: np.ndarray, weights: np.ndarray) -> float:
    order = np.argsort(values)
    values, weights = values[order], weights[order]
    cutoff = float(weights.sum()) / 2.0
    cumulative = np.cumsum(weights)
    return float(values[min(np.searchsorted(cumulative, cutoff), len(values) - 1)])


def _hough_angle(darkness: np.ndarray, threshold: float) -> tuple[float | None, list[dict]]:
    height, width = darkness.shape
    mask = (darkness >= max(0.12, threshold * 0.8)).astype(np.uint8) * 255
    # A small blur removes single-pixel speckle before Canny without closing a
    # visible paper gap.
    edges = cv2.Canny(cv2.GaussianBlur(mask, (3, 3), 0), 45, 140)
    min_length = max(8, min(26, min(height, width) // 4))
    hough_threshold = max(8, min(28, min(height, width) // 4))
    lines = cv2.HoughLinesP(
        edges, rho=1, theta=np.pi / 180.0, threshold=hough_threshold,
        minLineLength=min_length, maxLineGap=2,
    )
    segments: list[dict] = []
    if lines is not None:
        for raw in np.asarray(lines).reshape(-1, 4):
            x1, y1, x2, y2 = (float(v) for v in raw)
            dx, dy = x2 - x1, y2 - y1
            length = math.hypot(dx, dy)
            if length < min_length:
                continue
            angle = math.degrees(math.atan2(dy, dx)) % 180.0
            segments.append(dict(angle=angle, length=length,
                                 x1=x1, y1=y1, x2=x2, y2=y2))
    if not segments:
        return None, segments

    bins = np.arange(0.0, 181.0, 2.0)
    weights = np.zeros(len(bins) - 1)
    for segment in segments:
        index = min(int(segment["angle"] // 2), len(weights) - 1)
        weights[index] += segment["length"]
    kernel = np.array((1.0, 2.0, 3.0, 2.0, 1.0))
    padded = np.r_[weights[-2:], weights, weights[:2]]
    smooth = np.convolve(padded, kernel, mode="same")[2:-2]
    peak = (int(np.argmax(smooth)) + 0.5) * 2.0

    nearby = [s for s in segments if abs(angle_delta(s["angle"], peak)) <= 7.0]
    if not nearby:
        nearby = segments
    adjusted = np.array([peak + angle_delta(s["angle"], peak) for s in nearby])
    chosen = _weighted_median(adjusted, np.array([s["length"] for s in nearby])) % 180.0
    return chosen, segments


def _tensor_angle(darkness: np.ndarray) -> float:
    gray_u8 = np.clip(darkness * 255.0, 0, 255).astype(np.uint8)
    gx = cv2.Sobel(gray_u8, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(gray_u8, cv2.CV_32F, 0, 1, ksize=3)
    weight = gx * gx + gy * gy
    keep = weight > max(1.0, float(np.percentile(weight, 65)))
    jxx = float((gx * gx)[keep].sum())
    jxy = float((gx * gy)[keep].sum())
    jyy = float((gy * gy)[keep].sum())
    normal = 0.5 * math.degrees(math.atan2(2.0 * jxy, jxx - jyy))
    return (normal + 90.0) % 180.0


def _projection(darkness: np.ndarray, angle: float, bin_width: float = 0.5) -> dict:
    height, width = darkness.shape
    yy, xx = np.mgrid[0:height, 0:width]
    anchor = np.array(((width - 1) / 2.0, (height - 1) / 2.0), dtype=float)
    u, n = angle_vectors(angle)
    rx = xx - anchor[0]
    ry = yy - anchor[1]
    s = rx * u[0] + ry * u[1]
    t = rx * n[0] + ry * n[1]
    low = math.floor(float(t.min()) / bin_width) * bin_width
    high = math.ceil(float(t.max()) / bin_width) * bin_width
    edges = np.arange(low, high + bin_width * 0.5, bin_width)
    index = np.clip(np.digitize(t, edges) - 1, 0, len(edges) - 2)
    counts = np.bincount(index.ravel(), minlength=len(edges) - 1).astype(float)
    weighted = np.bincount(index.ravel(), darkness.ravel(), minlength=len(edges) - 1)
    profile = weighted / np.maximum(counts, 1.0)
    smooth = gaussian_filter1d(profile, sigma=1.0, mode="nearest")
    centers = edges[:-1] + bin_width / 2.0
    return dict(anchor=anchor, u=u, n=n, s=s, t=t, centers=centers,
                profile=smooth, raw_profile=profile, counts=counts)


def _refine_angle(darkness: np.ndarray, coarse: float, threshold: float) -> float:
    best_angle = float(coarse)
    best_score = -math.inf
    for angle in np.arange(coarse - 6.0, coarse + 6.0001, 0.25):
        projection = _projection(darkness, float(angle))
        profile = projection["profile"]
        peaks, properties = find_peaks(
            profile, prominence=max(0.055, threshold * 0.22), distance=5
        )
        prominences = properties["prominences"] if len(peaks) else np.array([])
        good = int((prominences > max(0.09, threshold * 0.32)).sum()) if len(peaks) else 0
        # Variance rewards alignment; a small line-count term prevents a broad
        # high-contrast outlier from winning when sharpness is nearly tied.
        score = float(np.var(profile)) * 1000.0 + 0.03 * good
        if score > best_score:
            best_score = score
            best_angle = float(angle)
    return best_angle % 180.0


def _global_point(anchor: np.ndarray, box: dict, s: float, t: float,
                  u: np.ndarray, n: np.ndarray) -> dict:
    point = np.array((box["left"] + anchor[0], box["top"] + anchor[1])) + s * u + t * n
    return {"x": round(float(point[0]), 2), "y": round(float(point[1]), 2)}


def find_bundle(image: np.ndarray, box: dict, paper_level: float | None = None,
                threshold: float = 0.25, adopted_angle: float | None = None) -> dict:
    """Find the dominant consensus bundle inside *box* only."""
    bounds = _coerce_box(box)
    darkness, paper = ink_field(image, bounds, paper_level)
    height, width = darkness.shape
    if adopted_angle is not None:
        angle = float(adopted_angle) % 180.0
        hough_segments: list[dict] = []
    else:
        coarse, hough_segments = _hough_angle(darkness, threshold)
        if coarse is None:
            coarse = _tensor_angle(darkness)
        angle = _refine_angle(darkness, coarse, threshold)
    projection = _projection(darkness, angle)
    profile = projection["profile"]
    peaks, properties = find_peaks(
        profile, prominence=max(0.075, threshold * 0.28), distance=5
    )
    if len(peaks) == 0:
        # Try once with a less strict prominence for faint real strips.
        peaks, properties = find_peaks(profile, prominence=0.04, distance=3)

    widths_index = peak_widths(profile, peaks, rel_height=0.5)[0] if len(peaks) else np.array([])
    widths_px = widths_index * 0.5
    min_support = max(7.0, min(18.0, min(height, width) * 0.14))
    lines: list[dict] = []

    for order, peak_index in enumerate(peaks):
        t_peak = float(projection["centers"][peak_index])
        peak_width = float(widths_px[order]) if order < len(widths_px) else 4.0
        half_band = float(np.clip(peak_width * 0.62, 1.4, 5.5))
        selected = (np.abs(projection["t"] - t_peak) <= half_band) & (
            darkness >= max(0.10, threshold * 0.65)
        )
        s_values = projection["s"][selected]
        if s_values.size < 4:
            evidence_px = 0.0
            s_min = s_max = 0.0
            segments = []
            s_segments = []
        else:
            s_min, s_max = float(s_values.min()), float(s_values.max())
            bin_edges = np.arange(math.floor(s_min), math.ceil(s_max) + 2.0, 1.0)
            indices = np.clip(np.digitize(s_values, bin_edges) - 1, 0, len(bin_edges) - 2)
            occupied = np.zeros(len(bin_edges) - 1, dtype=bool)
            occupied[indices] = True
            runs: list[tuple[float, float]] = []
            start = None
            for index, value in enumerate(occupied):
                if value and start is None:
                    start = index
                if start is not None and ((not value) or index == len(occupied) - 1):
                    end = index - 1 if not value else index
                    if bin_edges[end + 1] - bin_edges[start] >= 2.0:
                        runs.append((float(bin_edges[start]), float(bin_edges[end + 1])))
                    start = None
            # Merge only adjacent occupied bins' one-bin discretisation gaps.
            merged: list[list[float]] = []
            for a, b in runs:
                if merged and a - merged[-1][1] <= 1.5:
                    merged[-1][1] = b
                else:
                    merged.append([a, b])
            s_segments = [(a, b) for a, b in merged if b - a >= 3.0]
            evidence_px = float(sum(b - a for a, b in s_segments))
            segments = []
            for a, b in s_segments:
                segments.append({
                    "start": _global_point(projection["anchor"], bounds, a, t_peak,
                                           projection["u"], projection["n"]),
                    "end": _global_point(projection["anchor"], bounds, b, t_peak,
                                         projection["u"], projection["n"]),
                })

        rho = float(projection["n"] @ (
            projection["anchor"] + np.array((bounds["left"], bounds["top"]))
        ) + t_peak)
        lines.append({
            "peak_order": int(order),
            "t_relative": round(t_peak, 3),
            "rho_px": round(rho, 3),
            "peak_width_px": round(peak_width, 2),
            "prominence": round(float(properties["prominences"][order]), 3),
            "evidence_px": round(evidence_px, 1),
            "s_min": round(s_min, 1) if s_values.size else None,
            "s_max": round(s_max, 1) if s_values.size else None,
            "s_segments": [[round(a, 2), round(b, 2)] for a, b in s_segments],
            "segments": segments,
            "included": False,
            "reason": "",
        })

    narrow_widths = np.array([
        line["peak_width_px"] for line in lines
        if line["prominence"] >= max(0.09, threshold * 0.32)
        and line["evidence_px"] >= min_support
    ], dtype=float)
    expected_width = float(np.median(narrow_widths)) if narrow_widths.size else 4.0
    width_limit = max(11.0, expected_width * 2.25 + 1.5)

    sorted_lines = sorted(lines, key=lambda item: item["rho_px"])
    for line in sorted_lines:
        if line["evidence_px"] < min_support:
            line["reason"] = "实证长度不足"
        elif line["prominence"] < max(0.09, threshold * 0.32):
            line["reason"] = "峰证不足"
        elif line["peak_width_px"] > width_limit:
            line["reason"] = "方向离散或峰过宽，未纳入共识束"
        else:
            line["included"] = True
            line["reason"] = "方向一致且有原线实证"

    # Give adopted bundle lines contiguous L1..Ln ids; rejected candidates get X ids.
    included_ids: list[str] = []
    excluded_ids: list[str] = []
    included_number = excluded_number = 1
    for line in sorted_lines:
        if line["included"]:
            line["id"] = f"L{included_number}"
            included_number += 1
            included_ids.append(line["id"])
        else:
            line["id"] = f"X{excluded_number}"
            excluded_number += 1
            excluded_ids.append(line["id"])

    included_lines = [line for line in sorted_lines if line["included"]]
    if len(included_lines) < 1:
        raise Invalid("检查框内没有找到有足够实拍证据的墨条束")

    u, n = angle_vectors(angle)
    horizontal_alignment = abs(float(n[0]))
    horizontal_factor = (round(1.0 / horizontal_alignment, 3)
                         if horizontal_alignment > 0.12 else None)
    summary = (
        f"可采用方向 {angle:.1f}°（沿墨条；垂直截线方向 {((angle + 90) % 180):.1f}°）。"
        f"实际纳入 {len(included_ids)} 条：{', '.join(included_ids)}。"
    )
    if excluded_ids:
        summary += f" 未纳入 {', '.join(excluded_ids)}：方向略偏、过宽或实证不足，不让其拖偏取向。"
    else:
        summary += " 未见需要排除的明显偏斜原线。"
    if horizontal_factor is not None and horizontal_factor > 1.03:
        summary += f" 普通水平原行约放大 {horizontal_factor:.2f} 倍。"

    return _jsonable({
        "angle": round(angle, 3),
        "adopted_angle": round(angle, 3),
        "direction_deg": round(angle, 3),
        "angle_deg": round(angle, 3),
        "stripe_angle_deg": round(angle, 3),
        "normal_angle": round((angle + 90.0) % 180.0, 3),
        "normal_angle_deg": round((angle + 90.0) % 180.0, 3),
        "direction": {"x": round(float(u[0]), 5), "y": round(float(u[1]), 5)},
        "normal": {"x": round(float(n[0]), 5), "y": round(float(n[1]), 5)},
        "horizontal_correction_factor": horizontal_factor,
        "current_row_overestimate_factor": horizontal_factor,
        "expected_width_px": round(expected_width, 2),
        "line_count": len(included_ids),
        "count": len(included_ids),
        "included_line_ids": included_ids,
        "included_ids": included_ids,
        "included": included_ids,
        "included_lines": [line for line in lines if line["included"]],
        "excluded_line_ids": excluded_ids,
        "excluded_ids": excluded_ids,
        "excluded_lines": [line for line in lines if not line["included"]],
        "lines": lines,
        "hough_segment_count": len(hough_segments),
        "box": bounds,
        "paper_level": round(paper, 3),
        "summary": summary,
        "needs_confirmation": True,
    })


def _clip_to_pixel_centers(x: float, y: float, n: np.ndarray, box: dict) -> tuple[float, float]:
    low, high = -math.inf, math.inf
    point = np.array((x, y), dtype=float)
    for coordinate, normal_component, minimum, maximum in (
        (0, n[0], box["left"], box["right"] - 1),
        (1, n[1], box["top"], box["bottom"] - 1),
    ):
        if abs(normal_component) < 1e-12:
            if point[coordinate] < minimum or point[coordinate] > maximum:
                raise Invalid("截线没有穿过当前检查框")
        else:
            first = (minimum - point[coordinate]) / normal_component
            second = (maximum - point[coordinate]) / normal_component
            low = max(low, min(first, second))
            high = min(high, max(first, second))
    if low > high:
        raise Invalid("截线没有穿过当前检查框")
    return max(low, -10000.0), min(high, 10000.0)


def _crossing(ts: np.ndarray, values: np.ndarray, index: int, threshold: float) -> float:
    if index <= 0:
        return float(ts[0])
    a, b = index - 1, index
    denominator = float(values[b] - values[a])
    if abs(denominator) < 1e-9:
        return float(ts[a])
    return float(ts[a] + (threshold - values[a]) / denominator * (ts[b] - ts[a]))


def _threshold_intervals(ts: np.ndarray, values: np.ndarray, threshold: float) -> list[dict]:
    above = values >= threshold
    raw: list[list[int]] = []
    start = None
    for index, is_above in enumerate(above):
        if is_above and start is None:
            start = index
        if start is not None and ((not is_above) or index == len(above) - 1):
            end = index - 1 if not is_above else index
            if end >= start:
                raw.append([start, end])
            start = None

    merged: list[list[int]] = []
    for interval in raw:
        if merged:
            previous = merged[-1]
            gap = ts[interval[0]] - ts[previous[1]]
            if gap <= 0.9:
                previous[1] = interval[1]
                continue
        merged.append(interval)

    result = []
    for left_index, right_index in merged:
        left_known = left_index > 0 and not above[left_index - 1]
        right_known = right_index < len(ts) - 1 and not above[right_index + 1]
        left_t = _crossing(ts, values, left_index, threshold) if left_index > 0 else float(ts[0])
        # Right crossing uses the first below-threshold sample.
        right_t = (_crossing(ts, values, right_index + 1, threshold)
                   if right_index + 1 < len(ts) else float(ts[-1]))
        result.append(dict(left_t=left_t, right_t=right_t,
                           left_known=left_known, right_known=right_known,
                           peak=float(values[left_index:right_index + 1].max())))
    return result


def _refine_side(relative_t: np.ndarray, values: np.ndarray, side_t: float,
                 rising: bool) -> float:
    """Locate a photographed side at half contrast near its threshold crossing."""
    outer_mask = ((relative_t >= side_t - 2.4) & (relative_t <= side_t - 0.55))
    inner_mask = ((relative_t >= side_t + 0.35) & (relative_t <= side_t + 1.5))
    if not rising:
        outer_mask, inner_mask = inner_mask, outer_mask
    if outer_mask.sum() < 2 or inner_mask.sum() < 2:
        return side_t
    outer = float(np.median(values[outer_mask]))
    inner = float(np.median(values[inner_mask]))
    if abs(inner - outer) < 0.08:
        return side_t
    level = (outer + inner) / 2.0
    nearby = np.where(np.abs(relative_t - side_t) <= 1.25)[0]
    for index in nearby:
        if index == 0:
            continue
        before, after = values[index - 1], values[index]
        crossed = before < level <= after if rising else before > level >= after
        if not crossed:
            continue
        denominator = float(after - before)
        if abs(denominator) < 1e-9:
            return float(relative_t[index])
        return float(relative_t[index - 1] +
                     (level - before) / denominator *
                     (relative_t[index] - relative_t[index - 1]))
    return side_t


def measure_transect(image: np.ndarray, box: dict, x: int, y: int,
                     bundle: dict | None = None, paper_level: float | None = None,
                     threshold: float = 0.25, scale: float = 0.1,
                     adopted_angle: float | None = None) -> dict:
    """Measure actual sides along the normal through native point *x, y*."""
    bounds = _coerce_box(box)
    box = bounds
    if bundle is None:
        bundle = find_bundle(image, box, paper_level, threshold, adopted_angle)
    angle = float(bundle["angle_deg"])
    u, n = angle_vectors(angle)
    gray = luma(image)
    if paper_level is None:
        paper_level = bundle.get("paper_level") if isinstance(bundle, dict) else None
    if paper_level is None or paper_level <= 1:
        paper_level = max(1.0, float(np.percentile(
            luma(image[box["top"]:box["bottom"], box["left"]:box["right"]]), 72)))
    darkness = np.clip(1.0 - gray / float(paper_level), 0.0, 1.0)

    low_t, high_t = _clip_to_pixel_centers(float(x), float(y), n, box)
    length = high_t - low_t
    if length <= 1.0:
        raise Invalid("检查框过小，无法沿垂直方向测读")
    sample_count = max(8, int(math.ceil(length / 0.2)) + 1)
    relative_t = np.linspace(low_t, high_t, sample_count)
    coordinates = np.array((y, x), dtype=float)[:, None] + relative_t[None, :] * n[::-1, None]
    # n is (nx, ny); coordinate rows are y,x.
    sample_y = float(y) + relative_t * n[1]
    sample_x = float(x) + relative_t * n[0]
    values = map_coordinates(darkness, [sample_y, sample_x], order=1,
                             mode="constant", cval=0.0)
    values = gaussian_filter1d(values, sigma=0.7, mode="nearest")
    intervals = [item for item in _threshold_intervals(relative_t, values, threshold)
                 if item["right_t"] - item["left_t"] >= 0.9
                 and item["peak"] >= threshold + 0.02]

    point = np.array((x, y), dtype=float)

    def at(t_value: float) -> dict:
        location = point + t_value * n
        return {"x": round(float(location[0]), 2), "y": round(float(location[1]), 2)}

    expected_width = float(bundle.get("expected_width_px") or 4.0)
    stuck_width = max(expected_width * 1.55 + 1.2, expected_width + 4.0)

    rho_point = float(n @ point)
    anchor_global = np.array((box["left"], box["top"])) + np.array((
        (box["right"] - box["left"] - 1) / 2.0,
        (box["bottom"] - box["top"] - 1) / 2.0,
    ))
    s0 = float(u @ (point - anchor_global))

    # Build one result for each detected physical crossing.
    crossings: list[dict] = []
    used_lines: set[str] = set()
    sorted_lines = sorted(bundle["lines"], key=lambda item: item["rho_px"])
    included_lines = [item for item in sorted_lines if item.get("included")]

    for interval_index, interval in enumerate(intervals, 1):
        threshold_left_t, threshold_right_t = interval["left_t"], interval["right_t"]
        run_width_px = threshold_right_t - threshold_left_t
        left_t = threshold_left_t
        right_t = threshold_right_t
        if interval["left_known"]:
            left_t = _refine_side(relative_t, values, threshold_left_t, True)
        if interval["right_known"]:
            right_t = _refine_side(relative_t, values, threshold_right_t, False)
        width_px = right_t - left_t
        center_t = (left_t + right_t) / 2.0
        center_rho = rho_point + center_t
        candidate_lines = []
        for line in included_lines:
            expected_t = float(line["rho_px"]) - rho_point
            if left_t - expected_width <= expected_t <= right_t + expected_width:
                candidate_lines.append(line)
        line_id = candidate_lines[0]["id"] if len(candidate_lines) == 1 else None
        if line_id:
            used_lines.add(line_id)
        if len(candidate_lines) >= 2:
            for line in candidate_lines:
                used_lines.add(line["id"])

        # Gradient evidence at both photographed sides.
        gradients = np.gradient(values, relative_t)
        side_strengths = []
        for side_t in (left_t, right_t):
            nearby = np.abs(relative_t - side_t) <= 0.8
            side_strengths.append(float(np.max(np.abs(gradients[nearby]))) if nearby.any() else 0.0)
        edge_strong = min(side_strengths) >= 0.025
        sides_known = interval["left_known"] and interval["right_known"]

        status = "measured"
        reason = "实拍两侧可辨"
        width_value: float | None = width_px
        if not sides_known:
            status, reason, width_value = "boundary", "一侧落在检查框边界，实拍两侧不完整", None
        elif not candidate_lines:
            status, reason, width_value = "outside_bundle", "不属于已确认墨条束，不纳入条宽节距", None
        elif len(candidate_lines) >= 2 or run_width_px >= stuck_width or width_px >= stuck_width:
            status, reason, width_value = "stuck", "与相邻墨条粘连或两侧被污墨遮盖，本道不计宽", None
        elif not edge_strong:
            status, reason, width_value = "ambiguous", "边缘反差不足，无法确认实拍两侧", None

        crossing_record = {
            "index": interval_index,
            "line_id": line_id,
            "line_ids": [line["id"] for line in candidate_lines],
            "status": status,
            "reason": reason,
            "left": at(left_t),
            "right": at(right_t),
            "center": at(center_t),
            "left_t": round(left_t, 3),
            "right_t": round(right_t, 3),
            "x1": at(left_t)["x"], "y1": at(left_t)["y"],
            "x2": at(right_t)["x"], "y2": at(right_t)["y"],
            "threshold_width_px": round(run_width_px, 3),
            "width_px": None if width_value is None else round(width_value, 3),
            "width_pixels": None if width_value is None else max(1, int(round(width_value))),
            "width_mm": None if width_value is None else round(width_value * scale, 5),
            "edge_strength": [round(side_strengths[0], 4), round(side_strengths[1], 4)],
            "pitch_to_next_px": None,
            "pitch_to_next_mm": None,
        }
        crossing_record["side_a"] = crossing_record["left"]
        crossing_record["side_b"] = crossing_record["right"]
        crossing_record["unmeasurable"] = status != "measured"
        crossing_record["bridged"] = status == "stuck"
        crossing_record["merged"] = status == "stuck"
        crossing_record["obscured"] = status in {"stuck", "ambiguous", "boundary"}
        crossings.append(crossing_record)

    # Bundle slots make gaps explicit without inventing a side pair.  Pitches
    # are assigned in bundle order, so an extra out-of-bundle mark cannot become
    # the "next strip" and a missing/stuck slot is never bridged numerically.
    line_results = []
    for line in included_lines:
        expected_t = float(line["rho_px"]) - rho_point
        if not (low_t - 1.0 <= expected_t <= high_t + 1.0):
            continue
        matching = [c for c in crossings if line["id"] in c.get("line_ids", [])]
        if matching:
            crossing = matching[0]
            line_results.append({
                "line_id": line["id"], "status": crossing["status"],
                "reason": crossing["reason"], "crossing_index": crossing["index"],
                "center": crossing["center"],
                "width_px": crossing["width_px"], "width_mm": crossing["width_mm"],
                "width_pixels": crossing.get("width_pixels"),
                "pitch_to_next_px": None, "pitch_to_next_mm": None,
                "edge_pitch_to_next_px": None, "edge_pitch_to_next_mm": None,
                "gap_to_next_px": None, "gap_to_next_mm": None,
                "opening_px": None, "opening_mm": None,
            })
        else:
            in_evidence = any(a - 1.0 <= s0 <= b + 1.0 for a, b in line.get("s_segments", []))
            status = "gap" if not in_evidence else "ambiguous"
            reason = "该处原线断缺，看不清，留空" if status == "gap" else "未找到可辨实拍两侧，留空"
            line_results.append({
                "line_id": line["id"], "status": status, "reason": reason,
                "crossing_index": None, "center": None,
                "width_px": None, "width_mm": None, "width_pixels": None,
                "pitch_to_next_px": None, "pitch_to_next_mm": None,
                "edge_pitch_to_next_px": None, "edge_pitch_to_next_mm": None,
                "gap_to_next_px": None, "gap_to_next_mm": None,
                "opening_px": None, "opening_mm": None,
            })

    crossing_by_index = {crossing["index"]: crossing for crossing in crossings}
    for index, item in enumerate(line_results):
        crossing = crossing_by_index.get(item["crossing_index"])
        if crossing is None or crossing["status"] != "measured":
            continue
        for following in line_results[index + 1:]:
            following_crossing = crossing_by_index.get(following["crossing_index"])
            if following_crossing is None:
                break
            if following_crossing["status"] != "measured":
                break
            pitch_px = math.dist(
                (crossing["center"]["x"], crossing["center"]["y"]),
                (following_crossing["center"]["x"], following_crossing["center"]["y"]),
            )
            pitch_px = round(pitch_px, 3)
            edge_pitch_px = round(following_crossing["left_t"] - crossing["left_t"], 3)
            gap_px = following_crossing["left_t"] - crossing["right_t"]
            gap_px = round(max(0.0, gap_px), 3)
            item["next_line_id"] = following["line_id"]
            item["pitch_to_next_px"] = pitch_px
            item["pitch_to_next_mm"] = round(pitch_px * scale, 5)
            item["edge_pitch_to_next_px"] = edge_pitch_px
            item["edge_pitch_to_next_mm"] = round(edge_pitch_px * scale, 5)
            item["gap_to_next_px"] = gap_px
            item["gap_to_next_mm"] = round(gap_px * scale, 5)
            item["opening_px"] = gap_px
            item["opening_mm"] = item["gap_to_next_mm"]
            crossing["next_line_id"] = following["line_id"]
            crossing["pitch_to_next_px"] = pitch_px
            crossing["pitch_to_next_mm"] = item["pitch_to_next_mm"]
            crossing["edge_pitch_to_next_px"] = edge_pitch_px
            crossing["edge_pitch_to_next_mm"] = item["edge_pitch_to_next_mm"]
            crossing["gap_to_next_px"] = gap_px
            crossing["gap_to_next_mm"] = item["gap_to_next_mm"]
            crossing["opening_px"] = gap_px
            crossing["opening_mm"] = item["gap_to_next_mm"]
            break

    measured = [item for item in crossings if item["status"] == "measured"]
    bundle_crossings = [item for item in crossings if item.get("line_ids")]
    pitches = [item["pitch_to_next_mm"] for item in line_results
              if item["pitch_to_next_mm"] is not None]
    transect = {
        "start": at(low_t), "end": at(high_t),
        "length_px": round(length, 2),
        "angle_deg": bundle["normal_angle_deg"],
        "point": {"x": int(x), "y": int(y)},
    }
    summary_parts = [
        f"沿 {bundle['normal_angle_deg']:.1f}° 垂直穿过已采用墨条束",
        f"束内匹配 {len(bundle_crossings)} 处，其中 {len(measured)} 道实拍两侧可量",
    ]
    invalid = [c for c in bundle_crossings if c["status"] != "measured"]
    if invalid:
        summary_parts.append("留空：" + "、".join(
            f"{c.get('line_id') or ('第' + str(c['index']) + '道')}（{c['reason'].split('，')[0]}）"
            for c in invalid))
    summary = "；".join(summary_parts) + "。"

    for item in line_results:
        item["width"] = item["width_mm"]
        item["measurable"] = item["status"] == "measured"
        item["bridged"] = item["status"] == "stuck"
        item["merged"] = item["status"] == "stuck"
        item["pitch"] = item["pitch_to_next_mm"]
        item["pitch_mm"] = item["pitch_to_next_mm"]
        item["pitch_px"] = item["pitch_to_next_px"]
        item["gap"] = item["gap_to_next_mm"]
        item["opening"] = item["opening_mm"]
    for crossing in crossings:
        crossing["width"] = crossing["width_mm"]
        crossing["pitch"] = crossing["pitch_to_next_mm"]
        crossing["pitch_mm"] = crossing["pitch_to_next_mm"]
        crossing["pitch_px"] = crossing["pitch_to_next_px"]
        crossing["gap"] = crossing.get("gap_to_next_mm")
        crossing["opening"] = crossing.get("opening_mm")

    result = {
        "bundle": bundle,
        "stripe_bundle": bundle,
        "plan": bundle,
        "angle": bundle["angle_deg"],
        "angle_deg": bundle["angle_deg"],
        "normal_angle": bundle["normal_angle_deg"],
        "normal_angle_deg": bundle["normal_angle_deg"],
        "transect": transect,
        "measurements": crossings,
        "crossing_measurements": crossings,
        "stripe_measurements": line_results,
        "line_measurements": line_results,
        "line_results": line_results,
        "results": line_results,
        "rows": line_results,
        "crossings": crossings,
        "stripes": crossings,
        "visible_crossings": crossings,
        "widths_mm": [item["width_mm"] for item in line_results],
        "pitches_mm": pitches,
        "pitch_mm": pitches,
        "width_mm": [item["width_mm"] for item in line_results],
        "measured_count": len(measured),
        "scale": scale,
        "summary": summary,
        # Convenience flat marker list for canvas/test consumers.
        "marks": [mark for crossing in crossings if crossing["status"] == "measured"
                  for mark in (
            {**crossing["left"], "kind": "side", "crossing": crossing["index"]},
            {**crossing["right"], "kind": "side", "crossing": crossing["index"]},
        )],
    }
    return _jsonable(result)


# Common verb aliases for callers/tests describing the same operation.
analyze_stripes = find_bundle
detect_stripe_bundle = find_bundle
measure_stripes = measure_transect
measure_stripe_widths = measure_transect
perpendicular_profile = measure_transect
