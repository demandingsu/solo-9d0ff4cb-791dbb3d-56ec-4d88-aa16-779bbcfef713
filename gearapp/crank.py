"""盘车定位：求多级定轴轮系中，所选齿对同时啮合的最少盘车步数。

物理模型
--------
- 启用的级别按级号顺序串接：前一级从动轮与下一级主动轮同轴；
- 输入轴主动轮每转过一个齿记 1 步。盘车 n 步时，第 i 级啮合处
  转过的齿数 m_i 满足

      m_1 = n
      m_i = m_{i-1} * Z(i,主动) / Z(i-1,从动)

  即 m_i = n * P_i / Q_i（Fraction 约分后的精确有理数）；
- 每轮齿号从 0 起、按齿进入啮合的顺序编号。第 i 级某轮当前齿号 c、
  目标齿号 t，要求

      m_i ≡ t - c  (mod Z)

  对主动轮、从动轮各得一个同余式。

求解
----
把 m_i = nP/Q 代入 m_i ≡ a (mod Z)，得关于 n 的线性同余式

      P·n ≡ a·Q  (mod Z·Q)

先化为 n ≡ r (mod m)；同一级的两个同余式、再各级之间的同余式，
全部用广义中国剩余定理（CRT）合并，取最小正整数解。

复杂度只与同余式数量和模数位宽有关（每次合并做一次扩展欧几里得），
不随整串齿轮的复位周期 LCM 增长——即使复位周期上万亿步也只需毫秒级。
"""
from fractions import Fraction
from hashlib import sha256
from math import gcd

POSITIONS = ("driver", "driven")


class CrankError(ValueError):
    """装配不全、参数非法，或所选齿对无法同时啮合。"""


def _linear_congruence(a, b, m):
    """解 a·n ≡ b (mod m)，返回 (r, m') 使 n ≡ r (mod m')；无解返回 None。"""
    g = gcd(a, m)
    if b % g:
        return None
    m1 = m // g
    if m1 == 1:
        return 0, 1
    r = (b // g) * pow(a // g, -1, m1) % m1
    return r, m1


def _crt(r1, m1, r2, m2):
    """广义 CRT：合并 n ≡ r1 (mod m1) 与 n ≡ r2 (mod m2)。

    返回 (r, lcm) 或 None（相互矛盾）。
    """
    g = gcd(m1, m2)
    diff = r2 - r1
    if diff % g:
        return None
    lcm = m1 // g * m2
    m2p = m2 // g
    if m2p == 1:
        k = 0
    else:
        k = (diff // g) * pow(m1 // g, -1, m2p) % m2p
    return (r1 + m1 * k) % lcm, lcm


def _slot_maps(slots):
    return {(s["stage"], s["position"]): s for s in slots}


def missing_slots(gears, slots, stage_sums):
    """返回启用级别中缺齿轮的槽位列表 [(stage, position), ...]。"""
    by_id = {g["id"]: g for g in gears}
    slot_by = _slot_maps(slots)
    missing = []
    for stage in sorted(stage_sums):
        for pos in POSITIONS:
            slot = slot_by.get((stage, pos))
            gid = slot["gear_id"] if slot else None
            if gid is None or gid not in by_id:
                missing.append((stage, pos))
    return missing


def stage_factors(gears, slots, stage_sums):
    """返回 {stage: Fraction}，满足 m_stage = n * factor，n 为输入轴步数。

    调用前须保证启用级别装配完整。
    """
    by_id = {g["id"]: g for g in gears}
    slot_by = _slot_maps(slots)
    ordered = sorted(stage_sums)
    factors = {}
    factor = Fraction(1)
    for idx, stage in enumerate(ordered):
        factors[stage] = factor
        if idx + 1 < len(ordered):
            nxt = ordered[idx + 1]
            this_driven = by_id[slot_by[(stage, "driven")]["gear_id"]]
            next_driver = by_id[slot_by[(nxt, "driver")]["gear_id"]]
            factor *= Fraction(next_driver["teeth"], this_driven["teeth"])
    return factors


def transmission_fingerprint(gears, slots, stage_sums):
    """参与传动的「级别 + 件号 + 齿数」指纹。

    只覆盖启用级别的两个槽位；闲置件增减、未启用级的变化都不影响。
    盘车表单携带此值，提交时若与当前装配不一致，要求重新填写。
    """
    by_id = {g["id"]: g for g in gears}
    slot_by = _slot_maps(slots)
    parts = []
    for stage in sorted(stage_sums):
        for pos in POSITIONS:
            slot = slot_by.get((stage, pos))
            g = by_id.get(slot["gear_id"]) if slot else None
            if g is None:
                parts.append(f"{stage}:{pos}:-:-")
            else:
                parts.append(f"{stage}:{pos}:{g['part_no']}:{g['teeth']}")
    return sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]


def solve_crank(gears, slots, stage_sums, checks):
    """求所选齿对同时啮合的最少正整数盘车步数。

    参数
    ----
    gears, slots, stage_sums：与装配页一致的数据；
    checks: [{'stage': 1,
              'driver': {'current': c, 'target': t},
              'driven': {'current': c, 'target': t}}, ...]

    返回::

        {'steps': n, 'period': L,
         'stages': [{'stage', 'factor', 'advance',
                     'driver': {'part_no', 'teeth', 'current', 'target',
                                'advance', 'meshing_tooth'},
                     'driven': {...}}, ...]}

    参数不完整或无法同时到位时抛 CrankError。
    """
    by_id = {g["id"]: g for g in gears}
    slot_by = _slot_maps(slots)
    ordered = sorted(stage_sums)

    if not ordered:
        raise CrankError("尚未启用任何传动级，请先在装配与锁位页启用并装配至少一级。")
    missing = missing_slots(gears, slots, stage_sums)
    if missing:
        labels = "、".join(
            f"第{stage}级{'主动轮' if pos == 'driver' else '从动轮'}"
            for stage, pos in missing
        )
        raise CrankError(f"装配不全，请先补齐：{labels}。")
    if not checks:
        raise CrankError("请至少勾选一级传动进行检查。")

    check_by = {}
    for check in checks:
        stage = int(check["stage"])
        if stage not in stage_sums:
            raise CrankError(f"第{stage}级未启用，不能参与盘车检查。")
        if stage in check_by:
            raise CrankError(f"第{stage}级被重复选择。")
        check_by[stage] = check

    factors = stage_factors(gears, slots, stage_sums)

    stage_infos = []
    bad_stages = []
    for stage in ordered:
        if stage not in check_by:
            continue
        check = check_by[stage]
        g_d = by_id[slot_by[(stage, "driver")]["gear_id"]]
        g_n = by_id[slot_by[(stage, "driven")]["gear_id"]]
        factor = factors[stage]
        P, Q = factor.numerator, factor.denominator
        if P <= 0 or Q <= 0:  # 齿数已由数据库约束为正，这里只作防御
            raise CrankError(f"第{stage}级齿数非法。")

        positions = {}
        stage_residue = 0
        stage_modulus = 1
        stage_ok = True
        for pos, g in (("driver", g_d), ("driven", g_n)):
            values = check[pos]
            cur = int(values["current"])
            tgt = int(values["target"])
            label = "主动轮" if pos == "driver" else "从动轮"
            if not 0 <= cur < g["teeth"]:
                raise CrankError(
                    f"第{stage}级{label}当前齿号须在 0～{g['teeth'] - 1} 之间，"
                    f"收到 {cur}。"
                )
            if not 0 <= tgt < g["teeth"]:
                raise CrankError(
                    f"第{stage}级{label}目标齿号须在 0～{g['teeth'] - 1} 之间，"
                    f"收到 {tgt}。"
                )
            delta = (tgt - cur) % g["teeth"]
            # m = nP/Q ≡ delta (mod Z)  =>  P·n ≡ delta·Q (mod Z·Q)
            lc = _linear_congruence(P, delta * Q, g["teeth"] * Q)
            positions[pos] = {
                "part_no": g["part_no"],
                "teeth": g["teeth"],
                "current": cur,
                "target": tgt,
                "delta": delta,
            }
            if lc is None:
                stage_ok = False
                positions[pos]["solvable"] = False
                continue
            positions[pos]["solvable"] = True
            combined = _crt(stage_residue, stage_modulus, lc[0], lc[1])
            if combined is None:
                stage_ok = False
            else:
                stage_residue, stage_modulus = combined

        info = {
            "stage": stage,
            "factor": factor,
            "residue": stage_residue if stage_ok else None,
            "modulus": stage_modulus if stage_ok else None,
            "driver": positions["driver"],
            "driven": positions["driven"],
            "feasible": stage_ok,
        }
        stage_infos.append(info)
        if not stage_ok:
            bad_stages.append(stage)

    if bad_stages:
        labels = "、".join(f"第{stage}级" for stage in bad_stages)
        raise CrankError(
            f"无解：{labels}的主动轮与从动轮无法同时到达目标齿号"
            "（该级本身不可到位），请核对齿号或齿数。"
        )

    # 各级分别可行；再跨级合并。
    global_residue, global_modulus = 0, 1
    for info in stage_infos:
        combined = _crt(
            global_residue, global_modulus, info["residue"], info["modulus"]
        )
        if combined is None:
            stages_text = "、".join(f"第{i['stage']}级" for i in stage_infos)
            raise CrankError(
                f"无解：{stages_text}分别能到位，但无法同时到位"
                "（各级同余条件相互冲突）。"
            )
        global_residue, global_modulus = combined

    # 最小正整数解：余数 0 表示一个完整复位周期。
    steps = global_residue if global_residue > 0 else global_modulus

    result_stages = []
    for info in stage_infos:
        stage = info["stage"]
        advance = factors[stage] * steps
        # 由同余构造保证为整数；保留断言防止实现漂移。
        if advance.denominator != 1:
            raise CrankError("内部错误：解出的该级转过齿数不是整数。")
        advance_int = advance.numerator
        stage_out = {
            "stage": stage,
            "factor": f"{factors[stage].numerator}/{factors[stage].denominator}",
            "advance": advance_int,
            "residue": info["residue"],
            "modulus": info["modulus"],
        }
        for pos in POSITIONS:
            p = info[pos]
            meshing = (p["current"] + advance_int) % p["teeth"]
            if meshing != p["target"]:
                raise CrankError("内部错误：解的齿位校验失败。")
            stage_out[pos] = {**p, "advance": advance_int, "meshing_tooth": meshing}
        result_stages.append(stage_out)

    return {
        "steps": steps,
        "period": global_modulus,
        "stages": result_stages,
    }
