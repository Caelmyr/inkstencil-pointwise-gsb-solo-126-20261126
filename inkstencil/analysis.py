"""Read paper-relative ink and compare evidence from the real paired pixels."""

import numpy as np

from . import geometry
from .store import SIDES
from .stripes import find_bundle as stripe_bundle
from .stripes import measure_transect as stripe_transect

__all__ = ["stripe_bundle", "stripe_transect"]


def stripe_report(images, settings, x=None, y=None):
    """Convenience wrapper used by callers that expect one analysis entry point."""
    bundle = stripe_bundle(images["reference"], settings["box"], None,
                           settings["ink_threshold"])
    if x is None or y is None:
        return bundle
    return stripe_transect(images["reference"], settings["box"], x, y,
                           bundle=bundle, paper_level=None,
                           threshold=settings["ink_threshold"], scale=settings["scale"])


measure_stripes = stripe_report

LUMA = np.array((0.2126, 0.7152, 0.0722), dtype=np.float32)


def luminance(image):
    return image @ LUMA


def paper_levels(images, settings):
    return {side: float(np.median(luminance(images[side][geometry.box_slice(settings[f"paper_{side}"])])))
            for side in SIDES}


def relative_ink(luma, paper):
    if paper <= 1:
        return None
    return np.clip(1 - np.asarray(luma) / paper, 0, 1)


def source_point(image, paper, x, y):
    sample = image[y, x]
    luma = float(luminance(sample))
    ink = relative_ink(luma, paper)
    return dict(x=x, y=y, rgb=sample.tolist(), luma=round(luma, 4),
                ink=float(ink) if ink is not None else None)


def point(images, settings, papers, x, y):
    reference = source_point(images["reference"], papers["reference"], x, y)
    impression = None
    px, py = x + settings["dx"], y + settings["dy"]
    height, width = images["impression"].shape[:2]
    if 0 <= px < width and 0 <= py < height:
        impression = source_point(images["impression"], papers["impression"], px, py)
    delta = None
    if impression is not None and reference["ink"] is not None and impression["ink"] is not None:
        delta = round(impression["ink"] - reference["ink"], 5)
    return dict(reference=reference, impression=impression, delta=delta,
                in_box=geometry.contains(settings["box"], x, y))


def profile(images, settings, papers):
    box, y = settings["box"], settings["row"]
    if not box["top"] <= y < box["bottom"]:
        return []
    threshold = settings["ink_threshold"]
    rows = []
    for x in range(box["left"], box["right"]):
        row = point(images, settings, papers, x, y)
        if row["delta"] is None:
            status = "unobserved"
        else:
            a = row["reference"]["ink"] >= threshold
            b = row["impression"]["ink"] >= threshold
            status = "both_ink" if a and b else "loss" if a else "gain" if b else "both_paper"
        rows.append(dict(**row, status=status))
    return rows


def print_runs(rows, settings):
    """Report actual contiguous loss stretches on the selected original row."""
    stretches = []
    begin = None
    for index, row in enumerate(rows):
        if row["status"] == "loss":
            if begin is None:
                begin = index
        elif begin is not None:
            stretches.append(rows[begin:index])
            begin = None
    if begin is not None:
        stretches.append(rows[begin:])
    return [
        dict(first=run[0]["reference"]["x"], last=run[-1]["reference"]["x"],
             count=len(run), width_mm=round(len(run) * settings["scale"], 3),
             source_y=run[0]["reference"]["y"], impression_y=run[0]["impression"]["y"])
        for run in stretches
    ]


def areas(images, settings, papers):
    bounds = settings["box"]
    dy, dx = settings["dy"], settings["dx"]
    height, width = images["impression"].shape[:2]
    paired = geometry.overlap(bounds, (width, height), dx, dy)
    count = (bounds["right"] - bounds["left"]) * (bounds["bottom"] - bounds["top"])
    results = dict(compared=0, both_ink=0, both_paper=0, loss=0, gain=0, unobserved=count)
    masks = None
    if paired is not None and min(papers.values()) > 1:
        ref = images["reference"][geometry.box_slice(paired)]
        imp = images["impression"][geometry.box_slice(geometry.shift(paired, dx, dy))]
        threshold = settings["ink_threshold"]
        a = relative_ink(luminance(ref), papers["reference"]) >= threshold
        b = relative_ink(luminance(imp), papers["impression"]) >= threshold
        masks = {"both_ink": a & b, "both_paper": ~a & ~b, "loss": a & ~b, "gain": ~a & b}
        results.update({name: int(mask.sum()) for name, mask in masks.items()})
        results.update(compared=a.size, unobserved=count - a.size)
    return paired, results, masks


def report(images, settings):
    papers = paper_levels(images, settings)
    common, coverage, masks = areas(images, settings, papers)
    rows = profile(images, settings, papers)
    metrics = {
        "paper_levels": {name: round(value, 3) for name, value in papers.items()},
        "overlap": common,
        "coverage": coverage,
        "area_mm2": {name: round(count * settings["scale"] ** 2, 3)
                     for name, count in coverage.items()},
        "profile": rows,
        "loss_runs": print_runs(rows, settings),
    }
    return metrics, masks
