"""门极回读联锁端到端自测（hb_pwm_safe / gate_interlock）。

联锁采样 hb_pwm 的寄存器输出，命令沿比记录电平跳变晚一拍识别；默认健康
链路的回读再经一级回声寄存器（共延迟两拍），显式回读只延迟一拍。本套件
先跑健康链路取得基线命令波形，再构造各路回读故障，经 /simulate 执行器跑
Icarus，并与联锁 Python 参考模型逐拍零差异比对。

覆盖：
  1. 默认健康链路（回声）与显式健康回读均无故障
  2. 回读迟到 1、2 拍合法（delay 1/2），迟到 3 拍判多出
  3. 回读完全缺失 => MISSING，记录侧别/方向/命令拍，次拍锁存并双路关断
  4. 无命令的多出回读脉冲 => EXTRA，记录回读拍
  5. 锁存后两路门极恒低，直到同步复位；复位清故障与待配对边沿
  6. 复位拍/初始拍回读为低的入参校验
  7. 旧请求（不带 fb_*）兼容
  8. GateInterlockModel 小序列单元核对

运行：python3 -m tests.test_interlock   （仓库根目录）
"""
from __future__ import annotations

from api.sim_runner import run_simulation, SimError
from api.refmodel import (GateInterlockModel, IL_SIDE_HI, IL_SIDE_LO,
                          IL_RISE, IL_FALL, IL_KIND_MISSING, IL_KIND_EXTRA)

FAILURES: list[str] = []


def check(name: str, cond: bool, detail="") -> None:
    tag = "PASS" if cond else "FAIL"
    print(f"[{tag}] {name}" + (f" :: {detail}" if detail else ""))
    if not cond:
        FAILURES.append(name)


def baseline(cycles=8, init_n=8):
    """跑默认健康链路，返回 beats 与逐拍命令/回声回读。"""
    res = run_simulation({"cycles": cycles, "init_n": init_n})
    assert res["interlock_refmodel_mismatches"] == []
    beats = res["beats"]
    n = len(beats)
    cmd_hi = [b["cmd_hi"] for b in beats]
    cmd_lo = [b["cmd_lo"] for b in beats]
    # 回声：回读寄存器延迟一拍，首拍为低
    echo_hi = [0] + cmd_hi[:-1]
    echo_lo = [0] + cmd_lo[:-1]
    return res, n, cmd_hi, cmd_lo, echo_hi, echo_lo


def shift(seq: list[int], k: int) -> list[int]:
    """整条电平序列再延迟 k 拍（前面补 0）。"""
    return [0] * k + seq[:-k]


def no_mm(res: dict, label: str) -> None:
    check(f"{label}: PWM 模型一致", res["refmodel_mismatches"] == [],
          str(res["refmodel_mismatches"][:3]))
    check(f"{label}: 命令与 PWM 一致", res["cmd_refmodel_mismatches"] == [],
          str(res["cmd_refmodel_mismatches"][:3]))
    check(f"{label}: 联锁模型逐拍一致",
          res["interlock_refmodel_mismatches"] == [],
          str(res["interlock_refmodel_mismatches"][:4]))


#----------------------------------------------------------------------
def test_healthy_default_and_explicit() -> None:
    # 旧请求：不带 fb_*，默认回声健康链路
    r1 = run_simulation({"cycles": 4, "init_n": 8})
    no_mm(r1, "healthy-default")
    check("healthy-default: 无故障", r1["interlock"]["fault"] is False)
    check("healthy-default: 来源 echo",
          r1["readback_source"] == "default_echo")
    check("healthy-default: 门极==命令",
          all(x["gh"] == x["cmd_hi"] and x["gl"] == x["cmd_lo"]
              for x in r1["beats"]))

    # 显式给出与回声相同的回读，结果一致
    _, n, _, _, eh, el = baseline(4, 8)
    r2 = run_simulation({"cycles": 4, "init_n": 8,
                         "fb_hi": eh, "fb_lo": el})
    no_mm(r2, "healthy-explicit")
    check("healthy-explicit: 来源 request",
          r2["readback_source"] == "request")
    check("healthy-explicit: 无故障", r2["interlock"]["fault"] is False)
    check("healthy-explicit: 门极==命令",
          all(x["gh"] == x["cmd_hi"] and x["gl"] == x["cmd_lo"]
              for x in r2["beats"]))


def test_latency_1_2_legal_3_extra() -> None:
    _, n, _, _, eh, el = baseline(8, 8)
    # 在显式回声基础上再整体延迟 1/2 拍：相对命令沿的总延迟仍 <=2，合法
    for k in (1, 2):
        r = run_simulation({"cycles": 8, "init_n": 8,
                            "fb_hi": shift(eh, k), "fb_lo": shift(el, k)})
        no_mm(r, f"latency+{k}")
        check(f"latency+{k}: 无故障", r["interlock"]["fault"] is False,
              str(r["interlock"]["fault_record"]))
    # 再延迟 3 拍：首条回读沿落到配对窗外，判多出回读
    r3 = run_simulation({"cycles": 8, "init_n": 8,
                         "fb_hi": shift(eh, 3), "fb_lo": shift(el, 3)})
    no_mm(r3, "latency+3")
    rec = r3["interlock"]["fault_record"]
    check("latency+3: 判多出回读",
          rec is not None and rec["kind"] == "extra_readback", str(rec))
    check("latency+3: 检出后下一拍锁存",
          rec["latched_beat"] == rec["detected_beat"] + 1, str(rec))


def test_missing_high_side() -> None:
    _, n, _, _, _, el = baseline(6, 8)
    # 高侧断线：回读恒低；低侧仍走健康回声
    r = run_simulation({"cycles": 6, "init_n": 8,
                        "fb_hi": [0] * n, "fb_lo": el})
    no_mm(r, "missing-hi")
    rec = r["interlock"]["fault_record"]
    check("missing-hi: MISSING/高侧/上升沿",
          rec is not None and rec["kind"] == "missing_readback"
          and rec["side"] == "high" and rec["direction"] == "rise", str(rec))
    check("missing-hi: 记录的是命令拍而非回读拍",
        rec is not None and isinstance(rec["beat"], int)
        and rec["beat"] < rec["detected_beat"], str(rec))
    check("missing-hi: 可判定后下一拍锁存",
          rec["latched_beat"] == rec["detected_beat"] + 1, str(rec))
    # 锁存后两路门极恒低（含原本正常的低侧）
    latch = rec["latched_beat"]
    after = [x for x in r["beats"] if x["beat"] >= latch]
    check("missing-hi: 锁存后双路门极恒低",
          all(not x["gh"] and not x["gl"] for x in after))
    check("missing-hi: 联锁前原始命令仍在活动",
          any(x["cmd_hi"] or x["cmd_lo"] for x in after))


def test_extra_uncommanded_pulse() -> None:
    _, n, _, _, eh, el = baseline(6, 8)
    # 在命令全低的 beat14 给高侧塞一个无命令对应的回读正脉冲
    hi = eh.copy()
    hi[14] = 1
    hi[15] = 0
    r = run_simulation({"cycles": 6, "init_n": 8,
                        "fb_hi": hi, "fb_lo": el})
    no_mm(r, "extra-pulse")
    rec = r["interlock"]["fault_record"]
    check("extra-pulse: EXTRA/高侧/上升沿/回读拍=14",
          rec is not None and rec["kind"] == "extra_readback"
          and rec["side"] == "high" and rec["direction"] == "rise"
          and rec["beat"] == 14 and rec["detected_beat"] == 14, str(rec))
    check("extra-pulse: 下一拍锁存", rec["latched_beat"] == 15, str(rec))


def test_missing_low_side() -> None:
    _, n, _, _, eh, _ = baseline(6, 8)
    r = run_simulation({"cycles": 6, "init_n": 8,
                        "fb_hi": eh, "fb_lo": [0] * n})
    no_mm(r, "missing-lo")
    rec = r["interlock"]["fault_record"]
    check("missing-lo: MISSING/低侧/上升沿",
          rec is not None and rec["kind"] == "missing_readback"
          and rec["side"] == "low" and rec["direction"] == "rise", str(rec))
    check("missing-lo: 次拍锁存",
          rec["latched_beat"] == rec["detected_beat"] + 1, str(rec))


def test_first_fault_only() -> None:
    _, n, _, _, _, _ = baseline(6, 8)
    # 两侧同时断线，只锁存首个故障且记录不被覆盖
    r = run_simulation({"cycles": 6, "init_n": 8,
                        "fb_hi": [0] * n, "fb_lo": [0] * n})
    no_mm(r, "first-fault")
    rec = r["interlock"]["fault_record"]
    check("first-fault: 仅一份故障记录", rec is not None)
    faults = [x["il_fault"] for x in r["beats"]]
    transitions = sum(1 for a, c in zip(faults, faults[1:]) if not a and c)
    check("first-fault: 锁存仅翻转一次", transitions == 1, str(transitions))
    # 高侧首个命令沿早于低侧，故首故障记在高侧
    check("first-fault: 首故障在高侧", rec["side"] == "high", str(rec))


def test_reset_clears_fault_and_queues() -> None:
    _, n, _, _, eh, el = baseline(8, 8)
    # 先让高侧断线触发故障，再同步复位
    r = run_simulation({
        "cycles": 8, "init_n": 8,
        "fb_hi": [0] * n, "fb_lo": el,
        "rst_intervals": [{"start": 20, "end": 22}]})
    no_mm(r, "reset-clear")
    check("reset-clear: 复位前已锁存",
          any(x["il_fault"] for x in r["beats"] if x["beat"] < 20))
    at_reset = [x for x in r["beats"] if 20 <= x["beat"] <= 22]
    check("reset-clear: 复位拍故障/待配/队列全清零",
          all(not x["il_fault"] and not x["il_pend"]
              and x["pend_hi"] == 0 and x["pend_lo"] == 0
              for x in at_reset))
    check("reset-clear: 复位拍门极全关、回读为低",
          all(not x["gh"] and not x["gl"] and not x["fb_hi"]
              and not x["fb_lo"] for x in at_reset))


def test_latched_until_reset_then_healthy() -> None:
    # 断线触发后保持锁存；同步复位把故障与待配对边沿清零。释放当拍回读保持
    # 低（不制造新的多出沿），确认故障标志确实由复位而非新事件改变。
    _, n, _, _, eh, el = baseline(8, 8)
    fbh = [0] * n                       # 高侧全程无回读
    r = run_simulation({
        "cycles": 8, "init_n": 8,
        "fb_hi": fbh, "fb_lo": el,
        "rst_intervals": [{"start": 20, "end": 22}]})
    no_mm(r, "latch-then-rearm")
    latch = r["interlock"]["fault_record"]["latched_beat"]
    pre = [x for x in r["beats"] if latch <= x["beat"] < 20]
    check("latch-then-rearm: 复位前持续锁存、双路关断",
          all(x["il_fault"] and not x["gh"] and not x["gl"] for x in pre))
    release = next(x for x in r["beats"] if x["beat"] == 23)
    check("latch-then-rearm: 复位释放当拍故障/队列清零",
          not release["il_fault"] and not release["il_pend"]
          and release["pend_hi"] == 0 and release["pend_lo"] == 0,
          str(release))
    check("latch-then-rearm: 整个复位窗口门极全关、回读为低",
          all(not x["gh"] and not x["gl"] and not x["fb_hi"]
              and not x["fb_lo"]
              for x in r["beats"] if 20 <= x["beat"] <= 22))


def test_validation() -> None:
    _, n, _, _, _, _ = baseline(2, 8)
    total = 2 * 16
    def expect_err(label, req):
        try:
            run_simulation(req)
            check(label, False)
        except SimError:
            check(label, True)
    expect_err("校验: 长度不符被拒",
               {"cycles": 2, "init_n": 8,
                "fb_hi": [0] * (total - 1), "fb_lo": [0] * total})
    expect_err("校验: 单路回读被拒",
               {"cycles": 2, "init_n": 8, "fb_hi": [0] * total})
    expect_err("校验: 非法电平被拒",
               {"cycles": 2, "init_n": 8,
                "fb_hi": [2] * total, "fb_lo": [0] * total})
    expect_err("校验: 首拍回读为高被拒",
               {"cycles": 2, "init_n": 8,
                "fb_hi": [1] + [0] * (total - 1),
                "fb_lo": [0] * total})
    expect_err("校验: 复位拍回读为高被拒",
               {"cycles": 2, "init_n": 8,
                "fb_hi": [0] * total,
                "fb_lo": [0] * 5 + [1] + [0] * (total - 6),
                "rst_intervals": [{"start": 5, "end": 5}]})


def test_model_unit() -> None:
    # 默认回声语义（fb_delay=2）的小序列单元核对
    m = GateInterlockModel(fb_delay=2)
    # beat0：cmd 已高、fb 低（前言后首拍），不产生沿
    r = m.step(0, 1, 0, 0, 0, 0)
    check("unit: beat0 无故障无队列", r.pend_hi == 0 and r.il_fault == 0)
    # beat1：cmd 保持高（命令沿在本拍延迟识别入队），fb 仍低
    r = m.step(1, 1, 0, 0, 0, 0)
    check("unit: beat1 命令沿入队", r.pend_hi == 1 and r.gh == 1)
    # beat2：fb 升高进入采样寄存器（fb_prev），但双延迟下回读沿下一拍才识别
    r = m.step(2, 1, 0, 1, 0, 0)
    check("unit: beat2 命令沿仍待配对", r.pend_hi == 1 and r.il_fault == 0)
    # beat3：回读沿识别并与命令沿配对
    r = m.step(3, 1, 0, 1, 0, 0)
    check("unit: beat3 回读配对成功", r.pend_hi == 0 and r.il_fault == 0)
    # 再造一条命令下降沿（beat4 cmd 拉低），永不回读 -> 超时缺失
    m.step(4, 0, 0, 1, 0, 0)   # 电平拉低
    r5 = m.step(5, 0, 0, 1, 0, 0)  # 命令下降沿延迟到本拍识别入队
    check("unit: 下降沿入队", r5.pend_hi == 1)
    # 识别拍 +3 拍仍无回读 => MISSING（pending），再下一拍锁存
    m.step(6, 0, 0, 1, 0, 0)
    m.step(7, 0, 0, 1, 0, 0)
    r8 = m.step(8, 0, 0, 1, 0, 0)
    check("unit: 超时判 MISSING(pending)",
          r8.il_pend == 1 and r8.il_kind == IL_KIND_MISSING
          and r8.il_side == IL_SIDE_HI and r8.il_dir == IL_FALL)
    r9 = m.step(9, 1, 1, 1, 1, 0)
    check("unit: 下一拍锁存且双路关断",
          r9.il_fault == 1 and r9.gh == 0 and r9.gl == 0)
    # 同步复位清零
    r10 = m.step(10, 0, 0, 0, 0, 1)
    check("unit: 复位清零",
          r10.il_fault == 0 and r10.pend_hi == 0 and r10.pend_lo == 0
          and r10.gh == 0 and r10.gl == 0)


def main() -> int:
    for t in (test_healthy_default_and_explicit,
              test_latency_1_2_legal_3_extra,
              test_missing_high_side, test_extra_uncommanded_pulse,
              test_missing_low_side, test_first_fault_only,
              test_reset_clears_fault_and_queues,
              test_latched_until_reset_then_healthy,
              test_validation, test_model_unit):
        print(f"\n----- {t.__name__} -----")
        t()
    print("\n" + "=" * 60)
    if FAILURES:
        print(f"FAILED {len(FAILURES)} check group(s): {FAILURES}")
        return 1
    print("ALL INTERLOCK TESTS PASSED")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
