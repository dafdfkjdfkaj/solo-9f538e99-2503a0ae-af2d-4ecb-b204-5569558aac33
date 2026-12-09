#!/usr/bin/env bash
# Yosys 综合 hb_pwm 并确认网表中无锁存器原语
set -euo pipefail
cd "$(dirname "$0")/.."
export PATH="$PATH:/opt/oss-cad-suite/bin:$HOME/.local/opt/oss-cad-suite/bin"
YOSYS="$(command -v yosys)"
echo "yosys: $YOSYS ($("$YOSYS" -V))"

mkdir -p synth/out
cat > synth/out/synth.ys <<'EOF'
read_verilog -sv rtl/hb_pwm.v
read_verilog -sv rtl/gate_interlock.v
read_verilog -sv rtl/hb_pwm_safe.v
synth -flatten -top hb_pwm_safe
write_verilog synth/out/hb_pwm_gate.v
stat
EOF

"$YOSYS" -s synth/out/synth.ys 2>&1 | tee synth/out/yosys.log

if grep -E 'DLATCH|\$_DLATCH_' synth/out/hb_pwm_gate.v; then
  echo "LATCH FOUND IN NETLIST - FAIL"
  exit 1
fi
echo "NO LATCH PRIMITIVES IN NETLIST - OK"
