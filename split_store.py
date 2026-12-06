"""拆单的事务写入：要么两张单都建好，要么什么都不改。"""
from __future__ import annotations

from solver import Measurement, Model, Op, compute_results
from splitter import SplitError, plan_split
import db as dbmod


class StaleError(Exception):
    """拆单提交时原单已被别的操作改动。"""


def _model_is_consistent(bags, ops, ms):
    model = Model(bags, ops, [Measurement(m["step"], m["bag"], m["wrong"]) for m in ms])
    try:
        compute_results(model)
    except RuntimeError:
        return False
    return True


def apply_split(db, cid, moved, new_name, expected_revision):
    """在一个事务里完成拆单，返回新单 id。

    写入前 BEGIN IMMEDIATE 并重新读取原单修订号；与页面展示勾选页时
    记录的修订号不一致就抛出 StaleError，什么都不写。任何校验失败都
    回滚：不建新单、不改原单。
    """
    db.execute("BEGIN IMMEDIATE")
    try:
        if dbmod.get_revision(db, cid) != expected_revision:
            raise StaleError
        if db.execute("SELECT 1 FROM cases WHERE id=?", (cid,)).fetchone() is None:
            raise SplitError("核对单不存在。")
        bags = {
            r["bag_no"]: (r["init_total"], r["init_wrong"])
            for r in db.execute(
                "SELECT * FROM bags WHERE case_id=? ORDER BY bag_no", (cid,)
            )
        }
        ops = [
            Op(r["src"], r["dst"], r["amount"])
            for r in db.execute(
                "SELECT * FROM ops WHERE case_id=? ORDER BY seq", (cid,)
            )
        ]
        ms_rows = db.execute(
            "SELECT * FROM measurements WHERE case_id=? ORDER BY id", (cid,)
        ).fetchall()

        plan = plan_split(bags, ops, ms_rows, moved)
        if not _model_is_consistent(
            {b: plan.new_bags[b] for b in plan.moved_bags},
            plan.new_ops,
            plan.new_measurements,
        ) or not _model_is_consistent(
            {b: bags[b] for b in plan.remaining_bags},
            plan.remaining_ops,
            plan.remaining_measurements,
        ):
            raise SplitError("按原记录拆出的两张单无法独立核算，拆单已退回，原单不变。")

        new_id = db.execute(
            "INSERT INTO cases(name, revision) VALUES (?, 0)", (new_name,)
        ).lastrowid
        db.executemany(
            "INSERT INTO bags(case_id, bag_no, init_total, init_wrong) VALUES (?,?,?,?)",
            [(new_id, b, t, w) for b, (t, w) in plan.new_bags.items()],
        )
        db.executemany(
            "INSERT INTO ops(case_id, seq, src, dst, amount) VALUES (?,?,?,?,?)",
            [
                (new_id, seq, op.src, op.dst, op.amount)
                for seq, op in enumerate(plan.new_ops, start=1)
            ],
        )
        for m in plan.new_measurements:
            db.execute(
                "INSERT INTO measurements(case_id, after_step, bag_no, wrong, created_at) "
                "VALUES (?,?,?,?, COALESCE(?, datetime('now','localtime')))",
                (new_id, m["step"], m["bag"], m["wrong"], m["created_at"]),
            )

        # 原单：只留剩下的袋；本组倒袋按原先后重新编号；补记移到对应步号。
        marks = ",".join("?" * len(plan.remaining_bags))
        db.execute(
            f"DELETE FROM bags WHERE case_id=? AND bag_no NOT IN ({marks})",
            (cid, *plan.remaining_bags),
        )
        db.execute("DELETE FROM ops WHERE case_id=?", (cid,))
        db.executemany(
            "INSERT INTO ops(case_id, seq, src, dst, amount) VALUES (?,?,?,?,?)",
            [
                (cid, seq, op.src, op.dst, op.amount)
                for seq, op in enumerate(plan.remaining_ops, start=1)
            ],
        )

        # 留下的补记按原 id 逐条改步号；移走的从原单删除。
        kept_rows = [row for row in ms_rows if row["bag_no"] not in plan.moved_bags]
        for row, m in zip(kept_rows, plan.remaining_measurements):
            if row["bag_no"] != m["bag"] or row["wrong"] != m["wrong"]:
                raise SplitError("补记迁移核对失败，拆单已退回，原单不变。")
            db.execute(
                "UPDATE measurements SET after_step=? WHERE id=?",
                (m["step"], row["id"]),
            )
        gone_ids = [row["id"] for row in ms_rows if row["bag_no"] in plan.moved_bags]
        if gone_ids:
            db.execute(
                "DELETE FROM measurements WHERE case_id=? AND id IN (%s)"
                % ",".join("?" * len(gone_ids)),
                (cid, *gone_ids),
            )

        dbmod.bump_revision(db, cid)
        db.commit()
        return new_id
    except Exception:
        db.rollback()
        raise
