"""Keep reference, impression and physical cut coordinates explicit."""

from image_lab.validation import Invalid, integer, number, object_value


def rectangle(value, size, label):
    value = object_value(value, label)
    width, height = size
    left = integer(value.get("left"), f"{label}左边", 0, width - 1)
    top = integer(value.get("top"), f"{label}上边", 0, height - 1)
    right = integer(value.get("right"), f"{label}右边", left + 1, width)
    bottom = integer(value.get("bottom"), f"{label}下边", top + 1, height)
    return dict(left=left, top=top, right=right, bottom=bottom)


def sizes(card):
    return {side: (source["width"], source["height"]) for side, source in card["sources"].items()}


def defaults(source_sizes):
    width, height = source_sizes["reference"]
    box = dict(left=width // 8, top=height // 5, right=width * 7 // 8, bottom=height * 4 // 5)
    settings = dict(box=box, cut=box.copy(), row=height // 2, dx=0, dy=0, scale=0.1, ink_threshold=0.25)
    for side, (source_w, source_h) in source_sizes.items():
        settings[f"paper_{side}"] = dict(left=source_w // 8, top=source_h // 16,
                                         right=source_w // 3, bottom=source_h // 8)
    return settings


def normalize(settings, source_sizes):
    width, height = source_sizes["reference"]
    print_width, print_height = source_sizes["impression"]
    return {
        "box": rectangle(settings.get("box"), (width, height), "检查框"),
        "cut": rectangle(settings.get("cut"), (width, height), "裁样框"),
        "row": integer(settings.get("row"), "参考原行", 0, height - 1),
        "dx": integer(settings.get("dx"), "位移 X", -width, print_width),
        "dy": integer(settings.get("dy"), "位移 Y", -height, print_height),
        "scale": number(settings.get("scale"), "毫米每像素", 0.001, 50),
        "ink_threshold": number(settings.get("ink_threshold"), "墨量阈值", 0.01, 0.95),
        **{f"paper_{side}": rectangle(settings.get(f"paper_{side}"), size, "纸底参照框")
           for side, size in source_sizes.items()},
    }


def shift(bounds, dx, dy):
    return dict(left=bounds["left"] + dx, top=bounds["top"] + dy,
                right=bounds["right"] + dx, bottom=bounds["bottom"] + dy)


def overlap(bounds, impression_size, dx, dy):
    width, height = impression_size
    left = max(bounds["left"], -dx)
    top = max(bounds["top"], -dy)
    right = min(bounds["right"], width - dx)
    bottom = min(bounds["bottom"], height - dy)
    if right <= left or bottom <= top:
        return None
    return dict(left=left, top=top, right=right, bottom=bottom)


def box_slice(bounds):
    return slice(bounds["top"], bounds["bottom"]), slice(bounds["left"], bounds["right"])


def contains(bounds, x, y):
    return bounds["left"] <= x < bounds["right"] and bounds["top"] <= y < bounds["bottom"]


def resolve_cut(settings, source_sizes):
    bounds = settings["cut"]
    dx, dy = settings["dx"], settings["dy"]
    if overlap(bounds, source_sizes["impression"], dx, dy) != bounds:
        raise Invalid("裁样框跨出留样原片，请缩小裁样框或改正位移。")
    return bounds, shift(bounds, dx, dy)
