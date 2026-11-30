"""Exercise the reprint-order domain logic and its HTTP flow. Run: python3 tests/test_reprint.py"""

import sys
import tempfile
from io import BytesIO
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from image_lab.validation import Conflict, Invalid
from inkstencil import analysis, demo, reprint
from inkstencil.server import create_app

PASSED = []


def check(label, condition):
    if not condition:
        raise AssertionError(label)
    PASSED.append(label)


def expect_error(label, kind, action):
    try:
        action()
    except kind as error:
        PASSED.append(f"{label}（{error}）")
        return
    raise AssertionError(label + " 没有抛出 " + kind.__name__)


def rows_with_loss(loss_xs, left=90, right=630):
    return [{"reference": {"x": x}, "status": "loss" if x in loss_xs else "both_ink"}
            for x in range(left, right)]


def unit_tests():
    check("空列最长段为0", reprint.longest_run([]) == 0)
    check("单列最长段为1", reprint.longest_run([5]) == 1)
    check("乱序连续列", reprint.longest_run([3, 1, 2, 7, 8, 9, 10]) == 4)
    check("断开的列各算一段", reprint.longest_run([1, 2, 4, 5, 6]) == 3)

    outcomes = reprint.head_outcomes(rows_with_loss(set(range(414, 419))))
    check("窄条压不到414-418", outcomes["narrow"] == {"longest": 5, "overprint": 6, "filled": 0})
    check("宽条补齐414-418", outcomes["wide"] == {"longest": 0, "overprint": 25, "filled": 5})

    outcomes = reprint.head_outcomes(rows_with_loss(set(range(425, 431))))
    check("窄条刚好全补", outcomes["narrow"] == {"longest": 0, "overprint": 0, "filled": 6})
    check("宽条重压24列", outcomes["wide"] == {"longest": 0, "overprint": 24, "filled": 6})

    check("恰好7个可发", reprint.choose_head(
        {"narrow": {"longest": 7, "overprint": 0}, "wide": {"longest": 8, "overprint": 0}}) == "narrow")
    check("8个不可发", reprint.choose_head(
        {"narrow": {"longest": 8, "overprint": 0}, "wide": {"longest": 9, "overprint": 2}}) is None)
    check("互不占优取残段更短", reprint.choose_head(
        {"narrow": {"longest": 7, "overprint": 0}, "wide": {"longest": 6, "overprint": 10}}) == "wide")
    check("被占优的不发", reprint.choose_head(
        {"narrow": {"longest": 5, "overprint": 1}, "wide": {"longest": 5, "overprint": 3}}) == "narrow")
    check("残段更短者占优", reprint.choose_head(
        {"narrow": {"longest": 4, "overprint": 9}, "wide": {"longest": 3, "overprint": 9}}) == "wide")
    check("不可行的不参与占优", reprint.choose_head(
        {"narrow": {"longest": 8, "overprint": 0}, "wide": {"longest": 6, "overprint": 10}}) == "wide")

    expect_error("横截线不在框内不能开单", Invalid, lambda: reprint.plan([], 226))
    expect_error("两只都做不到就返工", Invalid,
                 lambda: reprint.plan(rows_with_loss(set(range(300, 322))), 205))

    order, _ = reprint.plan(rows_with_loss(set(range(425, 431))), 226)
    check("新单待核", order["status"] == reprint.PENDING and order["return_card"] is None)
    check("单上记条头列区间", (order["first_column"], order["last_column"]) == (425, 430))

    card = {}
    reprint.place(card, order)
    expect_error("未选回件不能确认", Invalid, lambda: reprint.confirm(card, 0, 1))
    expect_error("没有单不能选回件", Invalid, lambda: reprint.select_return({}, "a" * 32, 0, 1))
    reprint.select_return(card, "b" * 32, 3, 2)
    check("选回件后仍待核", card["reprint"]["status"] == reprint.PENDING)
    expect_error("实测超承诺不能确认", Invalid, lambda: reprint.confirm(card, 8, 2))
    check("超承诺后仍待核", card["reprint"]["status"] == reprint.PENDING)
    reprint.confirm(card, 0, 2)
    check("实测守承诺即确认", card["reprint"]["status"] == reprint.CONFIRMED)
    expect_error("已确认不能重开", Conflict, lambda: reprint.place(card, order))
    reprint.select_return(card, "c" * 32, 1, 3)
    check("改选回件回到待核", card["reprint"]["status"] == reprint.PENDING)


def practice_rows():
    captures, settings = demo.practice()
    images = {side: np.asarray(Image.open(BytesIO(data)).convert("RGB"))
              for side, (_, _, data) in captures.items()}
    papers = analysis.paper_levels(images, settings)
    return analysis.profile(images, settings, papers), captures, settings


def practice_plan_test():
    rows, _, _ = practice_rows()
    order, outcomes = reprint.plan(rows, 226)
    check("练习样纸窄条预测", outcomes["narrow"] == {"longest": 7, "overprint": 0, "filled": 6})
    check("练习样纸宽条预测", outcomes["wide"] == {"longest": 6, "overprint": 10, "filled": 20})
    check("练习样单选宽条", order["head"] == "wide"
          and order["promised_longest"] == 6 and order["overprint"] == 10)


def png_bytes(array):
    stream = BytesIO()
    Image.fromarray(array).save(stream, format="PNG")
    return stream.getvalue()


def patched_impression(captures):
    """Re-ink the 414–443 strip on the practice impression, as the wide head would."""
    image = np.asarray(Image.open(BytesIO(captures["impression"][2])).convert("RGB")).copy()
    yy, xx = np.mgrid[:458, :720]
    texture = 2 * np.sin(xx * .43 + yy * 1.11) + 1.5 * np.cos(yy * .17 - xx * 1.08)
    fill = np.asarray([74, 101, 120]) * np.array([.91, .94, .94])
    dx, dy = 14, -9  # 缺印区在留样原片坐标里随位移平移
    region = (xx >= 414 + dx) & (xx < 444 + dx) & (yy >= 214 + dy) & (yy < 249 + dy)
    image[region] = (fill + texture[region, None]).astype("uint8")
    return image


def post_pair(client, name, reference_png, impression_array, settings):
    response = client.post("/inkstencil/cards", content_type="multipart/form-data", data={
        "name": name,
        "reference": (BytesIO(reference_png), "ref.png"),
        "impression": (BytesIO(png_bytes(impression_array)), "imp.png"),
    })
    assert response.status_code == 201, response.get_json()
    card = response.get_json()
    response = client.patch(f"/inkstencil/cards/{card['id']}",
                            json={"settings": settings, "revision": card["revision"]})
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def http_tests():
    _, captures, settings = practice_rows()
    with tempfile.TemporaryDirectory() as folder:
        client = create_app(folder).test_client()

        card = client.post("/inkstencil/practice").get_json()
        key = card["id"]
        check("练习卡已开", card["revision"] == 1 and "reprint" not in card)

        response = client.post(f"/inkstencil/cards/{key}/reprint", json={"revision": 1})
        check("开单成功", response.status_code == 201)
        payload = response.get_json()
        order = payload["card"]["reprint"]
        check("单随卡保存", order["head"] == "wide" and order["promised_longest"] == 6
              and order["overprint"] == 10 and order["status"] == "pending")
        check("响应带两只条头预测", payload["heads"]["narrow"]["longest"] == 7
              and payload["heads"]["wide"]["overprint"] == 10)
        revision = payload["card"]["revision"]

        response = client.post(f"/inkstencil/cards/{key}/reprint/confirm", json={"revision": revision})
        check("未选回件确认被拒", response.status_code == 400)

        response = client.post(f"/inkstencil/cards/{key}/reprint/return",
                               json={"revision": revision, "return_card": key})
        check("回件不能是开单原卡", response.status_code == 400)
        response = client.post(f"/inkstencil/cards/{key}/reprint/return",
                               json={"revision": revision, "return_card": "0" * 32})
        check("回件必须真实存在", response.status_code == 400)

        good = post_pair(client, "今天补过的回件", captures["reference"][2],
                         patched_impression(captures), settings)
        bad = post_pair(client, "没补的回件", captures["reference"][2],
                        np.asarray(Image.open(BytesIO(captures["impression"][2])).convert("RGB")), settings)

        response = client.post(f"/inkstencil/cards/{bad['id']}/reprint/return",
                               json={"revision": 2, "return_card": good["id"]})
        check("没开单的卡不能走回件", response.status_code == 400)

        response = client.post(f"/inkstencil/cards/{key}/reprint/return",
                               json={"revision": revision, "return_card": bad["id"]})
        check("选定回件并测读", response.status_code == 200)
        card = response.get_json()
        check("回件实测最长8", card["reprint"]["measured_longest"] == 8
              and card["reprint"]["status"] == "pending")
        response = client.post(f"/inkstencil/cards/{key}/reprint/confirm",
                               json={"revision": card["revision"]})
        check("实测超承诺确认被拒", response.status_code == 400)
        check("拒绝后仍待核", client.get(f"/inkstencil/cards/{key}").get_json()["reprint"]["status"] == "pending")

        card = client.get(f"/inkstencil/cards/{key}").get_json()
        response = client.post(f"/inkstencil/cards/{key}/reprint/return",
                               json={"revision": card["revision"], "return_card": good["id"]})
        card = response.get_json()
        check("改选合格回件实测6", card["reprint"]["measured_longest"] == 6
              and card["reprint"]["status"] == "pending")
        response = client.post(f"/inkstencil/cards/{key}/reprint/confirm",
                               json={"revision": card["revision"]})
        check("守承诺即确认", response.status_code == 200
              and response.get_json()["reprint"]["status"] == "confirmed")
        card = response.get_json()

        response = client.post(f"/inkstencil/cards/{key}/reprint", json={"revision": card["revision"]})
        check("已确认不能重开", response.status_code == 409)

        response = client.post(f"/inkstencil/cards/{key}/reprint/return",
                               json={"revision": card["revision"], "return_card": good["id"]})
        card = response.get_json()
        check("确认后改选回件回到待核", card["reprint"]["status"] == "pending")

        response = client.post(f"/inkstencil/cards/{key}/reprint",
                               json={"revision": card["revision"]})
        check("待核可重新开单", response.status_code == 201)
        card = response.get_json()["card"]
        response = client.post(f"/inkstencil/cards/{key}/reprint/return",
                               json={"revision": 1, "return_card": good["id"]})
        check("旧版本被拒", response.status_code == 409)

        stored = client.get(f"/inkstencil/cards/{key}").get_json()
        check("重开旧单可见", stored["reprint"]["head"] == "wide"
              and stored["reprint"]["promised_longest"] == 6)

        wide, high = np.full((458, 720, 3), 220, dtype="uint8"), None
        reference = wide.copy()
        impression = wide.copy()
        reference[200:211, 100:700] = [40, 60, 80]
        impression[200:211, 100:700] = [40, 60, 80]
        impression[200:211, 300:321] = 220
        rework = post_pair(client, "长缺口样纸", png_bytes(reference), impression, {"row": 205})
        response = client.post(f"/inkstencil/cards/{rework['id']}/reprint",
                               json={"revision": rework["revision"]})
        check("两只都做不到留给返工", response.status_code == 400
              and "返工" in response.get_json()["error"])
        check("返工不留单", "reprint" not in client.get(f"/inkstencil/cards/{rework['id']}").get_json())


def main():
    unit_tests()
    practice_plan_test()
    http_tests()
    print(f"全部 {len(PASSED)} 项通过")
    for label in PASSED:
        print(" ✓", label)


if __name__ == "__main__":
    main()
