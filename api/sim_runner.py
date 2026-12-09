"""Icarus Verilog 仿真执行 + 波形分析 + 参考模型逐拍比对。

设计要点：
- 每次请求使用独立临时目录，全部用绝对路径传参，不依赖 cwd；
- 测试台自身有 3 个时钟沿的上电复位前言（rst->写初始 N->释放），
  参考模型按相同前言驱动后，再与 CSV 的逐拍记录对齐；
- 比对字段覆盖 gh/gl/tick/n_active/n_shadow/state/side/offcnt/lock。
"""
from __future__ import annotations

import csv
import os
import shutil
import subprocess
import tempfile
from dataclasses import asdict

from .refmodel import (HbPwmModel, GateInterlockModel, TICKS, S_RUN,
                       SIDE_HI, SIDE_LO)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RTL_DIR = os.path.join(ROOT, "rtl")
RTL = os.path.join(RTL_DIR, "hb_pwm.v")
RTL_SAFE = os.path.join(RTL_DIR, "hb_pwm_safe.v")
RTL_IL = os.path.join(RTL_DIR, "gate_interlock.v")
TB = os.path.join(ROOT, "tb", "tb_hb_pwm.v")


def _tool(name: str) -> str:
    """优先 PATH，其次常见的用户态/系统 oss-cad-suite 安装位置。"""
    p = shutil.which(name)
    if p:
        return p
    home = os.path.expanduser("~")
    for d in ("/opt/oss-cad-suite/bin",
              f"{home}/.local/opt/oss-cad-suite/bin",
              f"{home}/oss-cad-suite/bin"):
        cand = os.path.join(d, name)
        if os.path.exists(cand):
            return cand
    return name


class SimError(RuntimeError):
    pass


def _build_stim(total_beats: int, init_n: int, n_writes, oc_intervals,
                rst_intervals):
    stim = [dict(rst=0, oc=0, n_we=0, n_data=0) for _ in range(total_beats)]
    for iv in oc_intervals:
        for b in range(iv["start"], iv["end"] + 1):
            stim[b]["oc"] = 1
    for iv in rst_intervals:
        for b in range(iv["start"], iv["end"] + 1):
            stim[b]["rst"] = 1
    for w in n_writes:
        stim[w["beat"]]["n_we"] = 1
        stim[w["beat"]]["n_data"] = w["value"]
    return stim


def _normalize_readbacks(req: dict, total_beats: int,
                         rst_intervals) -> tuple[list[int], list[int]]:
    """取出两路逐拍回读并做规格校验。

    - 缺省（旧请求）：返回空表，测试台按同拍跟随原始命令的健康链路驱动；
    - 显式给表：长度必须等于总拍数，元素 0/1，首拍与全部复位拍必须为低。
    """
    fb_hi = req.get("fb_hi")
    fb_lo = req.get("fb_lo")
    if fb_hi is None and fb_lo is None:
        return [], []
    if fb_hi is None or fb_lo is None:
        raise SimError("fb_hi 与 fb_lo 必须同时提供（逐拍 0/1 等长数组）")
    if len(fb_hi) != total_beats or len(fb_lo) != total_beats:
        raise SimError(
            f"回读数组长度必须等于总拍数 {total_beats}："
            f"fb_hi={len(fb_hi)}, fb_lo={len(fb_lo)}")
    for name, seq in (("fb_hi", fb_hi), ("fb_lo", fb_lo)):
        if any(v not in (0, 1) for v in seq):
            raise SimError(f"{name} 只允许 0/1")
    rst_beats = {b for iv in rst_intervals
                 for b in range(iv["start"], iv["end"] + 1)}
    rst_beats.add(0)                       # 初始拍回读必须为低
    for b in sorted(rst_beats):
        if b < total_beats and (fb_hi[b] or fb_lo[b]):
            raise SimError(f"初始/复位拍 {b} 的回读必须为低")
    return list(fb_hi), list(fb_lo)


def run_simulation(req: dict) -> dict:
    cycles = int(req.get("cycles", 6))
    init_n = int(req.get("init_n", 8))
    n_writes = req.get("n_writes", []) or []
    oc_intervals = req.get("oc_intervals", []) or []
    rst_intervals = req.get("rst_intervals", []) or []

    if not (1 <= cycles <= 256):
        raise SimError("cycles 必须在 1..256")
    if not (0 <= init_n <= 16):
        raise SimError("init_n 必须在 0..16")
    total_beats = cycles * TICKS
    for w in n_writes:
        if not (0 <= w["beat"] < total_beats):
            raise SimError(f"n_writes.beat 越界: {w['beat']}")
        if not (0 <= w["value"] <= 16):
            raise SimError(f"n_writes.value 越界: {w['value']}")
    for iv in (*oc_intervals, *rst_intervals):
        if not (0 <= iv["start"] <= iv["end"] < total_beats):
            raise SimError(f"区间越界或反向: {iv}")

    fb_hi, fb_lo = _normalize_readbacks(req, total_beats, rst_intervals)

    work = tempfile.mkdtemp(prefix="hb_sim_")
    try:
        trace_path = os.path.join(work, "trace.csv")
        vvp_path = os.path.join(work, "a.out")
        plus = [
            f"+cycles={cycles}",
            f"+init={init_n}",
            f"+trace={trace_path}",
        ]
        for k, w in enumerate(n_writes):
            plus.append(f"+nw{k}={w['beat']}-{w['value']}")
        for k, iv in enumerate(oc_intervals):
            plus.append(f"+oc{k}={iv['start']}-{iv['end']}")
        for k, iv in enumerate(rst_intervals):
            plus.append(f"+rst{k}={iv['start']}-{iv['end']}")

        # 显式回读表落文件，测试台按全局拍装入（缺省走同拍 echo 健康链路）
        fb_path = None
        if fb_hi:
            fb_path = os.path.join(work, "fb.csv")
            with open(fb_path, "w") as f:
                for b, (h, l) in enumerate(zip(fb_hi, fb_lo)):
                    f.write(f"{b},{h},{l}\n")
            plus.append(f"+fbfile={fb_path}")

        iverilog = _tool("iverilog")
        vvp = _tool("vvp")
        cmp = subprocess.run(
            [iverilog, "-g2012", "-Wall", "-o", vvp_path,
             RTL, RTL_IL, RTL_SAFE, TB],
            capture_output=True, text=True, cwd=work,
        )
        if cmp.returncode != 0:
            raise SimError(f"iverilog 编译失败:\n{cmp.stdout}\n{cmp.stderr}")
        run = subprocess.run(
            [vvp, vvp_path, *plus], capture_output=True, text=True, cwd=work,
        )

        if not os.path.exists(trace_path):
            raise SimError(f"vvp 未产出波形:\n{run.stdout}\n{run.stderr}")

        with open(trace_path, newline="") as f:
            rows = list(csv.DictReader(f))
        int_fields = ("beat", "tick", "cycle", "gh", "gl", "oc", "rst",
                      "nwe", "ndata", "n_active", "n_shadow", "state",
                      "side", "offcnt", "lock",
                      "cmd_hi", "cmd_lo", "fb_hi", "fb_lo",
                      "il_fault", "il_pend", "il_side", "il_dir",
                      "il_kind", "il_beat", "pend_hi", "pend_lo")
        beats = [{k: int(r[k]) for k in int_fields} for r in rows]

        # ---------- 参考模型 1：PWM（复刻测试台 18 沿上电前言）----------
        # 复位 1 沿 + 写初始 N 1 沿 + 空走 14 沿（与 TB 显式沿数一致，
        # TB initial 的首个等待沿额外消耗一拍），结束于 pre-tick=15/WAIT，
        # 使 beat0 沿 WAIT->RUN 且 post tick=0
        model = HbPwmModel()
        model.step(rst=1, oc=0, n_we=0, n_data=0)
        model.step(rst=0, oc=0, n_we=1, n_data=init_n)
        for _ in range(14):
            model.step(rst=0, oc=0, n_we=0, n_data=0)
        stim = _build_stim(len(beats), init_n, n_writes,
                           oc_intervals, rst_intervals)
        mismatches = []
        pwm_fields = ("tick", "n_active", "n_shadow", "state", "side",
                      "offcnt", "lock")
        cmd_mismatches = []
        for b, s in zip(beats, stim):
            exp = model.step(s["rst"], s["oc"], s["n_we"], s["n_data"])
            for k in pwm_fields:
                if getattr(exp, k) != b[k]:
                    mismatches.append(
                        {"beat": b["beat"], "field": k,
                         "rtl": b[k], "refmodel": getattr(exp, k)})
            # 联锁前的原始命令必须与 PWM 模型的 gh/gl 一致
            if exp.gh != b["cmd_hi"] or exp.gl != b["cmd_lo"]:
                cmd_mismatches.append(
                    {"beat": b["beat"], "cmd_hi": b["cmd_hi"],
                     "cmd_lo": b["cmd_lo"], "ref_gh": exp.gh,
                     "ref_gl": exp.gl})

        # ---------- 参考模型 2：门极回读联锁，逐拍比对 ----------
        # 联锁采样 hb_pwm 的寄存器输出，命令沿天然延迟一拍；默认健康链路的
        # 回读再经一级回声寄存器（延迟两拍），显式回读只延迟一拍。模型内部
        # 用延迟流水线复刻，上电/复位寄存器均为 0，逐拍统一处理即可。
        il = GateInterlockModel(fb_delay=1 if fb_hi else 2)
        il_mismatches = []
        il_fields = ("gh", "gl", "il_fault", "il_pend", "il_side",
                     "il_dir", "il_kind", "il_beat", "pend_hi", "pend_lo")
        for b in beats:
            exp = il.step(b["beat"], b["cmd_hi"], b["cmd_lo"],
                          b["fb_hi"], b["fb_lo"], b["rst"])
            for k in il_fields:
                if getattr(exp, k) != b[k]:
                    il_mismatches.append(
                        {"beat": b["beat"], "field": k,
                         "rtl": b[k], "refmodel": getattr(exp, k)})

        analytics = _analyze(beats, n_writes, oc_intervals)
        analytics["refmodel_mismatches"] = mismatches
        analytics["cmd_refmodel_mismatches"] = cmd_mismatches
        analytics["interlock_refmodel_mismatches"] = il_mismatches
        analytics["interlock"] = _interlock_summary(beats, fb_hi, fb_lo)

        all_mm = mismatches + cmd_mismatches + il_mismatches
        return {
            "status": "ok" if run.returncode == 0 and not all_mm else "fail",
            "readback_source": "request" if fb_hi else "default_echo",
            "toolchain": {
                "iverilog": iverilog,
                "vvp": vvp,
            },
            "simulation": {
                "cycles": cycles,
                "total_beats": total_beats,
                "returncode": run.returncode,
                "stdout": run.stdout.strip(),
                "stderr": run.stderr.strip(),
                "warnings": cmp.stderr.strip(),
            },
            "beats": beats,
            "gates": [{"beat": b["beat"], "tick": b["tick"],
                       "gh": b["gh"], "gl": b["gl"],
                       "cmd_hi": b["cmd_hi"], "cmd_lo": b["cmd_lo"],
                       "fb_hi": b["fb_hi"], "fb_lo": b["fb_lo"],
                       "il_fault": b["il_fault"],
                       "il_pend": b["il_pend"],
                       "lock": b["lock"]} for b in beats],
            **analytics,
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _interlock_summary(beats: list[dict], fb_hi, fb_lo) -> dict:
    """联锁结果汇总：故障记录、锁存拍、关断拍、回读来源。"""
    pend_row = next((b for b in beats if b["il_pend"]), None)
    latch_row = next((b for b in beats if b["il_fault"]), None)
    fault_record = None
    if pend_row is not None:
        fault_record = {
            "side": "high" if pend_row["il_side"] else "low",
            "direction": "rise" if pend_row["il_dir"] else "fall",
            "kind": "extra_readback" if pend_row["il_kind"]
            else "missing_readback",
            "beat": pend_row["il_beat"],
            "detected_beat": pend_row["beat"],
            "latched_beat": latch_row["beat"] if latch_row else None,
        }
    gated_off = [b["beat"] for b in beats
                 if b["il_fault"] and not (b["gh"] or b["gl"])]
    return {
        "fault": latch_row is not None,
        "fault_record": fault_record,
        "latched_beat": latch_row["beat"] if latch_row else None,
        "gated_off_beats": gated_off,
        "explicit_readback": bool(fb_hi),
    }


def _analyze(beats: list[dict], n_writes, oc_intervals) -> dict:
    # ---- 直通 / 锁定期间出管 / tick 序列 ----
    shoot = [b["beat"] for b in beats if b["gh"] and b["gl"]]
    locked_on = [b["beat"] for b in beats if b["lock"] and (b["gh"] or b["gl"])]

    # ---- 实际换向全关间隔（同一 RUN 区内、异侧相邻脉冲之间）----
    # 同管续流（gap=0 同侧）不算换向，不记录；锁定恢复时重置基线
    dead_gaps, last_on_side, gap = [], None, 0
    min_gap = None
    for b in beats:
        on_side = 1 if b["gh"] else (2 if b["gl"] else 0)
        if b["lock"]:
            last_on_side, gap = None, 0      # 保护全关，重置基线
        elif on_side:
            # 异侧且中间确有全关拍才是换向；gap==0 不可能发生于异侧
            if last_on_side is not None and on_side != last_on_side and gap > 0:
                dead_gaps.append(gap)
                min_gap = gap if min_gap is None else min(min_gap, gap)
            last_on_side, gap = on_side, 0
        else:
            gap += 1
    dead_violations = [g for g in dead_gaps if g < 2]

    # ---- 周期起点（tick==0 的拍）----
    cycle_starts = [b["beat"] for b in beats if b["tick"] == 0]

    # ---- N 写入点与实际生效点（n_active 变化后的第一个 tick0）----
    n_changes = []
    for w in n_writes:
        wb = w["beat"]
        wtick = beats[wb]["tick"] if wb < len(beats) else None
        eff = next((b["beat"] for b in beats
                    if b["beat"] > wb and b["tick"] == 0
                    and b["n_active"] == w["value"]), None)
        n_changes.append({"write_beat": wb, "write_tick": wtick,
                          "value": w["value"],
                          "effective_beat": eff,
                          "effective_tick": 0 if eff is not None else None})

    # ---- 过流事件：解除拍、锁存释放拍、恢复(首次开通)拍、等待拍数、相位、N ----
    oc_events = []
    for iv in oc_intervals:
        clear_beat = iv["end"] + 1            # 首个采样到 oc=0 的拍
        after = [b for b in beats if b["beat"] >= clear_beat]
        unlock = next((b for b in after if b["lock"] == 0), None)
        first_on = next((b for b in after if b["gh"] or b["gl"]), None)
        ev = {
            "oc_start_beat": iv["start"],
            "oc_end_beat": iv["end"],
            "clear_beat": clear_beat,
            "clear_tick": beats[clear_beat]["tick"]
            if clear_beat < len(beats) else None,
            "lock_release_beat": unlock["beat"] if unlock else None,
            "resume_beat": first_on["beat"] if first_on else None,
            "resume_tick": first_on["tick"] if first_on else None,
            # 解除到首次开通的拍数（不含解除拍本身）
            "wait_beats": (first_on["beat"] - clear_beat)
            if first_on else None,
            "n_used_at_resume": first_on["n_active"] if first_on else None,
            "first_gate": ("gh" if first_on and first_on["gh"]
                           else "gl" if first_on else None),
            "phase_restart_at_tick0":
                bool(first_on and first_on["tick"] == 0),
        }
        oc_events.append(ev)

    return {
        "cycle_starts": cycle_starts,
        "n_changes": n_changes,
        "oc_events": oc_events,
        "checks": {
            "shoot_through_beats": shoot,
            "locked_gate_violation_beats": locked_on,
            "observed_dead_gaps_beats": dead_gaps,
            "min_dead_gap_beats": min_gap,
            "deadtime_violation_beats": dead_violations,
            "all_pass": not (shoot or locked_on or dead_violations),
        },
    }
