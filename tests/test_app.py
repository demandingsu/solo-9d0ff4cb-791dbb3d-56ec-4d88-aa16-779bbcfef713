"""端到端测试：页面流程、确认落库、版本并发控制、无解保留原装配。"""
import re
import sqlite3

import pytest

from gearapp.web import create_app


@pytest.fixture()
def env(tmp_path):
    db_path = str(tmp_path / "test.db")
    app = create_app(db_path=db_path, seed=True)
    app.config["TESTING"] = True
    client = app.test_client()
    return client, db_path


def q1(db_path, sql, args=()):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    row = conn.execute(sql, args).fetchone()
    conn.close()
    return row


def all_rows(db_path, sql, args=()):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return rows


def get_version(db_path):
    return int(q1(db_path, "SELECT value FROM meta WHERE key='version'")["value"])


def slot_map(db_path):
    """{(stage, position): (gear_id, locked)}"""
    return {
        (r["stage"], r["position"]): (r["gear_id"], r["locked"])
        for r in all_rows(db_path, "SELECT * FROM slots")
    }


def gear_id(db_path, part_no):
    return q1(db_path, "SELECT id FROM gears WHERE part_no = ?", (part_no,))["id"]


def solve_and_extract(client, target):
    """提交目标速比，从方案页提取确认表单字段。"""
    resp = client.post("/solve", data={"target": target})
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    fields = dict(re.findall(r'name="(slot_\d+|version|target)" value="([^"]*)"', html))
    assert "version" in fields, html
    return html, fields


def test_index_shows_sample(env):
    client, db_path = env
    resp = client.get("/")
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "P-101" in html and "P-201" in html
    assert "9/49" in html  # 当前总速比
    # 样例闲置件为 6 件备件
    assert "闲置件（6）" in html


def test_full_swap_flow(env):
    client, db_path = env
    before = slot_map(db_path)
    html, fields = solve_and_extract(client, "2/7")
    assert "共改动 <strong>2</strong> 个槽位" in html
    assert "P-201" in html and "P-202" in html
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 302
    after = slot_map(db_path)
    p201, p202 = gear_id(db_path, "P-201"), gear_id(db_path, "P-202")
    p101, p102 = gear_id(db_path, "P-101"), gear_id(db_path, "P-102")
    # 第 1 级换成备件，其余槽位不动
    assert after[(1, "driver")][0] == p201
    assert after[(1, "driven")][0] == p202
    for key in [(2, "driver"), (2, "driven"), (3, "driver"), (3, "driven")]:
        assert after[key] == before[key]
    # P-101/P-102 退为闲置：任何槽位都不引用
    used = {gid for gid, _ in after.values()}
    assert p101 not in used and p102 not in used
    assert p201 in used and p202 in used
    # 版本 +1，总览页反映新速比 2/7
    assert get_version(db_path) == 2
    html = client.get("/").get_data(as_text=True)
    assert "2/7" in html


def test_stale_plan_rejected_after_gear_change(env):
    client, db_path = env
    _, fields = solve_and_extract(client, "2/7")
    # 模拟另一个窗口：录入新齿轮
    resp = client.post("/gears", data={"part_no": "P-301", "teeth": "10"})
    assert resp.status_code == 302
    # 旧方案确认须被拒绝
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 409
    assert "重新计算" in resp.get_data(as_text=True)
    # 装配未被改动
    assert slot_map(db_path)[(1, "driver")][0] == gear_id(db_path, "P-101")


def test_stale_plan_rejected_after_lock_change(env):
    client, db_path = env
    _, fields = solve_and_extract(client, "2/7")
    # 另一个窗口改锁位：把第 3 级主动轮锁定（其余照旧提交）
    data = {
        "sum_1": "100", "driver_1": str(gear_id(db_path, "P-101")),
        "driven_1": str(gear_id(db_path, "P-102")),
        "sum_2": "120", "driver_2": str(gear_id(db_path, "P-103")),
        "driven_2": str(gear_id(db_path, "P-104")),
        "lock_driver_2": "on",
        "sum_3": "80", "driver_3": str(gear_id(db_path, "P-105")),
        "driven_3": str(gear_id(db_path, "P-106")),
        "lock_driver_3": "on",
        "sum_4": "",
    }
    resp = client.post("/assembly", data=data)
    assert resp.status_code == 302
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 409


def test_no_solution_keeps_assembly(env):
    client, db_path = env
    before = slot_map(db_path)
    resp = client.post("/solve", data={"target": "1/97"})
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "无解" in html
    assert slot_map(db_path) == before
    assert get_version(db_path) == 1  # 版本不变


def test_bad_ratio_rejected(env):
    client, db_path = env
    resp = client.post("/solve", data={"target": "7/0"}, follow_redirects=True)
    assert "分母不能为 0" in resp.get_data(as_text=True)


def test_confirm_with_tampered_plan_rejected(env):
    client, db_path = env
    _, fields = solve_and_extract(client, "2/7")
    # 篡改：第 1 级从动轮换成 P-203（齿数和不满足）
    slot2 = q1(
        db_path,
        "SELECT id FROM slots WHERE stage=1 AND position='driven'",
    )["id"]
    fields[f"slot_{slot2}"] = str(gear_id(db_path, "P-203"))
    resp = client.post("/confirm", data=fields)
    assert resp.status_code == 400
    assert "校验失败" in resp.get_data(as_text=True)
    assert slot_map(db_path)[(1, "driven")][0] == gear_id(db_path, "P-102")


def test_assembly_rejects_duplicate_piece(env):
    client, db_path = env
    p201 = str(gear_id(db_path, "P-201"))
    data = {
        "sum_1": "100", "driver_1": p201, "driven_1": p201,  # 同一件占两槽
        "sum_2": "", "sum_3": "", "sum_4": "",
    }
    resp = client.post("/assembly", data=data, follow_redirects=True)
    assert "多个槽位" in resp.get_data(as_text=True)
    # 装配未被改动
    assert slot_map(db_path)[(1, "driver")][0] == gear_id(db_path, "P-101")


def test_gear_delete_rules(env):
    client, db_path = env
    p101 = gear_id(db_path, "P-101")
    resp = client.post(f"/gears/{p101}/delete", follow_redirects=True)
    assert "请先在「装配与锁位」页移出" in resp.get_data(as_text=True)
    assert q1(db_path, "SELECT id FROM gears WHERE id = ?", (p101,)) is not None
    # 闲置件可删
    p201 = gear_id(db_path, "P-201")
    client.post(f"/gears/{p201}/delete")
    assert q1(db_path, "SELECT id FROM gears WHERE id = ?", (p201,)) is None


def test_version_bumps_on_every_mutation(env):
    client, db_path = env
    assert get_version(db_path) == 1
    client.post("/gears", data={"part_no": "P-301", "teeth": "10"})
    assert get_version(db_path) == 2
    client.post(f"/gears/{gear_id(db_path, 'P-301')}/edit",
                data={"part_no": "P-301", "teeth": "12"})
    assert get_version(db_path) == 3
    client.post(f"/gears/{gear_id(db_path, 'P-301')}/delete")
    assert get_version(db_path) == 4


# ---------- 盘车定位 ----------

CRANK_FP_RE = re.compile(r'name="crank_fp" value="([0-9a-f]+)"')


def crank_payload(client, checks, fp=None):
    """构造盘车表单；checks: {stage: (cur_d, tgt_d, cur_n, tgt_n)}。"""
    if fp is None:
        html = client.get("/assembly").get_data(as_text=True)
        fp = CRANK_FP_RE.search(html).group(1)
    data = {"crank_fp": fp}
    for stage, (cd, td, cn, tn) in checks.items():
        data[f"crank_stage_{stage}"] = "on"
        data[f"current_driver_{stage}"] = str(cd)
        data[f"target_driver_{stage}"] = str(td)
        data[f"current_driven_{stage}"] = str(cn)
        data[f"target_driven_{stage}"] = str(tn)
    return data


def crank_json(client, data):
    resp = client.post(
        "/assembly/crank", data=data, headers={"X-Requested-With": "fetch"}
    )
    return resp.status_code, resp.get_json()


def test_assembly_page_has_crank_panel(env):
    client, _ = env
    html = client.get("/assembly").get_data(as_text=True)
    assert "盘车定位" in html
    assert "crank_fp" in html
    assert "当前齿号" in html and "目标齿号" in html


def test_crank_sample_minimum_steps(env):
    client, _ = env
    # 样例：30/70、50/70、30/50，输入轴步数因子 1、5/7、15/49。
    # 只选第 1 级、全取 0 号齿：n≡0(30)、n≡0(70) -> 最小 210 步。
    status, body = crank_json(client, crank_payload(client, {1: (0, 0, 0, 0)}))
    assert status == 200 and body["ok"]
    assert body["result"]["steps"] == 210

    status, body = crank_json(
        client, crank_payload(client, {1: (0, 0, 0, 0), 2: (0, 0, 0, 0), 3: (0, 0, 0, 0)})
    )
    assert status == 200 and body["ok"]
    assert body["result"]["steps"] == 1470
    assert body["result"]["period"] == 1470


def test_crank_individual_feasible_not_simultaneous(env):
    """分别可达但无法同时到位：构造一个齿比 1/2 的两级轮系。

    改为：第 1 级 10/20、第 2 级 10/20（齿数和 30/30），m2 = n·10/20 = n/2。
    - 第 1 级从动轮 0→10 号齿：n ≡ 10 (mod 20)，即 n 为奇数；
    - 第 2 级两轮 0 号齿到位：n/2 ≡ 0 (mod 20)，即 n 为 40 的倍数。
    两级各自有解（10 步、40 步），放在一起奇偶冲突，无法同时到位。
    """
    client, db_path = env
    # 新增齿轮并装配：第 1 级 A1(10)/B1(20)，第 2 级 A2(10)/B2(20)
    for part, teeth in (("A1", 10), ("B1", 20), ("A2", 10), ("B2", 20)):
        client.post("/gears", data={"part_no": part, "teeth": str(teeth)})
    ids = {p: gear_id(db_path, p) for p in ("A1", "B1", "A2", "B2")}
    data = {
        "sum_1": "30", "driver_1": str(ids["A1"]), "driven_1": str(ids["B1"]),
        "sum_2": "30", "driver_2": str(ids["A2"]), "driven_2": str(ids["B2"]),
        "sum_3": "", "sum_4": "",
    }
    client.post("/assembly", data=data)

    level1 = {1: (0, 0, 0, 10)}
    level2 = {2: (0, 0, 0, 0)}
    status, body = crank_json(client, crank_payload(client, level1))
    assert status == 200 and body["result"]["steps"] == 10
    status, body = crank_json(client, crank_payload(client, level2))
    assert status == 200 and body["result"]["steps"] == 40

    status, body = crank_json(
        client, crank_payload(client, {1: (0, 0, 0, 10), 2: (0, 0, 0, 0)})
    )
    assert status == 422
    assert body["ok"] is False
    assert "无法同时到位" in body["error"]


def test_crank_stale_fingerprint_requires_reentry(env):
    client, db_path = env
    data = crank_payload(client, {1: (0, 0, 0, 0)})
    # 另一个窗口改动了参与传动的件号（P-101 -> P-201，齿数和仍满足）
    p201, p102 = gear_id(db_path, "P-201"), gear_id(db_path, "P-102")
    client.post("/assembly", data={
        "sum_1": "100", "driver_1": str(p201), "driven_1": str(p102),
        "sum_2": "120", "driver_2": str(gear_id(db_path, "P-103")),
        "driven_2": str(gear_id(db_path, "P-104")),
        "sum_3": "80", "driver_3": str(gear_id(db_path, "P-105")),
        "driven_3": str(gear_id(db_path, "P-106")),
        "sum_4": "",
    })
    status, body = crank_json(client, data)
    assert status == 422
    assert body["ok"] is False
    assert "重新填写" in body["error"]

    # 闲置件增减不应触发重新填写
    fresh = crank_payload(client, {1: (0, 0, 0, 0)})
    client.post("/gears", data={"part_no": "P-777", "teeth": "11"})
    status, body = crank_json(client, fresh)
    assert status == 200 and body["ok"]


def test_crank_requires_selection_and_valid_range(env):
    client, _ = env
    status, body = crank_json(client, {"crank_fp": "x"})
    assert status == 422 and "重新填写" in body["error"]
    # 正确指纹但不勾选级别
    html = client.get("/assembly").get_data(as_text=True)
    fp = CRANK_FP_RE.search(html).group(1)
    status, body = crank_json(client, {"crank_fp": fp})
    assert status == 422 and "至少勾选" in body["error"]
    # 目标齿号越界
    status, body = crank_json(client, crank_payload(client, {1: (0, 30, 0, 0)}))
    assert status == 422 and "0～29" in body["error"]


def test_crank_missing_assembly_hint(env):
    client, db_path = env
    # 清空第 2 级从动轮
    client.post("/assembly", data={
        "sum_1": "100", "driver_1": str(gear_id(db_path, "P-101")),
        "driven_1": str(gear_id(db_path, "P-102")),
        "sum_2": "120", "driver_2": str(gear_id(db_path, "P-103")),
        "driven_2": "",
        "sum_3": "80", "driver_3": str(gear_id(db_path, "P-105")),
        "driven_3": str(gear_id(db_path, "P-106")),
        "sum_4": "",
    })
    html = client.get("/assembly").get_data(as_text=True)
    assert "装配不全，请先补齐" in html
    assert "第2级从动轮" in html
    # 前端表单被隐藏/禁用
    assert 'id="crank-form"' in html and "hidden" in html
    # 直接 POST 仍被服务端拦截
    html = client.get("/assembly").get_data(as_text=True)
    fp = CRANK_FP_RE.search(html).group(1)
    data = crank_payload(client, {1: (0, 0, 0, 0)}, fp=fp)
    status, body = crank_json(client, data)
    assert status == 422 and "装配不全" in body["error"]


def test_crank_non_ajax_renders_server_side(env):
    client, _ = env
    data = crank_payload(client, {1: (0, 0, 0, 0)})
    resp = client.post("/assembly/crank", data=data)
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "最少需盘车" in html and "<strong>210</strong>" in html

