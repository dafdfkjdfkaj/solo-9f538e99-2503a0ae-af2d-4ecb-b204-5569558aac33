"""hb_pwm 的 Python 逐拍参考模型。

与 rtl/hb_pwm.v 的状态机一一对应，后端仿真结束后用它对 Icarus 产出的
CSV 波形做逐拍比对（gh/gl/tick/n_active/n_shadow/state/lock/off_cnt）。
所有输入均为同步采样语义：激励作用在拍 b 的时钟沿，输出为该沿之后的值。
"""
from __future__ import annotations

from dataclasses import dataclass

TICKS = 16
DEAD_TICKS = 2

S_RUN, S_LOCK, S_WAIT = 0, 1, 2
SIDE_NONE, SIDE_HI, SIDE_LO = 0, 1, 2


@dataclass
class Beat:
    beat: int
    tick: int
    cycle: int
    gh: int
    gl: int
    oc: int
    rst: int
    nwe: int
    ndata: int
    n_active: int
    n_shadow: int
    state: int
    side: int
    offcnt: int
    lock: int


class HbPwmModel:
    """镜像 hb_pwm.v 的单时钟状态机。"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.gh = self.gl = 0
        self.tick = 0
        self.n_active = 0
        self.n_shadow = 0
        self.state = S_LOCK
        self.side = SIDE_NONE
        self.off_cnt = 0
        self.cycle_cnt = 0

    @property
    def lock(self) -> int:
        return int(self.state != S_RUN)

    def step(self, rst: int, oc: int, n_we: int, n_data: int) -> Beat:
        """推一拍，返回沿后的完整寄存器状态。"""
        beat_before = getattr(self, "_beat", -1) + 1
        self._beat = beat_before

        cur_tick = self.tick
        cur_active = self.n_active
        cur_shadow = self.n_shadow
        cur_cycle = self.cycle_cnt
        cur_state = self.state
        cur_side = self.side
        cur_off = self.off_cnt

        new_gh = new_gl = 0
        new_off = cur_off
        new_side = cur_side
        new_state = cur_state
        new_tick = cur_tick
        new_shadow = cur_shadow
        new_active = cur_active
        new_cycle = cur_cycle
        window = 1 if cur_tick < cur_active else 0

        if n_we:
            new_shadow = n_data

        if rst:
            # 同步复位
            new_gh = new_gl = 0
            new_state = S_LOCK
            new_side = SIDE_NONE
            new_off = 0
            new_tick = 0
            new_shadow = 0
            new_active = 0
            new_cycle = 0
        elif oc:
            # 过流：当拍全关锁定，tick 冻结（本分支不推进载波）
            new_gh = new_gl = 0
            new_state = S_LOCK
            new_side = SIDE_NONE
            new_off = 0
        else:
            # 载波 / 周期计数（LOCK 冻结时不会走到这里；WAIT/RUN 才推进）
            if cur_tick == TICKS - 1:
                new_tick = 0
                new_cycle = cur_cycle + 1
                new_active = n_data if n_we else cur_shadow
            else:
                new_tick = cur_tick + 1

            if cur_state == S_LOCK:
                new_state = S_WAIT
                new_gh = new_gl = 0
                new_side = SIDE_NONE
                new_off = 0

            elif cur_state == S_WAIT:
                new_gh = new_gl = 0
                if cur_tick == TICKS - 1:
                    new_state = S_RUN
                    new_off = 0
                    new_side = SIDE_NONE
                    eff = n_data if n_we else cur_shadow
                    if eff != 0:
                        new_gh, new_side = 1, SIDE_HI
                    else:
                        new_gl, new_side = 1, SIDE_LO

            elif cur_state == S_RUN:
                if window:
                    if cur_side == SIDE_HI:
                        new_gh = 1
                    elif cur_side == SIDE_LO:
                        if cur_off == DEAD_TICKS:
                            new_gh, new_side, new_off = 1, SIDE_HI, 0
                        else:
                            new_off = cur_off + 1
                    else:
                        new_gh, new_side = 1, SIDE_HI
                else:
                    if cur_side == SIDE_LO:
                        new_gl = 1
                    elif cur_side == SIDE_HI:
                        if cur_off == DEAD_TICKS:
                            new_gl, new_side, new_off = 1, SIDE_LO, 0
                        else:
                            new_off = cur_off + 1
                    else:
                        new_gl, new_side = 1, SIDE_LO
            else:
                new_state = S_LOCK
                new_side = SIDE_NONE
                new_off = 0

        self.gh, self.gl = new_gh, new_gl
        self.tick = new_tick
        self.n_active, self.n_shadow = new_active, new_shadow
        self.state, self.side, self.off_cnt = new_state, new_side, new_off
        self.cycle_cnt = new_cycle

        return Beat(
            beat=beat_before, tick=new_tick, cycle=new_cycle,
            gh=new_gh, gl=new_gl, oc=oc, rst=rst, nwe=n_we, ndata=n_data,
            n_active=new_active, n_shadow=new_shadow, state=new_state,
            side=new_side, offcnt=new_off, lock=int(new_state != S_RUN),
        )


def replay(stim: list[dict]) -> list[Beat]:
    """按激励列表 [{rst, oc, n_we, n_data}, ...] 跑出参考波形。"""
    m = HbPwmModel()
    return [m.step(s.get("rst", 0), s.get("oc", 0),
                   s.get("n_we", 0), s.get("n_data", 0)) for s in stim]
