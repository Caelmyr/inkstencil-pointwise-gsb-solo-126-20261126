"""Create labeled synthetic screens with an independently shifted impression."""

import numpy as np
from PIL import Image

from .geometry import defaults, shift
from .photo import png


def practice():
    width, height = 720, 458
    yy, xx = np.mgrid[:height, :width]
    texture = 2 * np.sin(xx * .43 + yy * 1.11) + 1.5 * np.cos(yy * .17 - xx * 1.08)
    paper = np.array([224, 215, 194]) + texture[..., None]
    darker_paper = np.array([209, 198, 180]) + texture[..., None] * .8
    reference = paper.copy().astype("uint8")
    impression_base = darker_paper.copy().astype("uint8")
    for pos in (104, 127, 150, 173, 196, 219):
        vertical = (xx >= pos) & (xx < pos + 10) & (yy >= 91) & (yy < 346)
        reference[vertical] = [42, 67, 88]
        impression_base[vertical] = [39, 65, 83]
    for start, end, fill in ((270, 371, [116, 135, 152]), (389, 481, [74, 101, 120]),
                             (501, 596, [45, 69, 93])):
        block = (xx >= start) & (xx < end) & (yy >= 126) & (yy < 316)
        reference[block] = np.asarray(fill) + texture[block, None]
        impression_base[block] = np.asarray(fill) * np.array([.91, .94, .94]) + texture[block, None]

    for x, y in ((66, 68), (655, 73), (70, 387), (643, 378)):
        cross = ((abs(xx - x) <= 13) & (abs(yy - y) <= 2)) | ((abs(xx - x) <= 2) & (abs(yy - y) <= 13))
        reference[cross] = [31, 40, 45]
        impression_base[cross] = [33, 44, 47]

    missing = ((abs(xx - 174 - (yy - 228) * .13) < 5) & (abs(yy - 228) < 30))
    missing |= (xx >= 414) & (xx < 444) & (yy >= 214) & (yy < 249) & ((xx + yy) % 13 < 8)
    impression_base[missing] = darker_paper[missing].astype("uint8")
    extra = ((xx - 610) / 11) ** 2 + ((yy - 244) / 20) ** 2 < 1
    impression_base[extra] = [41, 58, 70]
    dx, dy = 14, -9
    impression = darker_paper.copy().astype("uint8")
    impression[:height + dy, dx:] = impression_base[-dy:, :width - dx]
    source_sizes = {"reference": (width, height), "impression": (width, height)}
    settings = defaults(source_sizes)
    settings.update(dx=dx, dy=dy, row=226)
    settings["paper_impression"] = shift(settings["paper_reference"], dx, dy)
    captures = {
        "reference": ("合成参考样纸.png", (width, height), png(Image.fromarray(reference))),
        "impression": ("合成留样照片.png", (width, height), png(Image.fromarray(impression))),
    }
    return captures, settings
