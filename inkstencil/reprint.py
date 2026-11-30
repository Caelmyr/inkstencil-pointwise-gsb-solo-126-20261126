"""Plan and confirm single-pass strip reprints on the verified scanline."""

from image_lab.validation import Conflict, Invalid

# 定位座只有这两只条头；列区间是参考原列，首末列都算，每单选一只整条压一次。
HEADS = {
    "narrow": {"label": "窄条", "first": 425, "last": 430},
    "wide": {"label": "宽条", "first": 414, "last": 443},
}
MAX_REMAINING = 7  # 补后最长残段至多7个原像素，恰好7个可以
PENDING = "pending"  # 待核
CONFIRMED = "confirmed"  # 已确认


def longest_run(columns):
    """Length of the longest stretch of consecutive integer columns."""
    best = current = 0
    previous = None
    for x in sorted(columns):
        current = current + 1 if previous is not None and x == previous + 1 else 1
        best = max(best, current)
        previous = x
    return best


def head_outcomes(rows):
    """Predict each head's remaining gap and overprint on the verified scanline."""
    loss = {row["reference"]["x"] for row in rows if row["status"] == "loss"}
    observed = {row["reference"]["x"] for row in rows}
    outcomes = {}
    for name, head in HEADS.items():
        pressed = {x for x in observed if head["first"] <= x <= head["last"]}
        outcomes[name] = {
            "longest": longest_run(loss - pressed),
            "overprint": len(pressed - loss),
            "filled": len(pressed & loss),
        }
    return outcomes


def choose_head(outcomes):
    """Pick a dispatchable head: remaining gap at most 7 and never a dominated one."""
    feasible = {name: outcome for name, outcome in outcomes.items()
                if outcome["longest"] <= MAX_REMAINING}
    if not feasible:
        return None

    def dominated(name):
        mine = feasible[name]
        return any(
            other != name
            and candidate["longest"] <= mine["longest"]
            and candidate["overprint"] <= mine["overprint"]
            and (candidate["longest"], candidate["overprint"]) != (mine["longest"], mine["overprint"])
            for other, candidate in feasible.items())

    candidates = [name for name in feasible if not dominated(name)]
    return min(candidates,
               key=lambda name: (feasible[name]["longest"], feasible[name]["overprint"], name))


def plan(rows, row_y):
    """Build a dispatchable order for the verified scanline, or leave the piece to rework."""
    if not rows:
        raise Invalid("参考横截线不在检查框内，这道工序没有可验的截线")
    outcomes = head_outcomes(rows)
    head = choose_head(outcomes)
    if head is None:
        detail = "，".join(f"{HEADS[name]['label']}残段{outcome['longest']}个"
                          for name, outcome in outcomes.items())
        raise Invalid(f"两只条头补后最长残段都超过{MAX_REMAINING}个原像素（{detail}），留给返工")
    head_info = HEADS[head]
    order = {
        "head": head,
        "first_column": head_info["first"],
        "last_column": head_info["last"],
        "row": row_y,
        "promised_longest": outcomes[head]["longest"],
        "overprint": outcomes[head]["overprint"],
        "status": PENDING,
        "return_card": None,
        "return_revision": None,
        "measured_longest": None,
    }
    return order, outcomes


def order_of(card):
    order = card.get("reprint")
    if not isinstance(order, dict):
        raise Invalid("这张印样卡还没有补印单")
    return order


def place(card, order):
    """Store a fresh order; a confirmed order is a record and cannot be reopened."""
    existing = card.get("reprint")
    if isinstance(existing, dict) and existing.get("status") == CONFIRMED:
        raise Conflict("这张印样卡的补印单已确认，不能重开")
    card["reprint"] = order


def select_return(card, return_id, measured, return_revision):
    """Attach the measured return card; any selection change puts the order back to pending."""
    order = order_of(card)
    order.update(status=PENDING, return_card=return_id,
                 return_revision=return_revision, measured_longest=measured)


def confirm(card, measured, return_revision):
    """Confirm only when the return card's measured longest gap keeps the promise."""
    order = order_of(card)
    if not order.get("return_card"):
        raise Invalid("还没有选定回件卡，本单待核")
    if measured > order["promised_longest"]:
        raise Invalid(f"回件实测最长缺印{measured}个原像素，"
                      f"超过本单承诺的{order['promised_longest']}个，不能确认")
    order.update(status=CONFIRMED, measured_longest=measured, return_revision=return_revision)
