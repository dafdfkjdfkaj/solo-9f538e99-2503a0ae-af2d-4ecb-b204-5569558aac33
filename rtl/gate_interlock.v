//==============================================================================
// gate_interlock.v -- 半桥门极回读联锁（单时钟、可综合、无锁存器）
//
// 职责：
//   对上接 hb_pwm 的两路原始门极命令 cmd_hi/cmd_lo，对下采样驱动板两路
//   门极回读 fb_hi/fb_lo。同侧、同方向的命令边沿与回读边沿按 FIFO 次序
//   逐一配对：回读允许与命令同拍，或迟到 1~2 拍（delay 0/1/2 合法）。
//
// 故障判定（均在时钟沿组合判定，次沿锁存，保证“可判定后下一拍锁存”）：
//   1. 回读缺失 MISSING：队首命令边沿在 beat-cmd_beat > 2 时仍未配对，
//      即 delay=3 的首拍判定缺失，记录该命令的侧别/方向/命令拍；
//   2. 回读多出 EXTRA：回读边沿到达时，同侧队列为空、方向与队首不一致，
//      或已超过 2 拍配对窗（迟到 3 拍及以上），记录该回读的侧别/方向/
//      回读拍。
//   同一拍内先处理回读到达、再做超时清理，故“命令后第 3 拍才到的回读”
//   记为 EXTRA（窗已关，该边沿无法再配对）；若该拍无回读则记 MISSING。
//   每拍只锁存该拍检出的首个故障。
//
// 锁存后行为：
//   fault_latched 置位后两路门极输出 gh/gl 恒为 0（组合门控，锁存当拍即
//   生效），配对队列冻结，直到同步复位 rst；rst 清除故障记录与全部待配对
//   边沿，并把命令/回读基线电平清 0（复位拍回读必须为低，由测试台/API
//   一并约束）。
//
// 无锁存器约定：
//   全部状态在同一个 posedge clk 时序块内赋值，块首先给每个寄存器默认
//   （保持/清零），再按分支覆盖；队列用“临时数组计算后整体回写”。
//==============================================================================
`timescale 1ns/1ps
`default_nettype none

module gate_interlock #(
    parameter integer BEAT_WIDTH  = 16,             // 全局拍编号位宽
    parameter integer QUEUE_DEPTH = 4               // 每侧待配对队列深度
) (
    input  wire                    clk,
    input  wire                    rst,             // 同步复位，高有效
    input  wire [BEAT_WIDTH-1:0]   beat,            // 全局拍编号（测试台驱动）
    input  wire                    cmd_hi,          // 高侧原始门极命令
    input  wire                    cmd_lo,          // 低侧原始门极命令
    input  wire                    fb_hi,           // 高侧门极回读
    input  wire                    fb_lo,           // 低侧门极回读

    output wire                    gh,              // 联锁后高侧门极
    output wire                    gl,              // 联锁后低侧门极
    output reg                     fault,           // 1=故障已锁存（保持到 rst）
    output reg                     fault_pending,   // 1=本拍检出、待下一拍锁存
    output reg                     fault_side,      // 1=高侧 0=低侧
    output reg                     fault_dir,       // 1=上升沿 0=下降沿
    output reg                     fault_kind,      // 1=多出回读 0=回读缺失
    output reg [BEAT_WIDTH-1:0]    fault_beat,      // 命令拍（缺失）或回读拍（多出）
    output wire [$clog2(QUEUE_DEPTH+1)-1:0] pending_hi,  // 高侧待配对边沿数
    output wire [$clog2(QUEUE_DEPTH+1)-1:0] pending_lo   // 低侧待配对边沿数
);

    localparam [0:0] SIDE_HI = 1'b1;
    localparam [0:0] SIDE_LO = 1'b0;
    localparam [0:0] DIR_RISE = 1'b1;
    localparam [0:0] DIR_FALL = 1'b0;
    localparam [0:0] KIND_MISSING = 1'b0;
    localparam [0:0] KIND_EXTRA   = 1'b1;

    // ---- 上一拍采样电平（边沿检测基线，复位清 0）----
    reg cmd_hi_d, cmd_lo_d, fb_hi_d, fb_lo_d;

    // ---- 每侧一条 FIFO：有效位/方向/产生拍 ----
    reg                    q_v   [0:1][0:QUEUE_DEPTH-1];
    reg                    q_dir [0:1][0:QUEUE_DEPTH-1];
    reg [BEAT_WIDTH-1:0]   q_beat[0:1][0:QUEUE_DEPTH-1];

    // ---- 组合边沿（相对上一拍采样值）----
    wire cmd_hi_rise = cmd_hi & ~cmd_hi_d;
    wire cmd_hi_fall = ~cmd_hi & cmd_hi_d;
    wire cmd_lo_rise = cmd_lo & ~cmd_lo_d;
    wire cmd_lo_fall = ~cmd_lo & cmd_lo_d;
    wire fb_hi_rise  = fb_hi  & ~fb_hi_d;
    wire fb_hi_fall  = ~fb_hi & fb_hi_d;
    wire fb_lo_rise  = fb_lo  & ~fb_lo_d;
    wire fb_lo_fall  = ~fb_lo & fb_lo_d;

    // 门控：故障检出当拍（pending）即切断，锁存后持续切断，直到复位
    wire fault_act = fault | fault_pending;
    assign gh = cmd_hi & ~fault_act;
    assign gl = cmd_lo & ~fault_act;

    // ---- 队列观测计数（组合；@* 对数组整体敏感的告警为良性，行为正确）----
    reg [$clog2(QUEUE_DEPTH+1)-1:0] cnt_hi, cnt_lo;
    integer k;
    always @(*) begin
        cnt_hi = 0;
        cnt_lo = 0;
        for (k = 0; k < QUEUE_DEPTH; k = k + 1) begin
            if (q_v[1][k]) cnt_hi = cnt_hi + 1'b1;
            if (q_v[0][k]) cnt_lo = cnt_lo + 1'b1;
        end
    end
    assign pending_hi = cnt_hi;
    assign pending_lo = cnt_lo;

    // ---- 时序块用临时副本（阻塞计算 -> 整体非阻塞回写，杜绝隐式保持）----
    reg                    t_v   [0:1][0:QUEUE_DEPTH-1];
    reg                    t_dir [0:1][0:QUEUE_DEPTH-1];
    reg [BEAT_WIDTH-1:0]   t_beat[0:1][0:QUEUE_DEPTH-1];

    integer s, j, head, slot;
    reg detect;          // 本拍是否已检出首个故障
    reg fb_edge, fb_dir_v;
    reg cmd_edge, cmd_dir_v;

    always @(posedge clk) begin
        // ===== 默认值：所有寄存器先显式给值，后面按分支覆盖 =====
        fault         <= fault;
        fault_pending <= 1'b0;
        fault_side    <= fault_side;
        fault_dir     <= fault_dir;
        fault_kind    <= fault_kind;
        fault_beat    <= fault_beat;
        cmd_hi_d <= cmd_hi;
        cmd_lo_d <= cmd_lo;
        fb_hi_d  <= fb_hi;
        fb_lo_d  <= fb_lo;
        for (s = 0; s < 2; s = s + 1)
            for (j = 0; j < QUEUE_DEPTH; j = j + 1) begin
                q_v[s][j]    <= q_v[s][j];
                q_dir[s][j]  <= q_dir[s][j];
                q_beat[s][j] <= q_beat[s][j];
            end

        if (rst) begin
            //==============================================================
            // 同步复位：故障、待配对边沿、边沿基线全部清零
            //==============================================================
            fault         <= 1'b0;
            fault_pending <= 1'b0;
            fault_side    <= 1'b0;
            fault_dir     <= 1'b0;
            fault_kind    <= KIND_MISSING;
            fault_beat    <= {BEAT_WIDTH{1'b0}};
            cmd_hi_d <= 1'b0;
            cmd_lo_d <= 1'b0;
            fb_hi_d  <= 1'b0;
            fb_lo_d  <= 1'b0;
            for (s = 0; s < 2; s = s + 1)
                for (j = 0; j < QUEUE_DEPTH; j = j + 1) begin
                    q_v[s][j]    <= 1'b0;
                    q_dir[s][j]  <= 1'b0;
                    q_beat[s][j] <= {BEAT_WIDTH{1'b0}};
                end
        end else if (fault || fault_pending) begin
            //==============================================================
            // 已锁存/已检出：队列与记录冻结，门极由组合门控强制为低
            //==============================================================
            fault         <= 1'b1;
            fault_pending <= 1'b0;
        end else begin
            //==============================================================
            // 正常监视：复制队列到临时数组，本拍所有改动在副本上完成
            //==============================================================
            for (s = 0; s < 2; s = s + 1)
                for (j = 0; j < QUEUE_DEPTH; j = j + 1) begin
                    t_v[s][j]    = q_v[s][j];
                    t_dir[s][j]  = q_dir[s][j];
                    t_beat[s][j] = q_beat[s][j];
                end
            detect = 1'b0;

            //----------------------------------------------------------
            // 步骤 1：命令边沿入队（先于同拍回读处理，delay=0 可配对）
            //----------------------------------------------------------
            for (s = 0; s < 2; s = s + 1) begin
                cmd_edge = (s == 1) ? (cmd_hi_rise | cmd_hi_fall)
                                    : (cmd_lo_rise | cmd_lo_fall);
                cmd_dir_v = (s == 1) ? (cmd_hi_rise ? DIR_RISE : DIR_FALL)
                                     : (cmd_lo_rise ? DIR_RISE : DIR_FALL);
                if (cmd_edge) begin
                    slot = -1;
                    for (j = 0; j < QUEUE_DEPTH; j = j + 1)
                        if (!t_v[s][j] && slot == -1)
                            slot = j;
                    if (slot != -1) begin
                        t_v[s][slot]    = 1'b1;
                        t_dir[s][slot]  = cmd_dir_v;
                        t_beat[s][slot] = beat;
                    end
                    // 队列满不可达：每侧任意拍最多 1 个边沿，窗内 <=3 个
                end
            end

            //----------------------------------------------------------
            // 步骤 2：回读边沿与队首按序配对；不合法即多出回读故障
            //----------------------------------------------------------
            for (s = 0; s < 2; s = s + 1) begin
                fb_edge = (s == 1) ? (fb_hi_rise | fb_hi_fall)
                                   : (fb_lo_rise | fb_lo_fall);
                fb_dir_v = (s == 1) ? (fb_hi_rise ? DIR_RISE : DIR_FALL)
                                    : (fb_lo_rise ? DIR_RISE : DIR_FALL);
                if (fb_edge && !detect) begin
                    head = -1;
                    for (j = 0; j < QUEUE_DEPTH; j = j + 1)
                        if (t_v[s][j] && head == -1)
                            head = j;
                    if (head == -1
                            || t_dir[s][head] != fb_dir_v
                            || (beat - t_beat[s][head]) > 2) begin
                        // 无待配对命令 / 方向不符 / 超出 2 拍配对窗
                        detect        = 1'b1;
                        fault_pending <= 1'b1;
                        fault_side    <= s;
                        fault_dir     <= fb_dir_v;
                        fault_kind    <= KIND_EXTRA;
                        fault_beat    <= beat;
                    end else begin
                        // 合法配对（delay 0/1/2）：队首出队，其余前移。
                        // 用常量边界循环 + 下标条件，保证可综合（Yosys 不支持
                        // 过程 for 的变量起止边界）。
                        for (j = 0; j < QUEUE_DEPTH - 1; j = j + 1) begin
                            if (j >= head) begin
                                t_v[s][j]    = t_v[s][j+1];
                                t_dir[s][j]  = t_dir[s][j+1];
                                t_beat[s][j] = t_beat[s][j+1];
                            end
                        end
                        t_v[s][QUEUE_DEPTH-1]    = 1'b0;
                        t_dir[s][QUEUE_DEPTH-1]  = 1'b0;
                        t_beat[s][QUEUE_DEPTH-1] = {BEAT_WIDTH{1'b0}};
                    end
                end
            end

            //----------------------------------------------------------
            // 步骤 3：超时清理——队首命令超过配对窗仍未回读 => 缺失
            //----------------------------------------------------------
            for (s = 0; s < 2; s = s + 1) begin
                if (!detect) begin
                    head = -1;
                    for (j = 0; j < QUEUE_DEPTH; j = j + 1)
                        if (t_v[s][j] && head == -1)
                            head = j;
                    if (head != -1 && (beat - t_beat[s][head]) > 2) begin
                        detect        = 1'b1;
                        fault_pending <= 1'b1;
                        fault_side    <= s;
                        fault_dir     <= t_dir[s][head];
                        fault_kind    <= KIND_MISSING;
                        fault_beat    <= t_beat[s][head];
                        for (j = 0; j < QUEUE_DEPTH - 1; j = j + 1) begin
                            if (j >= head) begin
                                t_v[s][j]    = t_v[s][j+1];
                                t_dir[s][j]  = t_dir[s][j+1];
                                t_beat[s][j] = t_beat[s][j+1];
                            end
                        end
                        t_v[s][QUEUE_DEPTH-1]    = 1'b0;
                        t_dir[s][QUEUE_DEPTH-1]  = 1'b0;
                        t_beat[s][QUEUE_DEPTH-1] = {BEAT_WIDTH{1'b0}};
                    end
                end
            end

            //----------------------------------------------------------
            // 临时队列整体回写（故障已检出时下一拍即冻结，回写无害）
            //----------------------------------------------------------
            for (s = 0; s < 2; s = s + 1)
                for (j = 0; j < QUEUE_DEPTH; j = j + 1) begin
                    q_v[s][j]    <= t_v[s][j];
                    q_dir[s][j]  <= t_dir[s][j];
                    q_beat[s][j] <= t_beat[s][j];
                end
        end
    end

endmodule

`default_nettype wire
