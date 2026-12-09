"""端到端自测：直接调用仿真执行器，不依赖 HTTP 服务。

覆盖：
  1. 基线占空比与死区         2. 周期内/边界改 N 的生效时机
  3. 窄脉冲 N=1/2/3 不补发    4. 极限 N=0/N=16
  5. 过流恢复等待拍数/相位    6. 过流期多次写 N 取最新
  7. 同步复位                 8. 参考模型逐拍一致

拍编号约定：beat0 的沿后 tick=0，故 tick == beat % 16。
实测稳态（N=8，每个换向点 2 拍全关）：
  低侧 tick0 续上周期，tick1,2 全关，高侧 tick3..8，tick9,10 全关，
  低侧 tick11..15。即高侧实际导通比窗口晚 2 拍开始、晚 2 拍结束。
N<=2 时高窗口在死区内，高脉冲整窗被吞；N=3 时仅 tick3 一拍高脉冲。
运行：python3 -m tests.test_scenarios   （仓库根目录）
"""
from __future__ import annotations

import sys

from api.sim_runner import run_simulation

FAILURES = []


def check(name: str, cond: bool, detail="") -> None:
    tag = "PASS" if cond else "FAIL"
    print(f"[{tag}] {name}" + (f" :: {detail}" if detail else ""))
    if not cond:
        FAILURES.append(name)


def base_assertions(res: dict, label: str) -> None:
    c = res["checks"]
    check(f"{label}: 无直通", c["shoot_through_beats"] == [])
    check(f"{label}: 锁定期间无出管",
          c["locked_gate_violation_beats"] == [])
    check(f"{label}: 换向全关>=2拍", c["deadtime_violation_beats"] == [],
          f"gaps={c['observed_dead_gaps_beats']}")
    check(f"{label}: 参考模型逐拍一致",
          res["refmodel_mismatches"] == [],
          str(res["refmodel_mismatches"][:3]))


def ticks_on(beats, gate: str, cycle_idx: int) -> list[int]:
    seg = beats[16 * cycle_idx:16 * (cycle_idx + 1)]
    return [x["tick"] for x in seg if x[gate]]


def test_baseline() -> None:
    res = run_simulation({"cycles": 4, "init_n": 8})
    base_assertions(res, "baseline N=8")
    # 第二周期稳态（实测）：低侧 tick0，全关 tick1,2，高侧 tick3..8，
    # 全关 tick9,10，低侧 tick11..15
    check("baseline: 稳态高侧 tick3..8",
          ticks_on(res["beats"], "gh", 1) == list(range(3, 9)),
          str(ticks_on(res["beats"], "gh", 1)))
    check("baseline: 稳态低侧 tick0,11..15",
          ticks_on(res["beats"], "gl", 1) == [0] + list(range(11, 16)),
          str(ticks_on(res["beats"], "gl", 1)))
    off = [x["tick"] for x in res["beats"][16:32]
           if not x["gh"] and not x["gl"]]
    check("baseline: 稳态全关在 tick1,2,9,10", off == [1, 2, 9, 10], str(off))
    check("baseline: 周期起点每 16 拍",
          res["cycle_starts"] == [0, 16, 32, 48],
          str(res["cycle_starts"]))
    # tick 对齐
    check("baseline: tick == beat%16",
          all(x["tick"] == x["beat"] % 16 for x in res["beats"]))


def test_n_change() -> None:
    res = run_simulation({
        "cycles": 6, "init_n": 8,
        "n_writes": [{"beat": 5, "value": 2}]})
    base_assertions(res, "n_change")
    ch = res["n_changes"][0]
    check("n_change: beat5 写入 N=2", ch["write_beat"] == 5
          and ch["write_tick"] == 5)
    check("n_change: 下一周期 tick0(beat16) 生效",
          ch["effective_beat"] == 16, str(ch))
    # beat16 起为周期 1：n_active=2，高窗口 tick0,1 整窗落在死区被吞，
    # 实测：无高脉冲；低侧 tick0 续流，tick1,2 全关，tick3..15 低侧
    check("n_change: 生效周期(周期1)无高脉冲",
          ticks_on(res["beats"], "gh", 1) == [],
          str(ticks_on(res["beats"], "gh", 1)))
    check("n_change: 生效周期低侧 tick0,3..15",
          ticks_on(res["beats"], "gl", 1) == [0] + list(range(3, 16)),
          str(ticks_on(res["beats"], "gl", 1)))
    # 写入当拍所在周期仍按 N=8 运行（beat5 在高侧窗口内，gh=1）
    check("n_change: 写入当拍仍按旧 N 出管",
          res["beats"][5]["gh"] == 1 and res["beats"][5]["n_active"] == 8)


def test_n_boundary_write() -> None:
    res = run_simulation({
        "cycles": 4, "init_n": 8,
        "n_writes": [{"beat": 15, "value": 4}]})
    base_assertions(res, "n_boundary")
    check("n_boundary: beat15 写 N=4，beat16 立即生效",
          res["n_changes"][0]["effective_beat"] == 16)
    # N=4 稳态（实测）：低侧 tick0，全关 tick1,2，高侧 tick3,4，
    # 全关 tick5,6，低侧 tick7..15
    for ci in (1, 2):
        check(f"n_boundary: 周期{ci}高侧 tick3,4",
              ticks_on(res["beats"], "gh", ci) == [3, 4],
              str(ticks_on(res["beats"], "gh", ci)))
        check(f"n_boundary: 周期{ci}低侧 tick0,7..15",
              ticks_on(res["beats"], "gl", ci) == [0] + list(range(7, 16)),
              str(ticks_on(res["beats"], "gl", ci)))


def test_narrow_pulses() -> None:
    # N=1：高窗口 tick0 整窗落进死区，高脉冲被吞、不补发。
    # 实测：低侧 tick0 续流，tick1 全关，tick2..15 低侧（gl 在 tick1
    # 死区第一拍仍判窗口低，但 off_cnt 未满 -> 全关，tick2 起开）
    r1 = run_simulation({"cycles": 4, "init_n": 1})
    base_assertions(r1, "narrow N=1")
    check("narrow N=1: 稳态无高脉冲", ticks_on(r1["beats"], "gh", 1) == [],
          str(ticks_on(r1["beats"], "gh", 1)))
    check("narrow N=1: 低侧 tick0,2..15",
          ticks_on(r1["beats"], "gl", 1) == [0] + list(range(2, 16)),
          str(ticks_on(r1["beats"], "gl", 1)))

    # N=2：高窗口 tick0,1 仍全在死区，同样无高脉冲；低侧 tick0，tick1,2
    # 全关，tick3..15 低侧
    r2 = run_simulation({"cycles": 4, "init_n": 2})
    base_assertions(r2, "narrow N=2")
    check("narrow N=2: 稳态无高脉冲（整窗被死区吞）",
          ticks_on(r2["beats"], "gh", 1) == [],
          str(ticks_on(r2["beats"], "gh", 1)))
    check("narrow N=2: 低侧 tick0,3..15",
          ticks_on(r2["beats"], "gl", 1) == [0] + list(range(3, 16)))

    # N=3：临界点，仅 tick3 一拍高脉冲（窗口 tick0..2，前两拍死区）
    r3 = run_simulation({"cycles": 4, "init_n": 3})
    base_assertions(r3, "narrow N=3")
    for ci in (1, 2):
        check(f"narrow N=3: 周期{ci}仅 tick3 一拍高脉冲",
              ticks_on(r3["beats"], "gh", ci) == [3],
              str(ticks_on(r3["beats"], "gh", ci)))
    check("narrow N=3: 低侧 tick0,6..15",
          ticks_on(r3["beats"], "gl", 1) == [0] + list(range(6, 16)))


def test_limits() -> None:
    r0 = run_simulation({"cycles": 3, "init_n": 0})
    base_assertions(r0, "N=0")
    check("N=0: 无高侧脉冲", all(not x["gh"] for x in r0["beats"]))
    # N=0 且无高侧 -> 无换向，低侧从 tick0 连续开到 tick15
    check("N=0: 低侧 tick0..15 全开",
          ticks_on(r0["beats"], "gl", 1) == list(range(16)),
          str(ticks_on(r0["beats"], "gl", 1)))

    r16 = run_simulation({"cycles": 3, "init_n": 16})
    base_assertions(r16, "N=16")
    check("N=16: 无低侧脉冲", all(not x["gl"] for x in r16["beats"]))
    # N=16 且无低侧 -> 无换向，高侧从 tick0 连续开到 tick15
    check("N=16: 高侧 tick0..15 全开",
          ticks_on(r16["beats"], "gh", 1) == list(range(16)),
          str(ticks_on(r16["beats"], "gh", 1)))


def test_oc_recovery() -> None:
    # 过流 beat12..20：beat12 沿前 tick=11，采样到 oc 后载波冻结在 tick11；
    # 锁定期间 beat17 写 N=4。beat21 解除（post tick12），从 tick12 走到
    # tick15 共 4 拍 WAIT，beat25 在 tick0 用 N=4 恢复。
    res = run_simulation({
        "cycles": 8, "init_n": 8,
        "oc_intervals": [{"start": 12, "end": 20}],
        "n_writes": [{"beat": 17, "value": 4}],
    })
    base_assertions(res, "oc_recover")
    ev = res["oc_events"][0]
    check("oc: 解除拍=21(冻结后首 tick12)", ev["clear_beat"] == 21
          and ev["clear_tick"] == 12, str(ev))
    check("oc: 恢复拍=25 且载波相位 tick0",
          ev["resume_beat"] == 25 and ev["resume_tick"] == 0
          and ev["phase_restart_at_tick0"], str(ev))
    check("oc: 解除到首次开通 4 拍", ev["wait_beats"] == 4, str(ev))
    check("oc: 恢复用最新 N=4 且高侧先开",
          ev["n_used_at_resume"] == 4 and ev["first_gate"] == "gh", str(ev))
    # 过流起直到恢复前两管全程全关
    oc_off = all(not x["gh"] and not x["gl"]
                 for x in res["beats"] if 12 <= x["beat"] <= 24)
    check("oc: beat12..24 两管全程全关", oc_off)
    # 过流期间载波冻结在 tick11
    frozen = [x["tick"] for x in res["beats"] if 12 <= x["beat"] <= 20]
    check("oc: 锁定期间载波冻结在 tick11", frozen == [11] * 9, str(frozen))
    # 恢复周期从 tick0 高侧连续 5 拍（无换向死区损耗，N=4 窗口 0..3，
    # 实测 tick0..4）
    hi = [x["tick"] for x in res["beats"][25:41] if x["gh"]]
    check("oc: 恢复周期高侧 tick0..4", hi == [0, 1, 2, 3, 4], str(hi))


def test_oc_boundary() -> None:
    # 过流 beat8..15：beat8 前 tick7，冻结在 tick7；beat16 解除（tick8），
    # 走到 tick15 共 8 拍 WAIT，beat24 在 tick0 恢复（高侧先开）
    res = run_simulation({
        "cycles": 6, "init_n": 8,
        "oc_intervals": [{"start": 8, "end": 15}]})
    base_assertions(res, "oc_boundary")
    ev = res["oc_events"][0]
    check("oc边界: 冻结 tick7，解除拍 tick8",
          ev["clear_beat"] == 16 and ev["clear_tick"] == 8, str(ev))
    check("oc边界: 8 拍后 beat24/tick0 恢复",
          ev["wait_beats"] == 8 and ev["resume_beat"] == 24
          and ev["resume_tick"] == 0, str(ev))
    check("oc边界: 恢复首拍 gh=1",
          res["beats"][24]["gh"] == 1 and res["beats"][24]["gl"] == 0)
    check("oc边界: 恢复相位为 tick0", ev["phase_restart_at_tick0"])


def test_oc_multiwrite() -> None:
    # 过流 beat10..25 冻结在 tick9；期间三次写 N，恢复取最后一次 N=6
    res = run_simulation({
        "cycles": 8, "init_n": 8,
        "oc_intervals": [{"start": 10, "end": 25}],
        "n_writes": [{"beat": 12, "value": 2},
                     {"beat": 20, "value": 12},
                     {"beat": 24, "value": 6}],
    })
    base_assertions(res, "oc_multiwrite")
    ev = res["oc_events"][0]
    check("oc多写: 恢复取最后 N=6", ev["n_used_at_resume"] == 6, str(ev))
    check("oc多写: 解除拍 tick10，等待 6 拍到 tick0",
          ev["clear_tick"] == 10 and ev["wait_beats"] == 6, str(ev))
    check("oc多写: 影子寄存器记录最后值",
          res["beats"][25]["n_shadow"] == 6)


def test_reset() -> None:
    # beat20..22 同步复位：规格要求复位时关两管；实现上载波同步冻结在 0，
    # 与过流（冻结在触发时相位）一样停载波，但复位额外把 tick 归零。
    # 复位释放后同样走 WAIT 等周期边界恢复。
    res = run_simulation({
        "cycles": 7, "init_n": 8,
        "rst_intervals": [{"start": 20, "end": 22}],
        "n_writes": [{"beat": 30, "value": 5}],
    })
    base_assertions(res, "sync_reset")
    rst_off = all(not x["gh"] and not x["gl"]
                  for x in res["beats"] if 20 <= x["beat"] <= 22)
    check("rst: 复位拍两管全关", rst_off)
    check("rst: 复位沿后 tick 冻结在 0",
          all(res["beats"][b]["tick"] == 0 for b in (20, 21, 22)),
          str([res["beats"][b]["tick"] for b in (20, 21, 22)]))
    check("rst: 复位期间处于锁定态",
          all(res["beats"][b]["lock"] == 1 for b in (20, 21, 22)))
    # beat23 释放（post tick1，LOCK->WAIT），首个 tick0 在 beat38
    check("rst: beat38 在 tick0 恢复",
          res["beats"][38]["tick"] == 0 and res["beats"][38]["lock"] == 0,
          str(res["beats"][38]))
    # beat30 写 N=5（复位已释放、WAIT 期间可写），beat38 恢复时生效
    check("rst: beat30 写 N=5，beat38 周期起点生效",
          res["n_changes"][0]["effective_beat"] == 38,
          str(res["n_changes"][0]))
    # 恢复周期从 NONE 启动、无入向死区：高侧窗口 tick0..4，实际 tick0..5
    # （出向 2 拍死区中第一拍仍在窗口计数内），共 6 拍
    check("rst: 恢复周期高侧 tick0..5",
          ticks_on(res["beats"], "gh", 2) == [0, 1, 2, 3, 4, 5])


def main() -> int:
    for t in (test_baseline, test_n_change, test_n_boundary_write,
              test_narrow_pulses, test_limits, test_oc_recovery,
              test_oc_boundary, test_oc_multiwrite, test_reset):
        print(f"\n----- {t.__name__} -----")
        t()
    print("\n" + "=" * 60)
    if FAILURES:
        print(f"FAILED {len(FAILURES)} check group(s): {FAILURES}")
        return 1
    print("ALL SCENARIO TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
