"""拆单测试：历史随袋迁移、跨组倒袋退回、失败不改原单、改动后重新办理。"""
import os
import re
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from app import create_app
import db as dbmod


@pytest.fixture()
def client():
    os.environ["DATABASE_PATH"] = os.path.join(
        tempfile.mkdtemp(prefix="seedcheck-split-"), "test.db"
    )
    app = create_app()
    app.config.update(TESTING=True)
    with app.test_client() as c:
        yield c


def new_case(client, name="测试单"):
    r = client.post("/cases", data={"name": name})
    assert r.status_code == 302
    return int(r.headers["Location"].rstrip("/").split("/")[-1])


def set_bags(client, cid, bags):
    data = {}
    for i, (t, w) in enumerate(bags, start=1):
        data[f"total_{i}"] = t
        data[f"wrong_{i}"] = w
    return client.post(f"/case/{cid}/bags", data=data, follow_redirects=True)


def add_op(client, cid, src, dst, amount):
    return client.post(
        f"/case/{cid}/ops",
        data={"src": src, "dst": dst, "amount": amount},
        follow_redirects=True,
    )


def measure(client, cid, step, bag, wrong):
    return client.post(
        f"/case/{cid}/measure",
        data={"after_step": step, "bag": bag, "wrong": wrong},
        follow_redirects=True,
    )


def current_revision(client, cid):
    html = client.get(f"/case/{cid}").get_data(as_text=True)
    match = re.search(r'name="revision" value="(\d+)"', html)
    assert match, "核对页应有拆单表单与修订号"
    return int(match.group(1))


def split(client, cid, moved, revision=None, new_name=None):
    if revision is None:
        revision = current_revision(client, cid)
    data = {"move": [str(b) for b in moved], "revision": revision}
    if new_name:
        data["new_name"] = new_name
    return client.post(f"/case/{cid}/split", data=data)


def split_result(client, cid, moved, **kw):
    """返回 (重定向目标路径, 打开后的页面 HTML)。"""
    r = split(client, cid, moved, **kw)
    assert r.status_code == 302
    path = r.headers["Location"]
    html = client.get(path).get_data(as_text=True)
    return path, html


def new_id_from(path):
    match = re.match(r"^/case/(\d+)$", path)
    assert match, f"拆单成功应跳到新单，实际跳到 {path}"
    return int(match.group(1))


def results(client, cid):
    return client.get(f"/case/{cid}/results.json").get_json()["results"]


def db_rows(cid):
    db = dbmod.get_db()
    return {
        "bags": [
            dict(r)
            for r in db.execute(
                "SELECT * FROM bags WHERE case_id=? ORDER BY bag_no", (cid,)
            )
        ],
        "ops": [
            dict(r)
            for r in db.execute(
                "SELECT * FROM ops WHERE case_id=? ORDER BY seq", (cid,)
            )
        ],
        "ms": [
            dict(r)
            for r in db.execute(
                "SELECT * FROM measurements WHERE case_id=? ORDER BY id", (cid,)
            )
        ],
    }


def case_ids(client):
    html = client.get("/").get_data(as_text=True)
    return sorted(int(x) for x in re.findall(r'href="/case/(\d+)"', html))


def test_split_keeps_bags_and_history(client):
    cid = new_case(client, "两批混记")
    set_bags(client, cid, [(100, 10), (0, 0), (100, 7), (0, 0)])
    # 第 1、3 次属于 1/2 组；第 2 次属于 3/4 组；两组交错登记。
    add_op(client, cid, 1, 2, 30)
    add_op(client, cid, 3, 4, 40)
    add_op(client, cid, 1, 2, 20)
    # 补记：原单 1 号在第 2 次倒袋后 = 0；4 号在第 1 次（本组首次之前）后 = 0。
    measure(client, cid, 2, 1, 0)
    measure(client, cid, 1, 4, 0)
    before = {r["bag"]: r for r in results(client, cid)}

    path, html = split_result(client, cid, [3, 4], new_name="第二批")
    assert "已拆单" in html
    new_id = new_id_from(path)

    old = db_rows(cid)
    new = db_rows(new_id)
    # 袋号原样保留，各在各单。
    assert [b["bag_no"] for b in old["bags"]] == [1, 2]
    assert [b["bag_no"] for b in new["bags"]] == [3, 4]
    assert new["bags"][0]["init_total"] == 100 and new["bags"][0]["init_wrong"] == 7
    # 各单倒袋按原先后重新编号。
    assert [(o["seq"], o["src"], o["dst"], o["amount"]) for o in old["ops"]] == [
        (1, 1, 2, 30),
        (2, 1, 2, 20),
    ]
    assert [(o["seq"], o["src"], o["dst"], o["amount"]) for o in new["ops"]] == [
        (1, 3, 4, 40),
    ]
    # 补记仍对应当时的袋子状态：原单 1 号第 2 次后，原组当时只发生了一次倒袋
    # → 原组第 1 次后；原单 4 号第 1 次后（新组首次之前）→ 初始。
    assert [(m["after_step"], m["bag_no"], m["wrong"]) for m in old["ms"]] == [
        (1, 1, 0)
    ]
    assert [(m["after_step"], m["bag_no"], m["wrong"]) for m in new["ms"]] == [
        (0, 4, 0)
    ]
    # 拆单不改变任何一只袋的核算范围。
    after = {r["bag"]: r for r in results(client, cid)}
    after.update({r["bag"]: r for r in results(client, new_id)})
    for bag, row in after.items():
        for field in ("min_wrong", "max_wrong", "total", "releasable"):
            assert row[field] == before[bag][field]
    # 两单可独立登记与核算。
    assert "已补记" in measure(client, new_id, 1, 3, 3).get_data(as_text=True)
    assert results(client, new_id) and results(client, cid)


def test_cross_group_op_rejected_with_original_steps(client):
    cid = new_case(client, "跨组倒袋")
    set_bags(client, cid, [(100, 10), (0, 0), (0, 0)])
    add_op(client, cid, 1, 2, 30)  # 原第 1 次，组内
    add_op(client, cid, 1, 3, 20)  # 原第 2 次，跨组
    add_op(client, cid, 1, 2, 10)  # 原第 3 次，组内
    before = db_rows(cid)
    path, html = split_result(client, cid, [3])
    assert path == f"/case/{cid}"  # 退回原单
    assert "拆单已退回" in html
    assert "原单第 2 次倒袋" in html and "第1袋 → 第3袋" in html
    # 未生成新单，原单一点没变。
    assert db_rows(cid) == before
    assert case_ids(client) == [cid]

    # 勾 1、2（不含 3）时第 2 次同样跨组，也必须退回。
    path, html = split_result(client, cid, [1, 2])
    assert path == f"/case/{cid}"
    assert "拆单已退回" in html and "原单第 2 次倒袋" in html
    assert db_rows(cid) == before
    assert case_ids(client) == [cid]


def test_split_failures_do_not_touch_either_case(client):
    cid = new_case(client, "非法勾选")
    set_bags(client, cid, [(10, 2), (10, 1)])
    before = db_rows(cid)
    _, html = split_result(client, cid, [])
    assert "至少勾选" in html
    _, html = split_result(client, cid, [1, 2])
    assert "至少要留一只" in html
    _, html = split_result(client, cid, [9])
    assert "不存在" in html
    assert db_rows(cid) == before
    assert case_ids(client) == [cid]


def test_stale_split_requires_retry(client):
    cid = new_case(client, "期间改动")
    set_bags(client, cid, [(100, 10), (0, 0), (0, 0)])
    add_op(client, cid, 1, 2, 30)
    stale_rev = current_revision(client, cid)
    # 拿着页面上的旧修订号提交，期间原单又登记了一次倒袋。
    add_op(client, cid, 1, 3, 10)
    before = db_rows(cid)
    path, html = split_result(client, cid, [2], revision=stale_rev)
    assert path == f"/case/{cid}"
    assert "拆单期间原核对单有改动" in html and "重新办理" in html
    assert db_rows(cid) == before
    assert case_ids(client) == [cid]
    # 重新打开页面拿到新修订号后可正常办理（此例中已跨组，仍会按跨组退回）。
    path, html = split_result(client, cid, [2])
    assert path == f"/case/{cid}" and "拆单已退回" in html


def test_split_without_history(client):
    cid = new_case(client, "无历史拆单")
    set_bags(client, cid, [(10, 3), (5, 0), (7, 2)])
    path, html = split_result(client, cid, [2])
    assert "已拆单" in html
    new_id = new_id_from(path)
    assert [b["bag_no"] for b in db_rows(cid)["bags"]] == [1, 3]
    assert [b["bag_no"] for b in db_rows(new_id)["bags"]] == [2]
    old = {r["bag"]: r for r in results(client, cid)}
    assert (old[1]["min_wrong"], old[1]["max_wrong"]) == (3, 3)
    assert (old[3]["min_wrong"], old[3]["max_wrong"]) == (2, 2)
    assert results(client, new_id)[0]["total"] == 5


def test_measurement_remap_uses_group_of_measurement(client):
    cid = new_case(client, "补记随袋")
    set_bags(client, cid, [(100, 10), (0, 0), (100, 5), (0, 0)])
    add_op(client, cid, 3, 4, 20)  # 原第 1 次，新组
    add_op(client, cid, 1, 2, 30)  # 原第 2 次，原组
    add_op(client, cid, 3, 4, 10)  # 原第 3 次，新组
    measure(client, cid, 1, 3, 5)  # 原第 1 次后 → 新组第 1 次后
    measure(client, cid, 3, 4, 5)  # 原第 3 次后 → 新组第 2 次后
    measure(client, cid, 2, 1, 0)  # 原第 2 次后 → 原组第 1 次后
    path, html = split_result(client, cid, [3, 4])
    new_id = new_id_from(path)
    new = db_rows(new_id)
    old = db_rows(cid)
    assert [(m["after_step"], m["bag_no"]) for m in new["ms"]] == [(1, 3), (2, 4)]
    assert [(m["after_step"], m["bag_no"]) for m in old["ms"]] == [(1, 1)]
    # 新单可独立补记：初始时点的补记仍按初始错种数校验。
    assert "已补记" in measure(client, new_id, 0, 3, 5).get_data(as_text=True)
    assert "相抵触" in measure(client, new_id, 0, 3, 2).get_data(as_text=True)
