//==============================================================================
// hb_pwm_safe.v -- 半桥 PWM + 门极回读联锁顶层（单时钟、可综合）
//
// hb_pwm 产出的原始门极命令 cmd_hi/cmd_lo 送入 gate_interlock，与驱动板
// 两路回读 fb_hi/fb_lo 逐拍核对；联锁输出 gh/gl 即试验台最终门极命令。
// 回读缺失/多出故障锁存后 gh/gl 恒低，直到同步复位 rst。
//
// beat 为全局拍编号输入（测试台/上层按 16*cycle+tick 驱动），仅用于联锁
// 故障记录定位；综合后是普通数据通路，不产生锁存器。
//==============================================================================
`timescale 1ns/1ps
`default_nettype none

module hb_pwm_safe #(
    parameter integer N_WIDTH    = 5,
    parameter integer TICKS_LOG2 = 4,
    parameter integer BEAT_WIDTH = 16,
    parameter integer IL_QUEUE   = 4
) (
    input  wire              clk,
    input  wire              rst,
    input  wire              oc,
    input  wire              n_we,
    input  wire [N_WIDTH-1:0] n_data,
    input  wire [BEAT_WIDTH-1:0] beat,
    input  wire              fb_hi,
    input  wire              fb_lo,

    output wire              gh,
    output wire              gl,
    output wire              cmd_hi,             // 观测：联锁前高侧命令
    output wire              cmd_lo,             // 观测：联锁前低侧命令
    output wire [TICKS_LOG2-1:0] tick,
    output wire [N_WIDTH-1:0] n_active,
    output wire [N_WIDTH-1:0] n_shadow,
    output wire [1:0]         fsm_state,
    output wire [1:0]         side_obs,
    output wire [1:0]         off_cnt_obs,
    output wire               lock_obs,
    output wire [31:0]        cycle_cnt,

    output wire               il_fault,
    output wire               il_fault_pending,
    output wire               il_fault_side,
    output wire               il_fault_dir,
    output wire               il_fault_kind,
    output wire [BEAT_WIDTH-1:0] il_fault_beat,
    output wire [$clog2(IL_QUEUE+1)-1:0] il_pending_hi,
    output wire [$clog2(IL_QUEUE+1)-1:0] il_pending_lo
);

    wire w_cmd_hi, w_cmd_lo;

    hb_pwm #(
        .N_WIDTH(N_WIDTH),
        .TICKS_LOG2(TICKS_LOG2)
    ) u_pwm (
        .clk        (clk),
        .rst        (rst),
        .oc         (oc),
        .n_we       (n_we),
        .n_data     (n_data),
        .gh         (w_cmd_hi),
        .gl         (w_cmd_lo),
        .tick       (tick),
        .n_active   (n_active),
        .n_shadow   (n_shadow),
        .fsm_state  (fsm_state),
        .side_obs   (side_obs),
        .off_cnt_obs(off_cnt_obs),
        .lock_obs   (lock_obs),
        .cycle_cnt  (cycle_cnt)
    );

    gate_interlock #(
        .BEAT_WIDTH(BEAT_WIDTH),
        .QUEUE_DEPTH(IL_QUEUE)
    ) u_il (
        .clk           (clk),
        .rst           (rst),
        .beat          (beat),
        .cmd_hi        (w_cmd_hi),
        .cmd_lo        (w_cmd_lo),
        .fb_hi         (fb_hi),
        .fb_lo         (fb_lo),
        .gh            (gh),
        .gl            (gl),
        .fault         (il_fault),
        .fault_pending (il_fault_pending),
        .fault_side    (il_fault_side),
        .fault_dir     (il_fault_dir),
        .fault_kind    (il_fault_kind),
        .fault_beat    (il_fault_beat),
        .pending_hi    (il_pending_hi),
        .pending_lo    (il_pending_lo)
    );

    assign cmd_hi = w_cmd_hi;
    assign cmd_lo = w_cmd_lo;

endmodule

`default_nettype wire
