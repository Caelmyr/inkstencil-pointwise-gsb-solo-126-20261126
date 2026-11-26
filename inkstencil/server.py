"""Serve paired screen-print measurements and the photo preparation workspace."""

import os
from io import BytesIO
from pathlib import Path

from flask import Blueprint, jsonify, render_template, request, send_file, url_for

from image_lab import create_app as preparation_app
from image_lab.validation import Invalid, choice, integer, object_value

from . import analysis, demo, exports, geometry, grain, photo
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
        cut_ready = geometry.cut_ready(card["settings"], geometry.sizes(card))
        return jsonify(revision=card["revision"], cut_ready=cut_ready, **result)

    @api.post("/cards/<key>/grain-search")
    def grain_search(key):
        card, images = sources(key)
        return jsonify(revision=card["revision"], **grain.search(images, card["settings"]))

    @api.get("/cards/<key>/probe")
    def probe(key):
        card, images = sources(key)
        width, height = geometry.sizes(card)["reference"]
        x = integer(request.args.get("x"), "X", 0, width - 1)
        y = integer(request.args.get("y"), "Y", 0, height - 1)
        settings = card["settings"]
        result = analysis.point(images, settings, analysis.paper_levels(images, settings), x, y)
        return jsonify(revision=card["revision"], **result)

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
        return download(exports.proof(images, card["settings"], metrics, masks,
                                      geometry.sizes(card)),
                        "image/png", "inkstencil-proof.png")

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
