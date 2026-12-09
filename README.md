# 半桥 PWM 单时钟控制器 + 门极回读联锁 —— 降压电源试验台

固定节拍采样的半桥 PWM 控制器（可综合 Verilog，单时钟域），叠加单时钟、可
综合的**门极回读联锁**，配套 Icarus Verilog 仿真、Yosys 综合检查与 FastAPI
服务（Docker Compose 启动）。

## 1. 功能规格

### 1.1 PWM 控制器

| 项目 | 规格 |
|---|---|
| 节拍 | 每周期 16 拍，`tick=0..15`，单时钟同步 |
| 导通窗口 | `tick < N` 为高侧窗口，其余为低侧窗口 |
| N 范围 | 0..16（5 bit）；周期内写入进影子寄存器，**周期末沿装入，下一周期生效**；与末沿同拍写入直接取新值 |
| 死区 | 换向后两管**全关 ≥ 2 拍**，死区计满按**当拍**窗口开管；窗口已翻则**错过脉冲不补发**（窄脉冲被吞） |
| 过流 `oc` | 同步采样，当拍立即关两管并锁定；锁定期间**载波 tick 冻结**（相位不跑动）、**仍可写 N**；解除后从冻结点走到下一个周期边界（tick0），用**最新 N 从完整周期恢复**，恢复首拍直接出管。冻结策略的取舍见 NOTES.md 第 1 节 |
| 复位 `rst` | 同步复位，关两管、载波归零并冻结、N 清零 |
| 直通保护 | 任意拍 `gh & gl` 不可能同时为 1（测试台 + Python 双重检查） |

状态机：`S_RUN`（正常出管）→ 过流/复位 → `S_LOCK`（全关）→
`oc` 解除 → `S_WAIT`（全关等 tick0 边界）→ `S_RUN`。

### 1.2 门极回读联锁（`rtl/gate_interlock.v`，顶层 `hb_pwm_safe`）

对上接 PWM 的两路原始门极命令 `cmd_hi/cmd_lo`，对下采样驱动板两路门极
回读 `fb_hi/fb_lo`，同侧、同方向的命令边沿与回读边沿按 FIFO 次序**逐一
配对**：

| 项目 | 规格 |
|---|---|
| 配对窗 | 回读允许与命令**同拍**，或**迟到 1～2 拍**（delay 0/1/2 合法） |
| 回读缺失 | 队首命令沿超过 2 拍仍无匹配回读，最迟在可判定后的**下一拍锁存**，记 `MISSING` + 侧别 + 边沿方向 + **命令拍** |
| 回读多出 | 回读沿到达时无待配对命令、方向不符或已出配对窗，记 `EXTRA` + 侧别 + 方向 + **多出的回读拍** |
| 首故障 | 每拍只锁存检出的**首个**故障，记录保持到同步复位 |
| 锁存后行为 | 两路门极命令 `gh/gl` **恒为低**（组合门控，检出当拍即切断），直到同步复位 |
| 复位 | 同步复位清除故障记录与全部待配对边沿；初始拍与复位拍回读均为低 |
| 可综合性 | 单一时钟、所有寄存器在同一个时序 always 块先默认后分支赋值，**综合无锁存器**（Yosys 实测 latch=0） |

## 2. 目录结构

```
rtl/hb_pwm.v            PWM 控制器 RTL（单一时序 always，无锁存器）
rtl/gate_interlock.v    门极回读联锁 RTL（边沿配对 FIFO + 故障锁存）
rtl/hb_pwm_safe.v       顶层：hb_pwm + gate_interlock，gh/gl 为联锁后门极
tb/tb_hb_pwm.v          plusarg / 回读文件驱动、带自检的 Icarus 测试台
api/refmodel.py         PWM 与联锁的 Python 逐拍参考模型
api/sim_runner.py       iverilog/vvp 执行、CSV 解析、双参考模型比对
api/synth_runner.py     Yosys 综合 hb_pwm_safe + 锁存器检查
api/main.py             FastAPI：/health /simulate /synthesize，/docs 为 Swagger
scripts/run_iverilog.sh 随仓 10 组样例
scripts/run_yosys.sh    综合脚本
tests/test_scenarios.py PWM 端到端 Python 自测
tests/test_interlock.py 联锁端到端自测（缺失/多出/延迟/复位/校验）
Dockerfile, docker-compose.yml, requirements.txt
```

## 3. Docker Compose 启动

```bash
docker compose up --build
# 浏览器打开 http://localhost:8000/docs
```

镜像基于 `debian:bookworm-slim`，apt 安装 `iverilog`/`yosys`，pip 安装
FastAPI。每次请求在容器内独立临时目录编译运行，互不干扰。

本地无 Docker 时（本机用户态工具链）：

```bash
export PATH="$PATH:/opt/oss-cad-suite/bin"
pip install -r requirements.txt
uvicorn api.main:app --host 0.0.0.0 --port 8000
```

## 4. /docs 请求怎么填（全局拍编号 = 16×cycle + tick）

`POST /simulate`：

```json
{
  "cycles": 8,
  "init_n": 8,
  "n_writes": [
    {"beat": 17, "value": 4}
  ],
  "oc_intervals": [
    {"start": 12, "end": 20}
  ],
  "rst_intervals": []
}
```

- `n_writes[].beat`：**哪一拍**的时钟沿写 N；
- `oc_intervals[]`：**过流从哪拍到哪拍**，闭区间；
- `rst_intervals[]`：同步复位区间（可选）；
- `fb_hi` / `fb_lo`（可选）：两路**逐拍回读电平**（0/1 数组，长度必须等于
  `16*cycles`）。**不传**时测试台用门极延迟一拍的健康链路回声驱动，联锁不
  应报故障，旧请求完全兼容；显式给出时首拍与所有复位拍必须为低，否则返回
  400。断线/卡住场景即把对应侧回读拉低或注入多余跳变。

回包关键字段：

- `readback_source`：`default_echo`（未传回读，健康回声）或 `request`；
- `gates[]` / `beats[]`：**逐拍命令、回读与联锁状态**。每行除原 PWM 字段外
  新增 `cmd_hi/cmd_lo`（联锁前原始命令）、`fb_hi/fb_lo`（回读电平）、
  `il_fault`（锁存）、`il_pend`（本拍检出待锁存）、`il_side/il_dir/il_kind/
  il_beat`（故障侧别/方向/类别/拍号）、`pend_hi/pend_lo`（两侧待配对边沿数）；
- `interlock`：联锁汇总——`fault`、`fault_record`（侧别 high/low、方向
  rise/fall、类别 missing/extra_readback、命令拍或回读拍、检出拍、锁存拍）、
  `latched_beat`、`gated_off_beats`；
- `cycle_starts`：**周期起点**（所有 tick=0 的全局拍）；
- `n_changes[]`：写入拍、写入时 tick、实际生效拍；
- `oc_events[]`：解除拍 `clear_beat`、恢复拍 `resume_beat`、
  **解除到首次开通的拍数 `wait_beats`**、恢复相位是否 tick0、恢复所用 N；
- `checks`：直通拍、锁定违规拍、实测死区间隔、最小死区、总体结论；
- `refmodel_mismatches` / `cmd_refmodel_mismatches` /
  `interlock_refmodel_mismatches`：PWM、原始命令、联锁三套 RTL 与 Python
  参考模型的逐拍比对差异（均应为空）。

### 断线/卡住回读怎么造

```jsonc
// 高侧驱动板断线：fb_hi 全程为低，联锁在命令上升沿配对窗耗尽后判 MISSING，
// 下一拍锁存并把两路门极切到低；fb_lo 仍给健康回声（数组长度=16*cycles）
{ "cycles": 6, "init_n": 8,
  "fb_hi": [0, 0, 0],
  "fb_lo": [0, 0, 1] }
```

## 5. 随仓样例与自测

```bash
scripts/run_iverilog.sh          # Icarus 跑 10 组样例，CSV 落 sim/out/
python3 -m tests.test_scenarios  # PWM 端到端断言（窄脉冲/过流恢复等）
python3 -m tests.test_interlock  # 联锁断言（缺失/多出/延迟/复位/校验）
scripts/run_yosys.sh             # 综合 hb_pwm_safe 并 grep 网表锁存器原语
# 或经 API（注意 /synthesize 为 POST）：
curl -s -X POST localhost:8000/synthesize | python3 -m json.tool
```

样例覆盖：基线 N=8、周期内/边界改 N、窄脉冲 N=1/N=2、N=0/N=16、
过流恢复（含边界解除、过流中多次写 N）、同步复位。

## 6. 实测记录与待办

见 `NOTES.md`（实现说明、实测结果、待完成项随交付更新）。
