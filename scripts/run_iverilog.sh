#!/usr/bin/env bash
# 用 Icarus Verilog 跑随仓样例。工具查找顺序：PATH -> /opt/oss-cad-suite/bin
set -euo pipefail
cd "$(dirname "$0")/.."

export PATH="$PATH:/opt/oss-cad-suite/bin:$HOME/.local/opt/oss-cad-suite/bin"
IVERILOG="$(command -v iverilog)"
VVP="$(command -v vvp)"
echo "iverilog: $IVERILOG ($($IVERILOG -V 2>/dev/null | head -1))"

OUT=sim/out
mkdir -p "$OUT"

run_case () {
  local name="$1"; shift
  echo "=== case: $name ==="
  "$IVERILOG" -g2012 -Wall -o "$OUT/$name.vvp" \
      rtl/hb_pwm.v rtl/gate_interlock.v rtl/hb_pwm_safe.v tb/tb_hb_pwm.v
  "$VVP" "$OUT/$name.vvp" "+trace=$OUT/$name.csv" "$@"
}

# 1) 基线 N=8，四个周期
run_case baseline      +cycles=4 +init=8

# 2) 周期内改 N：beat 5（tick5）写 N=2，应从下一周期 tick0 生效
run_case n_change      +cycles=6 +init=8 +nw0=5-2

# 3) 边界拍写 N：beat 15 写 N=4，下一周期立即生效
run_case n_boundary    +cycles=4 +init=8 +nw0=15-4

# 4) 窄脉冲 N=1：高侧单拍窗口 < 2 拍死区，脉冲被吞、不补发
run_case narrow_n1     +cycles=4 +init=1

# 5) 窄脉冲 N=2：高侧 2 拍，仅 1 拍有效高脉冲
run_case narrow_n2     +cycles=4 +init=2

# 6) 过流恢复：beat 12..20 过流，期间 beat 17 写 N=4；
#    解除后等周期边界，用最新 N 恢复
run_case oc_recover    +cycles=8 +init=8 +oc0=12-20 +nw0=17-4

# 7) 过流正好在周期边界解除（end=15）
run_case oc_boundary   +cycles=6 +init=8 +oc0=8-15

# 8) 过流期间 N 多次写，恢复取最后一次
run_case oc_multiwrite +cycles=8 +init=8 +oc0=10-25 +nw0=12-2 +nw1=20-12 +nw2=24-6

# 9) 极限 N=0（全低侧窗口）与 N=16（全高侧窗口）
run_case n_zero        +cycles=3 +init=0
run_case n_full        +cycles=3 +init=16

# 10) 同步复位
run_case sync_reset    +cycles=6 +init=8 +rst0=20-22 +nw0=30-5

echo "ALL IVERILOG CASES DONE -> $OUT/*.csv"
