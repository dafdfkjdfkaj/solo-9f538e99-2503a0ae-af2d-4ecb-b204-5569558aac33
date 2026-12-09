# 实现说明、实测记录与待完成项

> 本文按交付前核对结果如实记录。所有“实测”数字均来自本仓 Icarus Verilog
> 仿真（`scripts/run_iverilog.sh`）、`tests/test_scenarios.py` 与 Yosys
> 综合输出，可复现。

## 1. 实现要点（`rtl/hb_pwm.v`）

- **单时钟、单时序 always 块**：所有寄存器（`gh/gl/tick/n_active/n_shadow/
  state/side/off_cnt/cycle_cnt`）在 `posedge clk` 的同一个块内赋值，块首先给
  默认值再按分支覆盖 → 综合无锁存器（见第 4 节）。
- **16 拍载波**：`tick` 0..15 循环；`window = (tick < n_active)`。
- **N 影子/活动双寄存器**：`n_we` 任何状态下都写 `n_shadow`；仅在 `tick==15`
  的时钟沿把影子装入 `n_active`，故周期内改值下一周期才用；与末沿同拍写入时
  直接取新值（`n_we ? n_data : n_shadow`）。
- **死区 ≥2 拍**：`off_cnt` 在换向后累计全关拍，满 `DEAD_TICKS=2` 才按**当拍**
  窗口开管；若此时窗口已翻到对侧，错过的导通脉冲**不补发**（窄脉冲被自然吞掉）。
- **三态 FSM**：`S_RUN` 正常出管；`S_LOCK` 过流/复位锁定全关；`S_WAIT` 解除后
  等周期边界。`oc` 同步采样，当拍立即全关进 LOCK。
- **恢复语义**：解除后走到下一个 `tick==0` 边界，用最新 `n_active` 从**完整
  周期**恢复；恢复首拍从 `SIDE_NONE` 直接按窗口出管（锁定期间一直全关，无需再
  插死区）。

### 关于过流期间载波相位的设计决定（需评审确认）

任务书要求“过流解除后核对恢复等待和载波相位”。本实现在 **LOCK 期间冻结
载波 `tick`**（复位同样冻结并归零），解除后从冻结点继续走到下一个 tick0：

- 好处：保护期间相位不跑动，恢复点严格落在完整周期边界，相位可预测；
- 代价：过流持续时间不计入载波，恢复等待拍数 = `16 - 冻结tick`（与过流长短
  无关，只与触发时相位有关）。

若台架期望“过流期间载波仍自由走动”，需把 `oc` 分支里的 tick 更新放开——这是
一处明确的可配置点，已在第 5 节列为待确认项。当前测试与参考模型均按“冻结”
实现并逐拍一致。

## 2. 自测：窄脉冲（实测）

以稳态周期（低侧切入，每换向点 2 拍全关）实测：

| N | 高侧窗口 | 实测高侧导通 tick | 结论 |
|---|---|---|---|
| 0 | 无 | 无高脉冲；低侧 tick0..15 全开 | 无换向，无死区损耗 |
| 1 | tick0 | 无（整窗落进死区，被吞不补发） | 窄脉冲吞掉 |
| 2 | tick0,1 | 无（整窗落进死区） | 窄脉冲吞掉 |
| 3 | tick0..2 | 仅 tick3 一拍 | 临界窄脉冲 |
| 8 | tick0..7 | tick3..8（6 拍） | 入向死区吃掉前 2 拍 |
| 16 | tick0..15 | tick0..15 全开 | 无换向，无死区损耗 |

N=8 稳态完整一拍序列（tick0..15）：
`L .. HH HH HH .. LLLLL`
（tick0 低侧续流；tick1,2 全关；tick3..8 高侧；tick9,10 全关；tick11..15 低侧）

## 3. 自测：过流恢复（实测，主用例 oc=beat12..20，期间 beat17 写 N=4）

| 指标 | 实测值 |
|---|---|
| 过流触发 | beat12，触发前 tick11，LOCK 后冻结在 tick11 |
| 过流期间 | beat12..20 两管全程全关；`n_shadow` 在 beat17 更新为 4 |
| 解除拍 `clear_beat` | beat21（首个 oc=0 拍，post tick12） |
| 锁存释放/恢复拍 | beat25，相位 tick0 |
| 解除→首次开通 `wait_beats` | **4 拍**（tick12→15 走完到边界） |
| 恢复所用 N | **4**（最新写入值），首管 `gh` |
| 恢复周期高侧 | tick0..4（从 NONE 启动，无入向死区） |
| 周期起点 `cycle_starts` | 0, 25, 41, 57, …（恢复后每 16 拍） |

边界与多写用例：

- `oc=beat8..15`：冻结 tick7，解除拍 tick8，等待 **8 拍**后 beat24/tick0 恢复，
  首管 gh，`phase_restart_at_tick0=true`。
- `oc=beat10..25` 且期间三次写 N（2→12→6）：恢复取最后值 **N=6**，
  解除拍 tick10，等待 6 拍到 tick0。

同步复位用例（rst=beat20..22，beat30 写 N=5）：复位拍两管全关、tick 冻结在 0、
状态 LOCK；释放后 beat38/tick0 恢复并采用 N=5，高侧 tick0..5。

## 4. 综合（Yosys 0.58，`scripts/run_yosys.sh`）

顶层 `synth -flatten -top hb_pwm_safe`（含 hb_pwm + gate_interlock）后网表
统计：

- 触发器 **223 个 DFF**（`$_SDFF*_`/`$_DFF*_` 系列），与设计寄存器位宽总和
  一致；
- 锁存器原语 **0 个**：网表 grep `DLATCH`/`$_DLATCH_` 计数为 0，联锁新增的
  配对队列/故障寄存器全部进 DFF，无任何锁存器；
- 组合逻辑：AND 类 1109、OR 类 711、NOT 369、XOR/XNOR 178、MUX 1797；
- iverilog 仅剩 `@* 对数组整体敏感` 的良性告警（队列计数组合块），无功能影响。

`POST /synthesize` 回包 `no_unexpected_latches=true`、`cell_stats.latch=0`。

## 4b. 门极回读联锁实现要点（`rtl/gate_interlock.v`）

- **单时钟、单一时序 always 块**：命令/回读基线、两侧配对 FIFO、故障锁存
  全部在 `posedge clk` 同一块内赋值，块首先给每个寄存器默认值再按分支覆盖；
  队列改动在临时数组上阻塞计算后整体回写 → 综合无锁存器。
- **配对 FIFO（每侧深 4）**：每拍先把命令边沿入队，再处理回读边沿与队首
  按“同侧+同方向+delay≤2”配对；不合法即 `EXTRA`，队首超时（`beat-cmd_beat
  >2`）即 `MISSING`。每拍只锁存首个故障。
- **次拍锁存与组合门控**：故障在检出拍置 `fault_pending`，下一拍转入
  `fault` 保持；门极 `gh/gl = cmd & ~(fault|fault_pending)`，检出当拍即切断，
  锁存后恒低，直到同步复位。
- **采样相位（关键，经独立 probe 验证）**：联锁与 hb_pwm 同时钟沿，联锁在
  beat b 沿采样到的命令是 hb_pwm 的沿前输出（=记录拍 b-1 门极），故命令沿
  比记录电平跳变晚一拍识别；默认健康链路的回读再经一级回声寄存器，回读沿
  比命令沿再多延迟一拍。Python 参考模型用显式延迟流水线（`fb_delay=2`
  默认 / `=1` 显式回读）逐拍复刻，与 RTL 零差异。
- **故障记录字段**：侧别 `fault_side`、方向 `fault_dir`、类别
  `fault_kind`（MISSING/EXTRA）、拍号 `fault_beat`（MISSING 记命令拍，
  EXTRA 记多出的回读拍）。

## 4c. 联锁实测（`tests/test_interlock.py`，全部 PASS）

| 场景 | 实测结果 |
|---|---|
| 默认健康回声 / 显式健康回读 | 无故障，门极逐拍==命令，三套参考模型零差异 |
| 回读整体迟到 1、2 拍 | 仍在配对窗内，无故障 |
| 回读整体迟到 3 拍 | 首沿出窗判 `extra_readback`，检出后下一拍锁存 |
| 高侧断线（回读恒低） | `missing_readback`/high/rise，记录命令拍，锁存后双路恒低 |
| 低侧断线 | `missing_readback`/low/rise，次拍锁存 |
| 无命令的多出回读脉冲 | `extra_readback`，记录多出的回读拍，次拍锁存 |
| 两侧同时断线 | 仅锁存首个故障（高侧），锁存只翻转一次 |
| 同步复位 | 复位拍故障/待配对/队列全清零、门极全关、回读为低；释放后重新监视 |
| 入参校验 | 长度不符、单路回读、非 0/1、首拍或复位拍回读为高均返回 400 |

## 5. 验证方式与覆盖

- `scripts/run_iverilog.sh`：10 组随仓样例全部 `SIM OK`，测试台内置
  直通/锁定出管/死区/tick 序列自检，任一失败 `vvp` 非零退出。CSV 波形落
  `sim/out/*.csv`。
- `tests/test_scenarios.py`：9 组端到端场景，全部 `ALL SCENARIO TESTS PASSED`；
  每组都断言 RTL 与 Python 参考模型（`api/refmodel.py` 的 HbPwmModel）
  **逐拍零差异**（tick/n_active/n_shadow/state/side/offcnt/lock），并额外
  比对联锁前原始命令 cmd_hi/cmd_lo。
- `tests/test_interlock.py`：10 组联锁场景，全部
  `ALL INTERLOCK TESTS PASSED`，每组断言 GateInterlockModel 与 RTL 的
  gh/gl/故障/侧别/方向/类别/拍号/待配对计数**逐拍零差异**。
- FastAPI 经 HTTP 实测 `/health`、`/simulate`（含默认回声与显式回读、断线/
  多出故障、400 校验）、`/synthesize`(POST)、`/docs`(200)、
  `/openapi.json`(200)，并验证 N 越界、反向区间、beat 越界、回读非法均返回
  4xx 校验错误。

## 6. 待完成 / 待确认项

1. **过流期载波冻结 vs 自由运行**：当前为冻结（见第 1 节）。若台架要求自由
   走动，改 `oc` 分支放开 tick 更新并同步改参考模型与测试，工作量小。
2. **Docker Compose 未在本机实跑**：本环境无 docker 二进制，仅校验了
   compose YAML 语法与 Dockerfile；本机改用用户态 oss-cad-suite 实跑了全部
   仿真/综合/HTTP 用例，镜像内 `apt install iverilog yosys` 的实际构建仍建议
   在有 Docker 的机器上 `docker compose up --build` 验证。
3. **死区拍数参数化**：`DEAD_TICKS` 当前为模块内 localparam=2，如需运行时
   可配，可提为 parameter/输入端口。
4. **写 N 冲突策略**：同一拍多个写请求以后端列表最后一条为准，未做额外仲裁。
5. 测试台 plusarg 受 Icarus“单转换符”限制，采用固定编号名（`oc0=`/`nw0=`…
   最多 32 段区间、32 条写 N）；回读表走 `+fbfile` 文件、规模上限
   `MAX_BEATS=4096`；更大规模用例需扩展编号表/上限。
6. **配对队列深度**：每侧 `QUEUE_DEPTH=4`。任意拍每侧最多 1 个边沿、配对窗
   仅 2 拍，稳态在窗内至多 3 个待配对边沿，4 深留有裕量且不可达满。
