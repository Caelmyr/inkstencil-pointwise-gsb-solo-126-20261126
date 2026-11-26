"""Build cut samples, visual overlays and reproducible source receipts."""

import csv
import json
from io import BytesIO, StringIO
from zipfile import ZIP_DEFLATED, ZipFile

import numpy as np
from PIL import Image, ImageDraw

from . import geometry, grain
from .photo import png
from .store import SIDES

MIME = "application/zip"


def line_csv(metrics):
    stream = StringIO()
    writer = csv.writer(stream)
    writer.writerow(("reference_x", "reference_y", "reference_r", "reference_g", "reference_b", "reference_ink",
                     "impression_x", "impression_y", "impression_r", "impression_g", "impression_b",
                     "impression_ink", "delta", "comparison"))
    for row in metrics["profile"]:
        def values(point):
            if point is None:
                return [""] * 6
            return [point["x"], point["y"], *point["rgb"], point["ink"] if point["ink"] is not None else ""]

        writer.writerow([*values(row["reference"]), *values(row["impression"]),
                         row["delta"] if row["delta"] is not None else "", row["status"]])
    return stream.getvalue().encode()


def marked_image(reference, paired, masks):
    layer = reference.copy()
    if paired is not None and masks is not None:
        area = layer[geometry.box_slice(paired)]
        for kind, color in (("loss", (188, 56, 64)), ("gain", (41, 169, 181))):
            mask = masks[kind]
            area[mask] = (area[mask].astype("uint16") + np.asarray(color, dtype="uint16") * 2) // 3
    return png(Image.fromarray(layer))


def proof(images, settings, metrics, masks, source_sizes=None):
    ref = Image.open(BytesIO(marked_image(images["reference"], metrics["overlap"], masks)))
    impression = Image.fromarray(images["impression"])
    margin, header, footer = 14, 40, 49
    width = max(650, ref.width + impression.width + 3 * margin)
    height = max(ref.height, impression.height) + header + footer
    paper = Image.new("RGB", (width, height), "#151e2c")
    draw = ImageDraw.Draw(paper)
    origin = {"reference": (margin, header), "impression": (ref.width + 2 * margin, header)}
    grain_polygon = None
    if settings.get("cut_mode") == "grain" and settings.get("grain_window") and source_sizes:
        grain_polygon = grain.resolve_grain(settings, source_sizes)["polygon"]
    for side, image in zip(SIDES, (ref, impression)):
        x, y = origin[side]
        paper.paste(image, (x, y))
        draw.text((x, 15), side.upper(), fill="#f3dac1")
        scope = settings["box"]
        cut = settings["cut"]
        current_row = settings["row"]
        if side == "impression":
            dx, dy = settings["dx"], settings["dy"]
            scope, cut = geometry.shift(scope, dx, dy), geometry.shift(cut, dx, dy)
            current_row += dy
        for bounds, color in ((scope, "#fff0ba"), (cut, "#66d8ca")):
            frame = clipped_rectangle(bounds, image.size)
            if frame is not None:
                draw.rectangle((frame[0] + x, frame[1] + y, frame[2] + x, frame[3] + y),
                               outline=color, width=2)
        if grain_polygon is not None:
            offset_x = settings["dx"] if side == "impression" else 0
            offset_y = settings["dy"] if side == "impression" else 0
            points = [(px + offset_x + x, py + offset_y + y)
                      for px, py in grain_polygon]
            draw.line(points + [points[0]], fill="#e8c15f", width=2)
        if 0 <= current_row < image.height:
            draw.line((x, y + current_row, x + image.width - 1, y + current_row), fill="#dc8968")
    stats = metrics["coverage"]
    draw.text((margin, height - 31), f"LOSS {stats['loss']} px / GAIN {stats['gain']} px / "
              f"NO PAIR {stats['unobserved']} px / SOURCE SHIFT ({settings['dx']}, {settings['dy']})",
              fill="#f3dac1")
    return png(paper)


def clipped_rectangle(bounds, size):
    paired = geometry.overlap(bounds, size, 0, 0)
    if paired is None:
        return None
    return paired["left"], paired["top"], paired["right"] - 1, paired["bottom"] - 1


def receipt(card, originals, images, metrics, masks):
    output = BytesIO()
    summary = {name: value for name, value in metrics.items() if name != "profile"}
    source_sizes = geometry.sizes(card)
    with ZipFile(output, "w", ZIP_DEFLATED) as stream:
        for side, data in originals.items():
            stream.writestr(f"{side}.png", data)
        stream.writestr("reading.json", json.dumps({"card": card, **summary}, ensure_ascii=False, indent=2))
        stream.writestr("source-line.csv", line_csv(metrics))
        stream.writestr("comparison-proof.png",
                        proof(images, card["settings"], metrics, masks, source_sizes))
    return output.getvalue()


def paired_cut(images, card):
    settings = card["settings"]
    source_sizes = geometry.sizes(card)
    buffers = BytesIO()
    with ZipFile(buffers, "w", ZIP_DEFLATED) as stream:
        if settings.get("cut_mode") == "grain":
            resolved = geometry.resolve_cut(settings, source_sizes)
            cx, cy = resolved["center"]
            angle, width, height = resolved["angle"], resolved["width"], resolved["height"]
            for side in SIDES:
                offset_x = settings["dx"] if side == "impression" else 0
                offset_y = settings["dy"] if side == "impression" else 0
                sample = grain.rotated_cut(images[side], (cx + offset_x, cy + offset_y),
                                           angle, width, height)
                stream.writestr(f"{side}-cut.png", png(Image.fromarray(sample)))
            size_mm = [width * settings["scale"], height * settings["scale"]]
            cut_json = {"revision": card["revision"], "mode": "grain",
                        "center": {"x": cx, "y": cy}, "angle_deg": angle,
                        "reference_polygon": [[round(x, 3), round(y, 3)]
                                              for x, y in resolved["polygon"]],
                        "impression_polygon": [[round(x + settings["dx"], 3),
                                                round(y + settings["dy"], 3)]
                                               for x, y in resolved["polygon"]],
                        "size_mm": size_mm}
        else:
            a, b = geometry.resolve_cut(settings, source_sizes)
            for side, bounds in zip(SIDES, (a, b)):
                crop = Image.fromarray(images[side][geometry.box_slice(bounds)])
                stream.writestr(f"{side}-cut.png", png(crop))
            size_mm = [(a["right"] - a["left"]) * settings["scale"],
                       (a["bottom"] - a["top"]) * settings["scale"]]
            cut_json = {"revision": card["revision"], "mode": "manual",
                        "reference": a, "impression": b, "size_mm": size_mm}
        stream.writestr("cut.json", json.dumps(cut_json, indent=2))
    return buffers.getvalue()
