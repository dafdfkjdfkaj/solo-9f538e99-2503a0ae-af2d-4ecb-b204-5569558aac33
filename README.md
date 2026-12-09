# 半桥 PWM 单时钟控制器 —— 降压电源试验台

固定节拍采样的半桥 PWM 控制器（可综合 Verilog，单时钟域），配套 Icarus
Verilog 仿真、Yosys 综合检查与 FastAPI 服务（Docker Compose 启动）。

## 1. 功能规格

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

## 2. 目录结构

```
rtl/hb_pwm.v            控制器 RTL（单一时序 always，无锁存器）
tb/tb_hb_pwm.v          plusarg 驱动、带自检的 Icarus 测试台
api/refmodel.py         与 RTL 逐拍对应的 Python 参考模型
api/sim_runner.py       iverilog/vvp 执行、CSV 解析、恢复/相位分析
api/synth_runner.py     Yosys 综合 + 锁存器检查
api/main.py             FastAPI：/health /simulate /synthesize，/docs 为 Swagger
scripts/run_iverilog.sh 随仓 10 组样例
scripts/run_yosys.sh    综合脚本
tests/test_scenarios.py 端到端 Python 自测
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
- `rst_intervals[]`：同步复位区间（可选）。

回包关键字段：

- `gates[]` / `beats[]`：**逐拍门极状态**（gh/gl、tick、锁定标志、内部观测）；
- `cycle_starts`：**周期起点**（所有 tick=0 的全局拍）；
- `n_changes[]`：写入拍、写入时 tick、实际生效拍；
- `oc_events[]`：解除拍 `clear_beat`、恢复拍 `resume_beat`、
  **解除到首次开通的拍数 `wait_beats`**、恢复相位是否 tick0、恢复所用 N；
- `checks`：直通拍、锁定违规拍、实测死区间隔、最小死区、总体结论；
- `refmodel_mismatches`：RTL 与 Python 参考模型逐拍比对差异（应为空）。

## 5. 随仓样例与自测

```bash
scripts/run_iverilog.sh          # Icarus 跑 10 组样例，CSV 落 sim/out/
python3 -m tests.test_scenarios  # 端到端断言（窄脉冲/过流恢复等）
scripts/run_yosys.sh             # 综合并 grep 网表锁存器原语
# 或经 API：
curl -s localhost:8000/synthesize | python3 -m json.tool
```

样例覆盖：基线 N=8、周期内/边界改 N、窄脉冲 N=1/N=2、N=0/N=16、
过流恢复（含边界解除、过流中多次写 N）、同步复位。

## 6. 实测记录与待办

见 `NOTES.md`（实现说明、实测结果、待完成项随交付更新）。
