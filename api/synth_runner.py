"""Yosys 综合封装：综合 hb_pwm 并检查意外锁存器。

判定方式：
1. `synth -flatten` 后用 `stat` 抓取 cell 统计；
2. `dfflibmap`/直接对生成网表 grep 锁存器原语（`\\DLATCH`、`$_DLATCH_`）；
3. 综合日志中出现 latch warning 也计入结果，便于人工复核。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RTL_DIR = os.path.join(ROOT, "rtl")
RTL_FILES = [
    os.path.join(RTL_DIR, "hb_pwm.v"),
    os.path.join(RTL_DIR, "gate_interlock.v"),
    os.path.join(RTL_DIR, "hb_pwm_safe.v"),
]
TOP = "hb_pwm_safe"


def _tool(name: str) -> str:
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


class SynthError(RuntimeError):
    pass


def run_synth() -> dict:
    yosys = _tool("yosys")
    work = tempfile.mkdtemp(prefix="hb_synth_")
    try:
        script = os.path.join(work, "synth.ys")
        netlist = os.path.join(work, "hb_pwm_gate.v")
        read_cmds = "\n".join(f"read_verilog -sv {p}" for p in RTL_FILES)
        with open(script, "w") as f:
            f.write("\n".join([
                read_cmds,
                f"synth -flatten -top {TOP}",
                f"write_verilog {netlist}",
            ]) + "\n")
        proc = subprocess.run([yosys, "-s", script],
                              capture_output=True, text=True, cwd=work)
        log = proc.stdout + proc.stderr
        if proc.returncode != 0:
            raise SynthError(f"yosys 综合失败:\n{log}")

        with open(netlist) as f:
            netlist_text = f.read()

        latch_cells = re.findall(r"(?:\\|\\\$_)?(?:DLATCH\w*|\\$_DLATCH_\w+)",
                                 netlist_text)
        latch_log_hits = [ln for ln in log.splitlines()
                          if re.search(r"latch", ln, re.IGNORECASE)]

        # 解析 stat：行形如 "      53   $_ANDNOT_"（数量在前、单元名在后）
        cell_counts: dict[str, int] = {}
        ff_total = 0
        for m in re.finditer(r"^\s*(\d+)\s+(\$_\w+_)\s*$", log, re.MULTILINE):
            cnt, cell = int(m.group(1)), m.group(2)
            cell_counts[cell] = cell_counts.get(cell, 0) + cnt
            if "DFF" in cell or "DLATCH" in cell:
                ff_total += cnt
        # 归并成简表
        buckets = {"and": 0, "or": 0, "not": 0, "xor": 0,
                   "mux": 0, "dff": 0, "latch": 0}
        for cell, cnt in cell_counts.items():
            name = cell.strip("$_").upper()
            if "DLATCH" in name:
                buckets["latch"] += cnt
            elif "DFF" in name:
                buckets["dff"] += cnt
            elif name.startswith("MUX"):
                buckets["mux"] += cnt
            elif name.startswith(("AND", "NAND")):
                buckets["and"] += cnt
            elif name.startswith(("OR", "NOR")):
                buckets["or"] += cnt
            elif name.startswith("NOT"):
                buckets["not"] += cnt
            elif name.startswith(("XOR", "XNOR")):
                buckets["xor"] += cnt
        buckets["ff_total"] = ff_total

        return {
            "status": "ok",
            "top": TOP,
            "rtl_files": [os.path.basename(p) for p in RTL_FILES],
            "toolchain": {"yosys": yosys},
            "latch_cells_in_netlist": sorted(set(latch_cells)),
            "latch_related_log_lines": latch_log_hits,
            "no_unexpected_latches": len(latch_cells) == 0,
            "cell_counts": cell_counts,
            "cell_stats": buckets,
            "log_tail": log.splitlines()[-40:],
        }
    finally:
        shutil.rmtree(work, ignore_errors=True)
