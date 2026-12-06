"""拆单：把一张核对单按袋子分成两张，并保留各自的历史。

拆分规则
--------
- 勾选的袋移入新单，其余袋留在原单；袋号原样保留。
- 只要有一次倒袋的源袋和目标袋分属两组，就拒绝拆单，并列出该倒袋在原单中的步号。
- 两组之间没有倒过袋时，每组袋子的状态历史互不影响：
  - 本组在原单中的倒袋按原先后顺序重新编号（从 1 起）；
  - 补记仍落在“当时袋子状态”对应的时点：原单第 k 步后 → 本组重新编号后的
    第（本组在原单第 k 步及之前已经发生的倒袋次数）步；
  - 两组可各自继续登记倒袋、补记并独立核算。
"""
from __future__ import annotations

from dataclasses import dataclass, field

from solver import Op


class SplitError(Exception):
    """拆单请求不合法（未勾选、勾选全部、袋号不存在等）。"""


class CrossGroupError(SplitError):
    """两组之间曾经倒过袋，不能拆分。"""

    def __init__(self, crossings):
        self.steps = [step for step, _, _ in crossings]
        listed = "、".join(
            f"原单第 {step} 次倒袋（第{src}袋 → 第{dst}袋）" for step, src, dst in crossings
        )
        super().__init__(
            f"拆单已退回：{listed}曾在两组之间倒袋。原单保持不变。"
        )


def measurement_fields(m):
    """把 sqlite3.Row / Measurement / (step, bag, wrong) 统一成四元组。"""
    if hasattr(m, "after_step") and hasattr(m, "bag"):
        return m.after_step, m.bag, m.wrong, getattr(m, "created_at", None)
    try:
        step, bag, wrong = m["after_step"], m["bag_no"], m["wrong"]
    except (TypeError, KeyError, IndexError):
        step, bag, wrong = m
        created_at = None
    else:
        try:
            created_at = m["created_at"]
        except (KeyError, IndexError):
            created_at = None
    return step, bag, wrong, created_at


def remap_step(orig_step, kept_orig_seqs):
    """原单第 orig_step 步后的袋子状态，对应到本组重新编号后的步号。

    别的组的倒袋不触碰本组袋子，所以只需数本组在原时点之前已发生的次数。
    原时点为初始（0）时仍为 0。
    """
    return sum(1 for seq in kept_orig_seqs if seq <= orig_step)


@dataclass
class SplitPlan:
    moved_bags: list
    remaining_bags: list
    new_bags: dict
    new_ops: list
    new_measurements: list = field(default_factory=list)  # [{step, bag, wrong, created_at}]
    remaining_ops: list = field(default_factory=list)
    remaining_measurements: list = field(default_factory=list)
    new_orig_seqs: list = field(default_factory=list)
    remaining_orig_seqs: list = field(default_factory=list)


def plan_split(bags, ops, measurements, moved):
    """生成拆单计划；不合法时抛出 SplitError，不产生任何写入。

    bags: {袋号: (初始总粒数, 初始错种数)}
    ops: 按原先后顺序的 Op 列表
    measurements: 按登记顺序的补记（sqlite3.Row / Measurement / (step, bag, wrong)）
    moved: 要移到新单的袋号
    """
    moved = {int(b) for b in moved}
    all_bags = set(bags)

    if not moved:
        raise SplitError("请至少勾选一只袋移到新核对单。")
    unknown = moved - all_bags
    if unknown:
        bad = "、".join(str(b) for b in sorted(unknown))
        raise SplitError(f"勾选的袋号不存在：{bad}。")
    if not all_bags - moved:
        raise SplitError("至少要留一只袋在原核对单，不能把全部袋都移走。")

    # 袋号原样保留，所以“本组”用原袋号判断即可。
    crossings = [
        (seq, op.src, op.dst)
        for seq, op in enumerate(ops, start=1)
        if (op.src in moved) != (op.dst in moved)
    ]
    if crossings:
        raise CrossGroupError(crossings)

    new_orig_seqs = [seq for seq, op in enumerate(ops, start=1) if op.src in moved]
    remaining_orig_seqs = [
        seq for seq, op in enumerate(ops, start=1) if op.src not in moved
    ]

    def convert(ms, group_bags, kept_orig_seqs):
        out = []
        for m in ms:
            step, bag, wrong, created_at = measurement_fields(m)
            if bag not in group_bags:
                continue
            out.append(
                {
                    "step": remap_step(step, kept_orig_seqs),
                    "bag": bag,
                    "wrong": wrong,
                    "created_at": created_at,
                }
            )
        return out

    return SplitPlan(
        moved_bags=sorted(moved),
        remaining_bags=sorted(all_bags - moved),
        new_bags={b: bags[b] for b in sorted(moved)},
        new_ops=[Op(op.src, op.dst, op.amount) for op in ops if op.src in moved],
        new_measurements=convert(measurements, moved, new_orig_seqs),
        remaining_ops=[
            Op(op.src, op.dst, op.amount) for op in ops if op.src not in moved
        ],
        remaining_measurements=convert(
            measurements, all_bags - moved, remaining_orig_seqs
        ),
        new_orig_seqs=new_orig_seqs,
        remaining_orig_seqs=remaining_orig_seqs,
    )
