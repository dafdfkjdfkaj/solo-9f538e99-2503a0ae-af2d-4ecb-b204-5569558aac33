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


#==============================================================================
# 门极回读联锁参考模型（与 rtl/gate_interlock.v 逐拍对应）
# 联锁内部仅用 0/1 标识侧别与方向，另起 IL_ 前缀，避免改写上方 PWM 的
# SIDE_HI/SIDE_LO（=1/2）常量。
#==============================================================================
IL_SIDE_HI, IL_SIDE_LO = 1, 0
IL_RISE, IL_FALL = 1, 0
IL_KIND_MISSING, IL_KIND_EXTRA = 0, 1
MAX_LATENCY = 2          # 回读允许同拍或迟到 1~2 拍（delay 0/1/2）
QUEUE_DEPTH = 4


@dataclass
class InterlockBeat:
    beat: int
    cmd_hi: int
    cmd_lo: int
    fb_hi: int
    fb_lo: int
    gh: int
    gl: int
    il_fault: int
    il_pend: int
    il_side: int
    il_dir: int
    il_kind: int
    il_beat: int
    pend_hi: int
    pend_lo: int


class GateInterlockModel:
    """镜像 gate_interlock.v：同序配对、delay 0..2 合法、次拍锁存。

    采样时序（经独立 probe 验证）。联锁与 hb_pwm 在同一时钟沿触发，联锁在
    beat b 的沿采样到的命令是 hb_pwm 的沿前输出（=记录拍 b-1 的门极），故
    命令边沿检测作用在“延迟一拍”的命令流上：csv k-1->k 的命令跳变在记录拍
    k+1 才被联锁识别。

    回读有两种驱动，延迟拍数不同：
      * 显式回读（fb_delay=1）：回读电平由测试台在沿前直接驱动，联锁本拍沿
        采样到 csv b-1 的回读，回读沿在 csv 跳变后一拍识别；
      * 默认健康链路（fb_delay=2）：回读是门极再经一级寄存器的回声，联锁
        采样到的是 csv b-2 的回读，回读沿比命令沿再多延迟一拍。
    门极输出 gh/gl 是命令与故障标志的组合门控，不延迟，无故障时逐拍等于
    当前命令。两级（默认）或一级（显式）延迟寄存器上电/同步复位后均为 0，
    beat0 自然不产生沿，无需特殊装弹分支；arm() 仅为接口对称保留。
    """

    def __init__(self, queue_depth: int = QUEUE_DEPTH,
                 fb_delay: int = 2) -> None:
        self.queue_depth = queue_depth
        # 健康链路回声使回读比命令多一级寄存器；显式回读与命令同为一级
        self.fb_delay = fb_delay
        self.reset()

    def reset(self) -> None:
        self.queues: dict[int, list[tuple[int, int]]] = {
            IL_SIDE_HI: [], IL_SIDE_LO: []}
        # 命令两级：base=csv b-2（沿前基线），prev=csv b-1（本拍采样）
        self.cmd_base = {IL_SIDE_HI: 0, IL_SIDE_LO: 0}
        self.cmd_prev = {IL_SIDE_HI: 0, IL_SIDE_LO: 0}
        # 回读两级；fb_delay=1 时只用 prev/base 一级语义（base 随 prev 走）
        self.fb_base = {IL_SIDE_HI: 0, IL_SIDE_LO: 0}
        self.fb_prev = {IL_SIDE_HI: 0, IL_SIDE_LO: 0}
        self.fault = 0
        self.pending = 0
        self.f_side = 0
        self.f_dir = 0
        self.f_kind = IL_KIND_MISSING
        self.f_beat = 0

    def arm(self, arm_beat: int, cmd_hi: int, cmd_lo: int,
            fb_hi: int, fb_lo: int, explicit: bool = False) -> None:
        """保留接口对称；延迟寄存器上电/复位已为 0，无需额外动作。"""
        return

    def step(self, beat: int, cmd_hi: int, cmd_lo: int,
             fb_hi: int, fb_lo: int, rst: int) -> InterlockBeat:
        """推一拍；rst 为该拍同步复位采样值。"""
        if rst:
            self.reset()
            return InterlockBeat(
                beat=beat, cmd_hi=cmd_hi, cmd_lo=cmd_lo,
                fb_hi=fb_hi, fb_lo=fb_lo, gh=0, gl=0,
                il_fault=0, il_pend=0, il_side=0, il_dir=0,
                il_kind=IL_KIND_MISSING, il_beat=0,
                pend_hi=0, pend_lo=0)

        cmd = {IL_SIDE_HI: cmd_hi, IL_SIDE_LO: cmd_lo}
        fb = {IL_SIDE_HI: fb_hi, IL_SIDE_LO: fb_lo}

        prev_pending = self.pending
        if self.fault or prev_pending:
            # 已锁存/已检出：冻结队列，下一拍完成锁存
            self.fault = 1
            self.pending = 0
        else:
            detect = False

            # 步骤 1：命令沿入队（prev=csv b-1 相对 base=csv b-2 跳变），
            # 拍号记识别拍 b
            for side in (IL_SIDE_HI, IL_SIDE_LO):
                if self.cmd_prev[side] != self.cmd_base[side]:
                    self.queues[side].append(
                        (IL_RISE if self.cmd_prev[side] else IL_FALL, beat))

            # 步骤 2：回读沿与队首配对。默认回声（fb_delay=2）沿在
            # prev!=base 时识别；显式回读（fb_delay=1）沿在当前 fb!=prev
            # 时识别（联锁直接采样沿前回读）。
            for side in (IL_SIDE_HI, IL_SIDE_LO):
                if self.fb_delay == 1:
                    fb_edge = fb[side] != self.fb_prev[side]
                    fb_level = fb[side]
                else:
                    fb_edge = self.fb_prev[side] != self.fb_base[side]
                    fb_level = self.fb_prev[side]
                if fb_edge and not detect:
                    direction = IL_RISE if fb_level else IL_FALL
                    q = self.queues[side]
                    if (not q or q[0][0] != direction
                            or (beat - q[0][1]) > MAX_LATENCY):
                        detect = True
                        self.pending = 1
                        self.f_side = side
                        self.f_dir = direction
                        self.f_kind = IL_KIND_EXTRA
                        self.f_beat = beat
                    else:
                        q.pop(0)

            # 步骤 3：队首超时（识别拍距今 >2）=> 回读缺失
            for side in (IL_SIDE_HI, IL_SIDE_LO):
                if not detect:
                    q = self.queues[side]
                    if q and (beat - q[0][1]) > MAX_LATENCY:
                        direction, cmd_beat = q.pop(0)
                        detect = True
                        self.pending = 1
                        self.f_side = side
                        self.f_dir = direction
                        self.f_kind = IL_KIND_MISSING
                        self.f_beat = cmd_beat

        # 延迟流水线推进
        for side in (IL_SIDE_HI, IL_SIDE_LO):
            self.cmd_base[side] = self.cmd_prev[side]
            self.cmd_prev[side] = cmd[side]
            self.fb_base[side] = self.fb_prev[side]
            self.fb_prev[side] = fb[side]

        # 门极输出为组合门控，逐拍等于当前命令（不随边沿检测延迟）
        gate_block = self.fault | self.pending
        return InterlockBeat(
            beat=beat, cmd_hi=cmd_hi, cmd_lo=cmd_lo,
            fb_hi=fb_hi, fb_lo=fb_lo,
            gh=cmd_hi & ~gate_block, gl=cmd_lo & ~gate_block,
            il_fault=self.fault, il_pend=self.pending,
            il_side=self.f_side, il_dir=self.f_dir,
            il_kind=self.f_kind, il_beat=self.f_beat,
            pend_hi=len(self.queues[IL_SIDE_HI]),
            pend_lo=len(self.queues[IL_SIDE_LO]))
