"""Serve paired screen-print measurements and the photo preparation workspace."""

import os
from io import BytesIO
from pathlib import Path

from flask import Blueprint, jsonify, render_template, request, send_file, url_for

from image_lab import create_app as preparation_app
from image_lab.validation import Invalid, choice, integer, number, object_value

from . import analysis, demo, exports, geometry, photo, stripes
from .store import SIDES, Cards


def download(data, mime, filename):
    return send_file(BytesIO(data), mimetype=mime, max_age=0, download_name=filename, as_attachment=True)


def create_app(directory=None):
    root = Path(directory or os.environ.get("INKSTENCIL_DATA", ".inkstencil-data")).resolve()
    desk = preparation_app(root / "prepare")
    cards = Cards(root / "cards")
    api = Blueprint("inkstencil", __name__, url_prefix="/inkstencil")

    @desk.get("/")
    def home():
        return render_template("inkstencil.html")

    @api.get("/health")
    def health():
        return jsonify(status="ok", app="inkstencil")

    @api.get("/cards")
    def listing():
        return jsonify(cards=cards.list())

    @api.post("/cards")
    def create():
        request.max_content_length = 38 * 1024 * 1024
        captures = {}
        for side in SIDES:
            upload = request.files.get(side)
            if not upload or not upload.filename:
                raise Invalid("请选择两张样纸原片")
            size, image = photo.decode(upload.stream.read(photo.MAX_IMAGE_BYTES + 1))
            captures[side] = (Path(upload.filename).name[:140], size, image)
        return jsonify(cards.create(request.form.get("name", ""), captures)), 201

    @api.post("/practice")
    def practice():
        captures, settings = demo.practice()
        return jsonify(cards.create("练习 · 蓝墨样纸", captures, settings, synthetic=True)), 201

    @api.route("/cards/<key>", methods=["GET", "PATCH"])
    def card(key):
        if request.method == "PATCH":
            return jsonify(cards.update(key, object_value(request.get_json(silent=True), "印样卡设置")))
        return jsonify(cards.read(key))

    @api.get("/cards/<key>/capture/<side>.png")
    def capture(key, side):
        return send_file(cards.photo(key, side), mimetype="image/png", conditional=True)

    def source_files(key):
        card = cards.read(key, request.args.get("revision"))
        paths = {side: cards.photo(key, side) for side in SIDES}
        return card, paths

    def sources(key):
        card, paths = source_files(key)
        return card, {side: photo.pixels(path) for side, path in paths.items()}

    @api.get("/cards/<key>/measurement")
    def measurement(key):
        card, images = sources(key)
        result, _ = analysis.report(images, card["settings"])
        try:
            result["stripe_bundle"] = stripes.find_bundle(
                images["reference"], card["settings"]["box"], None,
                card["settings"]["ink_threshold"],
            )
        except Exception as error:  # stripe assist must not break legacy reading
            result["stripe_bundle"] = None
            result["stripe_bundle_error"] = str(error)
        stripe_x = request.args.get("stripe_x", request.args.get("x"))
        stripe_y = request.args.get("stripe_y", request.args.get("y"))
        if stripe_x is not None and stripe_y is not None:
            try:
                width, height = geometry.sizes(card)["reference"]
                sx = integer(stripe_x, "墨条截线 X", 0, width - 1)
                sy = integer(stripe_y, "墨条截线 Y", 0, height - 1)
                result["stripe_measurement"] = stripes.measure_transect(
                    images["reference"], card["settings"]["box"], sx, sy,
                    bundle=result["stripe_bundle"], paper_level=None,
                    threshold=card["settings"]["ink_threshold"], scale=card["settings"]["scale"],
                )
            except Exception as error:
                result["stripe_measurement"] = None
                result["stripe_measurement_error"] = str(error)
        try:
            geometry.resolve_cut(card["settings"], geometry.sizes(card))
            cut_ready = True
        except Invalid:
            cut_ready = False
        return jsonify(revision=card["revision"], cut_ready=cut_ready, **result)

    @api.get("/cards/<key>/probe")
    def probe(key):
        card, images = sources(key)
        width, height = geometry.sizes(card)["reference"]
        x = integer(request.args.get("x"), "X", 0, width - 1)
        y = integer(request.args.get("y"), "Y", 0, height - 1)
        settings = card["settings"]
        result = analysis.point(images, settings, analysis.paper_levels(images, settings), x, y)
        stripe_mode = request.args.get("stripe") in {"1", "true", "yes"} or \
            request.args.get("mode") in {"stripe", "bundle"}
        if stripe_mode:
            angle = optional_angle()
            if angle is None:
                angle = settings.get("stripe_angle")
            bundle = stripes.find_bundle(
                images["reference"], settings["box"], None,
                settings["ink_threshold"], angle,
            ) if angle is not None else None
            result["stripe"] = stripes.measure_transect(
                images["reference"], settings["box"], x, y, bundle=bundle,
                paper_level=None, threshold=settings["ink_threshold"],
                scale=settings["scale"], adopted_angle=angle,
            )
        return jsonify(revision=card["revision"], **result)

    def stripe_context(key):
        card, images = sources(key)
        return card, images, card["settings"]

    def optional_angle():
        raw = request.args.get("angle", request.args.get("stripe_angle"))
        if raw is None or raw == "":
            return None
        return number(raw, "墨条束方向", -360.0, 360.0)

    def request_xy(width, height):
        x_raw = request.args.get("x", request.args.get("px", request.args.get("click_x")))
        y_raw = request.args.get("y", request.args.get("py", request.args.get("click_y")))
        point = request.args.get("point")
        if point and (x_raw is None or y_raw is None):
            parts = str(point).replace(";", ",").split(",")
            if len(parts) >= 2:
                x_raw, y_raw = parts[0].strip(), parts[1].strip()
        return (integer(x_raw, "X", 0, width - 1),
                integer(y_raw, "Y", 0, height - 1))

    @api.get("/cards/<key>/stripe-bundle")
    @api.get("/cards/<key>/stripe-plan")
    @api.get("/cards/<key>/stripe-direction")
    @api.get("/cards/<key>/stripes/bundle")
    @api.get("/cards/<key>/stripe/bundle")
    @api.get("/cards/<key>/bundle")
    @api.get("/cards/<key>/mesh-bundle")
    @api.get("/cards/<key>/stripe")
    def stripe_bundle(key):
        card, images, settings = stripe_context(key)
        angle = optional_angle()
        if angle is None:
            angle = settings.get("stripe_angle")
        bundle = stripes.find_bundle(
            images["reference"], settings["box"], None,
            settings["ink_threshold"], angle,
        )
        return jsonify(revision=card["revision"], **bundle)

    def calculate_stripe(key):
        card, images, settings = stripe_context(key)
        width, height = geometry.sizes(card)["reference"]
        x, y = request_xy(width, height)
        angle = optional_angle()
        if angle is None:
            angle = settings.get("stripe_angle")
        bundle = stripes.find_bundle(
            images["reference"], settings["box"], None,
            settings["ink_threshold"], angle,
        ) if angle is not None else None
        result = stripes.measure_transect(
            images["reference"], settings["box"], x, y, bundle=bundle,
            paper_level=None, threshold=settings["ink_threshold"],
            scale=settings["scale"], adopted_angle=angle,
        )
        return card, images, result

    @api.get("/cards/<key>/stripe-measure")
    @api.get("/cards/<key>/stripe-measurement")
    @api.get("/cards/<key>/stripe-measurements")
    @api.get("/cards/<key>/measure-stripe")
    @api.get("/cards/<key>/mesh-measure")
    @api.get("/cards/<key>/stripes/measure")
    @api.get("/cards/<key>/stripes/measurement")
    @api.get("/cards/<key>/stripe/measure")
    @api.get("/cards/<key>/stripe-probe")
    def stripe_measure(key):
        card, _, result = calculate_stripe(key)
        return jsonify(revision=card["revision"], **result)

    @api.get("/cards/<key>/stripe-marked.png")
    @api.get("/cards/<key>/stripes/marked.png")
    @api.get("/cards/<key>/stripe-overlay.png")
    def stripe_marked_png(key):
        _, images, result = calculate_stripe(key)
        return send_file(BytesIO(exports.stripe_marked_png(images["reference"], result)),
                         mimetype="image/png", max_age=0)

    @api.get("/cards/<key>/map.png")
    def map_png(key):
        card, images = sources(key)
        papers = analysis.paper_levels(images, card["settings"])
        common, _, masks = analysis.areas(images, card["settings"], papers)
        return send_file(BytesIO(exports.marked_image(images["reference"], common, masks)),
                         mimetype="image/png", max_age=0)

    @api.get("/cards/<key>/export/line.csv")
    def line(key):
        card, images = sources(key)
        metrics, _ = analysis.report(images, card["settings"])
        return download(exports.line_csv(metrics), "text/csv", "inkstencil-source-line.csv")

    @api.get("/cards/<key>/export/proof.png")
    def proof(key):
        card, images = sources(key)
        metrics, masks = analysis.report(images, card["settings"])
        return download(exports.proof(images, card["settings"], metrics, masks), "image/png", "inkstencil-proof.png")

    @api.get("/cards/<key>/export/observation.zip")
    def receipt(key):
        card, paths = source_files(key)
        images = {side: photo.pixels(path) for side, path in paths.items()}
        metrics, masks = analysis.report(images, card["settings"])
        originals = {side: path.read_bytes() for side, path in paths.items()}
        return download(exports.receipt(card, originals, images, metrics, masks), exports.MIME,
                        f"inkstencil-r{card['revision']}.zip")

    @api.get("/cards/<key>/export/cut.zip")
    def cut(key):
        card, images = sources(key)
        return download(exports.paired_cut(images, card), exports.MIME, f"inkstencil-cut-r{card['revision']}.zip")

    @api.post("/cards/<key>/prepare")
    def prepare(key):
        card, paths = source_files(key)
        side = choice(request.args.get("side"), "照片一侧", SIDES)
        image = photo.pixels(paths[side]).astype("float32") / 255
        services = desk.extensions
        asset = services["assets"].put(image, card["sources"][side]["name"])
        project = services["store"].create(f'{card["name"]} · 原片准备')
        services["frames"].add(project["id"], project["revision"], [asset["id"]])
        return jsonify(url=url_for("index", project=project["id"])), 201

    desk.register_blueprint(api)
    return desk
