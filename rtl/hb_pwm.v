//==============================================================================
// hb_pwm.v -- 降压电源试验台半桥 PWM 单时钟控制器（可综合）
//
// 节拍规则：
//   每周期 16 拍（tick 0..15）。tick < N 的拍为高侧导通窗口，其余为低侧窗口。
//   N 可写 0..16；周期内写入只更新影子寄存器 n_shadow，在周期末沿
//   （tick==15 的时钟沿）装入 n_active，下一完整周期起生效。
//
// 死区规则：
//   高/低侧切换时，两管全关至少 DEAD_TICKS=2 拍；死区计满后按“当拍”窗口
//   开管，若窗口已翻过，错过的导通脉冲不补发（窄脉冲自然吞掉）。
//
// 保护规则：
//   同步复位 rst，或采样到过流 oc 时，立即关断两管并进入锁定；锁定期间
//   载波 tick 冻结（相位不跑动）、仍可写 N；oc 解除后从冻结点继续走到
//   下一个周期边界（tick 0），用最新 n_active 从完整周期恢复，恢复首拍即
//   按窗口出管（锁定期间两管始终全关，无需再插死区）。复位则把 tick 归零。
//
// 所有寄存器均在同一个时序 always 块、每个分支完整赋值 -> 不产生锁存器。
//==============================================================================
`timescale 1ns/1ps
`default_nettype none

module hb_pwm #(
    parameter integer N_WIDTH    = 5,              // 0..16 需 5 bit
    parameter integer TICKS_LOG2 = 4               // 16 拍/周期
) (
    input  wire              clk,
    input  wire              rst,                  // 同步复位，高有效
    input  wire              oc,                   // 过流采样，高有效
    input  wire              n_we,                 // N 写使能（时钟沿采样）
    input  wire [N_WIDTH-1:0] n_data,              // N 写入值 0..16

    output reg               gh,                   // 高侧门极
    output reg               gl,                   // 低侧门极
    output reg [TICKS_LOG2-1:0] tick,              // 载波相位 0..15
    output reg [N_WIDTH-1:0] n_active,             // 当前周期实际使用的 N
    output reg [N_WIDTH-1:0] n_shadow,             // 最近写入、待生效的 N
    output reg [1:0]         fsm_state,            // 观测：状态机编码
    output reg [1:0]         side_obs,             // 观测：当前导通侧
    output reg [1:0]         off_cnt_obs,          // 观测：全关拍计数
    output reg               lock_obs,             // 观测：1=锁定/等待恢复
    output reg [31:0]        cycle_cnt             // 观测：已完成周期数
);

    localparam [1:0] S_RUN  = 2'b00;               // 正常出管
    localparam [1:0] S_LOCK = 2'b01;               // 过流/复位锁定，全关
    localparam [1:0] S_WAIT = 2'b10;               // 解除后等周期边界，全关

    localparam [1:0] SIDE_NONE = 2'b00;            // 无导通管
    localparam [1:0] SIDE_HI   = 2'b01;
    localparam [1:0] SIDE_LO   = 2'b10;

    localparam [1:0] DEAD_TICKS = 2'd2;            // 最小全关拍数

    reg [1:0] state;
    reg [1:0] side;
    reg [1:0] off_cnt;
    reg       window;                              // 当拍高侧窗口

    always @(*) begin
        window = (tick < n_active);
    end

    always @(posedge clk) begin
        // ---- 默认值：保持/清零类先给全，后面按分支覆盖，杜绝锁存器 ----
        gh        <= 1'b0;
        gl        <= 1'b0;
        off_cnt   <= off_cnt;
        side      <= side;
        state     <= state;
        tick      <= tick;
        n_shadow  <= n_shadow;
        n_active  <= n_active;
        cycle_cnt <= cycle_cnt;

        // N 任何状态下均可写；与周期末沿同拍写入时直接取新值
        if (n_we)
            n_shadow <= n_data;

        if (rst) begin
            //==============================================================
            // 同步复位：两管全关，载波归零，从头等一个完整周期
            //==============================================================
            gh        <= 1'b0;
            gl        <= 1'b0;
            state     <= S_LOCK;
            side      <= SIDE_NONE;
            off_cnt   <= 2'd0;
            tick      <= {TICKS_LOG2{1'b0}};
            n_shadow  <= {N_WIDTH{1'b0}};
            n_active  <= {N_WIDTH{1'b0}};
            cycle_cnt <= 32'd0;
        end else if (oc) begin
            //==============================================================
            // 过流：当拍立即全关并锁定；tick 冻结（本分支不更新载波），N 仍可写
            //==============================================================
            gh      <= 1'b0;
            gl      <= 1'b0;
            state   <= S_LOCK;
            side    <= SIDE_NONE;
            off_cnt <= 2'd0;
            // tick / n_active / n_shadow / cycle_cnt 保持
        end else begin
            // ---- 载波与周期计数（仅在未锁定/未复位时推进；LOCK 期冻结）----
            if (tick == {TICKS_LOG2{1'b1}}) begin  // tick == 15
                tick      <= {TICKS_LOG2{1'b0}};
                cycle_cnt <= cycle_cnt + 32'd1;
                // 周期末沿装入最新 N（同拍写入优先）
                n_active  <= n_we ? n_data : n_shadow;
            end else begin
                tick <= tick + 1'b1;
            end

            case (state)
            //--------------------------------------------------------------
            // 锁定拍（oc 刚解除的第一个沿也落在这里）：转等待边界
            //--------------------------------------------------------------
            S_LOCK: begin
                state   <= S_WAIT;
                gh      <= 1'b0;
                gl      <= 1'b0;
                side    <= SIDE_NONE;
                off_cnt <= 2'd0;
            end

            //--------------------------------------------------------------
            // 等待恢复：全关直到 tick 15 沿，下一拍 tick 0 即完整周期
            // 锁定中两管一直全关，恢复首拍直接按窗口出管，不再加死区
            //--------------------------------------------------------------
            S_WAIT: begin
                gh <= 1'b0;
                gl <= 1'b0;
                if (tick == {TICKS_LOG2{1'b1}}) begin
                    state   <= S_RUN;
                    off_cnt <= 2'd0;
                    side    <= SIDE_NONE;
                    // 下一拍为 tick 0：N>0 高侧窗口，否则低侧窗口
                    if ((n_we ? n_data : n_shadow) != {N_WIDTH{1'b0}}) begin
                        gh   <= 1'b1;
                        side <= SIDE_HI;
                    end else begin
                        gl   <= 1'b1;
                        side <= SIDE_LO;
                    end
                end
            end

            //--------------------------------------------------------------
            // 正常运行：按当拍窗口出管，换向插 2 拍全关死区
            //--------------------------------------------------------------
            S_RUN: begin
                if (window) begin
                    // ---------- 当拍期望高侧 ----------
                    if (side == SIDE_HI) begin
                        gh <= 1'b1;                         // 高侧持续
                    end else if (side == SIDE_LO) begin
                        // 低->高换向：全关，死区计满才开高侧
                        if (off_cnt == DEAD_TICKS) begin
                            gh      <= 1'b1;
                            side    <= SIDE_HI;
                            off_cnt <= 2'd0;
                        end else begin
                            off_cnt <= off_cnt + 2'd1;     // 错过不补发
                        end
                    end else begin // SIDE_NONE
                        gh   <= 1'b1;
                        side <= SIDE_HI;
                    end
                end else begin
                    // ---------- 当拍期望低侧 ----------
                    if (side == SIDE_LO) begin
                        gl <= 1'b1;                         // 低侧持续
                    end else if (side == SIDE_HI) begin
                        // 高->低换向：全关，死区计满才开低侧
                        if (off_cnt == DEAD_TICKS) begin
                            gl      <= 1'b1;
                            side    <= SIDE_LO;
                            off_cnt <= 2'd0;
                        end else begin
                            off_cnt <= off_cnt + 2'd1;     // 错过不补发
                        end
                    end else begin // SIDE_NONE
                        gl   <= 1'b1;
                        side <= SIDE_LO;
                    end
                end
            end

            default: begin
                // 冗余安全态：等价锁定，避免任何隐式保持
                state   <= S_LOCK;
                gh      <= 1'b0;
                gl      <= 1'b0;
                side    <= SIDE_NONE;
                off_cnt <= 2'd0;
            end
            endcase
        end
    end

    // ---- 观测输出 ----
    always @(*) begin
        fsm_state  = state;
        side_obs   = side;
        off_cnt_obs = off_cnt;
        lock_obs   = (state != S_RUN);
    end

endmodule

`default_nettype wire
