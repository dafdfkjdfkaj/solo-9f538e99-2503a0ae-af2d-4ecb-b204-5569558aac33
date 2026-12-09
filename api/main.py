"""降压电源试验台半桥 PWM + 门极回读联锁 仿真/综合服务。

接口：
  GET  /health                 健康检查与工具链探测
  POST /simulate               跑 Icarus Verilog 仿真，回逐拍门极命令、
                               两路回读与联锁状态（缺失/多出/锁存）
  POST /synthesize             跑 Yosys 综合 hb_pwm_safe 并确认无锁存器

/simulate 请求里用全局拍编号（每周期 16 拍，beat = 16*cycle + tick）描述
“哪拍改 N”（n_writes）、“过流从哪拍到哪拍”（oc_intervals，闭区间）、
同步复位区间（rst_intervals），以及可选的两路逐拍回读电平 fb_hi/fb_lo；
不传回读时由测试台用门极延迟一拍的健康链路回声驱动，兼容旧请求。
"""
from __future__ import annotations

import os

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator

from .sim_runner import run_simulation, SimError, _tool
from .synth_runner import run_synth, SynthError

app = FastAPI(
    title="Half-Bridge PWM Testbench API",
    version="1.0.0",
    description="半桥 PWM 单时钟控制器：Icarus 仿真 + Yosys 综合检查",
)


class NWrite(BaseModel):
    beat: int = Field(..., description="全局拍编号（16*cycle+tick），沿上写入")
    value: int = Field(..., ge=0, le=16, description="新的 N，0..16")


class Interval(BaseModel):
    start: int = Field(..., ge=0, description="区间起始全局拍（闭区间）")
    end: int = Field(..., ge=0, description="区间结束全局拍（闭区间）")

    @field_validator("end")
    @classmethod
    def _order(cls, v, info):
        s = info.data.get("start")
        if s is not None and v < s:
            raise ValueError("end 必须 >= start")
        return v


class SimRequest(BaseModel):
    cycles: int = Field(6, ge=1, le=256, description="仿真周期数（16 拍/周期）")
    init_n: int = Field(8, ge=0, le=16, description="初始 N")
    n_writes: list[NWrite] = Field(default_factory=list)
    oc_intervals: list[Interval] = Field(default_factory=list)
    rst_intervals: list[Interval] = Field(default_factory=list)
    fb_hi: list[int] | None = Field(
        default=None,
        description="高侧门极逐拍回读电平（0/1，长度=16*cycles）；"
                    "缺省走同拍跟随命令的健康链路回读")
    fb_lo: list[int] | None = Field(
        default=None,
        description="低侧门极逐拍回读电平（0/1，长度=16*cycles）；"
                    "缺省走同拍跟随命令的健康链路回读")


@app.get("/health")
def health() -> dict:
    resolved = {t: _tool(t) for t in ("iverilog", "vvp", "yosys")}
    return {
        "status": "ok",
        "tools": resolved,
        "tools_present": {t: os.path.exists(p) for t, p in resolved.items()},
    }


@app.post("/simulate")
def simulate(req: SimRequest) -> dict:
    try:
        return run_simulation(req.model_dump())
    except SimError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/synthesize")
def synthesize() -> dict:
    try:
        return run_synth()
    except SynthError as e:
        raise HTTPException(status_code=500, detail=str(e))
