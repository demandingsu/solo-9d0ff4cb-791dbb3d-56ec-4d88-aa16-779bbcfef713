"""盘车定位求解器测试：同余建模、同时到位、分别可达但无法同时、复杂度。"""
import time
from fractions import Fraction

import pytest

from gearapp.crank import (
    CrankError,
    missing_slots,
    solve_crank,
    stage_factors,
    transmission_fingerprint,
)


def make_state(teeth):
    """teeth: {(stage, pos): (id, part_no, teeth)}，按级号升序生成槽位。"""
    gears = []
    slots = []
    sid = 0
    stages = sorted({k[0] for k in teeth})
    for stage in stages:
        for pos in ("driver", "driven"):
            gid, part_no, count = teeth[(stage, pos)]
            gears.append({"id": gid, "part_no": part_no, "teeth": count})
            slots.append(
                {
                    "id": sid,
                    "stage": stage,
                    "position": pos,
                    "gear_id": gid,
                    "locked": 0,
                }
            )
            sid += 1
    sums = {
        stage: teeth[(stage, "driver")][2] + teeth[(stage, "driven")][2]
        for stage in stages
    }
    return gears, slots, sums


def check(stage, driver, driven):
    return {
        "stage": stage,
        "driver": {"current": driver[0], "target": driver[1]},
        "driven": {"current": driven[0], "target": driven[1]},
    }


def sample_state():
    return make_state(
        {
            (1, "driver"): (1, "P-101", 30),
            (1, "driven"): (2, "P-102", 70),
            (2, "driver"): (3, "P-103", 50),
            (2, "driven"): (4, "P-104", 70),
            (3, "driver"): (5, "P-105", 30),
            (3, "driven"): (6, "P-106", 50),
        }
    )


def test_single_stage_minimum_steps_and_meshing():
    gears, slots, sums = sample_state()
    result = solve_crank(gears, slots, sums, [check(1, (0, 10), (0, 0))])
    # n ≡ 10 (mod 30)，n ≡ 0 (mod 70)  => n = 70
    assert result["steps"] == 70
    assert result["period"] == 210
    stage = result["stages"][0]
    assert stage["factor"] == "1/1"
    assert stage["advance"] == 70
    assert stage["driver"]["meshing_tooth"] == 10
    assert stage["driven"]["meshing_tooth"] == 0


def test_stage_factor_chain():
    gears, slots, sums = sample_state()
    # m1 = n；m2 = n·50/70；m3 = n·(50/70)·(30/50)
    assert stage_factors(gears, slots, sums) == {
        1: Fraction(1),
        2: Fraction(5, 7),
        3: Fraction(15, 49),
    }


def test_all_zero_targets_three_stages():
    gears, slots, sums = sample_state()
    checks = [check(st, (0, 0), (0, 0)) for st in (1, 2, 3)]
    result = solve_crank(gears, slots, sums, checks)
    # 与独立枚举结果一致：周期 1470，余数 0 时取一个完整周期
    assert result["steps"] == 1470
    assert result["period"] == 1470
    for stage in result["stages"]:
        assert stage["driver"]["meshing_tooth"] == 0
        assert stage["driven"]["meshing_tooth"] == 0


def test_individual_feasible_but_not_simultaneous():
    # 第 1 级：主动 10 / 从动 20；第 2 级主动 10 与第 1 级从动同轴，
    # 所以 m2 = n·10/20 = n/2。
    # 第 1 级要求 n ≡ 0 (mod 10) 且 n ≡ 10 (mod 20)  => n ≡ 10 (mod 20)
    # 第 2 级要求 n/2 ≡ 0 (mod 10)，即 n ≡ 0 (mod 20)
    # 两级各自有解（10 与 20），但奇偶冲突，无法同时成立。
    gears, slots, sums = make_state(
        {
            (1, "driver"): (1, "A", 10),
            (1, "driven"): (2, "B", 20),
            (2, "driver"): (3, "C", 10),
            (2, "driven"): (4, "D", 20),
        }
    )
    first = check(1, (0, 0), (0, 10))
    second = check(2, (0, 0), (0, 10))

    alone1 = solve_crank(gears, slots, sums, [first])
    alone2 = solve_crank(gears, slots, sums, [second])
    assert alone1["steps"] == 10
    assert alone2["steps"] == 20

    with pytest.raises(CrankError) as exc:
        solve_crank(gears, slots, sums, [first, second])
    assert "无法同时到位" in str(exc.value)


def test_stage_itself_infeasible_is_reported():
    gears, slots, sums = sample_state()
    # 30/70 两轮同为 0 号齿出发，主动转 5 齿时从动转过 5·30/70 非整数齿，
    # 只可能整体 70 步；n≡5 (mod30) 与 n≡0 (mod70) 无公共解。
    with pytest.raises(CrankError) as exc:
        solve_crank(gears, slots, sums, [check(1, (0, 5), (0, 0))])
    assert "本身不可到位" in str(exc.value)


def test_missing_assembly_blocks_crank():
    gears, slots, sums = sample_state()
    # 第 2 级从动轮空置
    for s in slots:
        if (s["stage"], s["position"]) == (2, "driven"):
            s["gear_id"] = None
    assert missing_slots(gears, slots, sums) == [(2, "driven")]
    with pytest.raises(CrankError) as exc:
        solve_crank(gears, slots, sums, [check(1, (0, 0), (0, 0))])
    assert "装配不全" in str(exc.value)
    assert "第2级从动轮" in str(exc.value)


def test_tooth_number_range_validated():
    gears, slots, sums = sample_state()
    with pytest.raises(CrankError):
        solve_crank(gears, slots, sums, [check(1, (0, 30), (0, 0))])
    with pytest.raises(CrankError):
        solve_crank(gears, slots, sums, [check(1, (-1, 0), (0, 0))])


def test_fingerprint_tracks_only_transmitting_parts():
    gears, slots, sums = sample_state()
    fp = transmission_fingerprint(gears, slots, sums)

    # 闲置件增减不影响
    extra = gears + [{"id": 99, "part_no": "P-999", "teeth": 55}]
    assert transmission_fingerprint(extra, slots, sums) == fp

    # 参与传动的件号/齿数变化会影响
    changed = [dict(g) for g in gears]
    changed[0]["part_no"] = "P-101X"
    assert transmission_fingerprint(changed, slots, sums) != fp
    changed = [dict(g) for g in gears]
    changed[0]["teeth"] = 31
    assert transmission_fingerprint(changed, slots, sums) != fp

    # 参与传动的级别变化也会影响
    assert transmission_fingerprint(gears, slots, {1: 100, 2: 120}) != fp
    # 未启用级别的槽位变化不影响
    inactive = [dict(s) for s in slots]
    stage4_slots = [
        {"id": 90, "stage": 4, "position": "driver", "gear_id": 99, "locked": 0},
        {"id": 91, "stage": 4, "position": "driven", "gear_id": 98, "locked": 0},
    ]
    inactive.extend(stage4_slots)
    assert transmission_fingerprint(gears, inactive, sums) == fp


def test_large_reset_period_is_not_enumerated():
    # 四级、齿数取较大的互异素数，取 n0 = 各从动轮齿数之积（约 1.95 亿步）
    # 作为构造出的可行解；若按步线性搜索需走到 1.95 亿步，
    # 同余合并只需几次扩展欧几里得。
    teeth = [
        (1, "driver", 101), (1, "driven", 103),
        (2, "driver", 107), (2, "driven", 109),
        (3, "driver", 113), (3, "driven", 127),
        (4, "driver", 131), (4, "driven", 137),
    ]
    state = {}
    for idx, (stage, pos, count) in enumerate(teeth, start=1):
        state[(stage, pos)] = (idx, f"G{idx}", count)
    gears, slots, sums = make_state(state)

    n0 = 103 * 109 * 127 * 137  # 构造可行步数
    factors = stage_factors(gears, slots, sums)
    checks = []
    for stage in sorted(sums):
        advance = factors[stage] * n0
        assert advance.denominator == 1  # n0 含全部从动轮齿数，必为整数
        advance = advance.numerator
        z_d = state[(stage, "driver")][2]
        z_n = state[(stage, "driven")][2]
        checks.append(check(stage, (0, advance % z_d), (0, advance % z_n)))

    started = time.perf_counter()
    result = solve_crank(gears, slots, sums, checks)
    elapsed = time.perf_counter() - started

    assert elapsed < 0.5
    assert result["period"] > 10**6
    assert 0 < result["steps"] <= n0
    # 回代校验：每一级两轮都精确到达目标齿号
    for stage in result["stages"]:
        for pos in ("driver", "driven"):
            p = stage[pos]
            assert (p["current"] + stage["advance"]) % p["teeth"] == p["target"]
            assert p["meshing_tooth"] == p["target"]
