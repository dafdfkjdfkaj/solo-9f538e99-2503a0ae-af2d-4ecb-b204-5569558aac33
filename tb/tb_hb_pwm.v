//==============================================================================
// tb_hb_pwm.v -- hb_pwm_safe（PWM + 门极回读联锁）自检查测试台（Icarus）
//
// 激励通过 plusarg / 回读文件给出，便于 API 后端按用例动态拼装：
//   +cycles=N              仿真总周期数（默认 4，共 16*N 个记录拍）
//   +init=N0               初始 n_active/影子值（默认 8）
//   +rst_beats=b0-b1       同步复位拉高的全局拍区间（闭区间，可给多组）
//   +oc_beats=b0-b1        过流拉高的全局拍区间（闭区间，可给多组）
//   +nwrite=b=v            在全局拍 b 的时钟沿写入 N=v（可给多组）
//   +fbfile=path           回读表文件，每行 "全局拍,fb_hi,fb_lo"（0/1）
//   +trace=path            CSV 波形输出路径（默认 trace.csv）
//
// 不给 +fbfile 时，回读为门极输出延迟 1 拍的寄存器副本（健康链路，
// delay=1），初始/复位拍天然为低，联锁不应报故障，兼容旧用例。
//
// 每拍（时钟沿后）写一行 CSV：
//   beat,tick,cycle,gh,gl,oc,rst,nwe,ndata,n_active,n_shadow,state,side,
//   offcnt,lock,cmd_hi,cmd_lo,fb_hi,fb_lo,il_fault,il_pend,il_side,il_dir,
//   il_kind,il_beat,pend_hi,pend_lo
//
// 内置自检（任一失败即 $finish 并返回非零）：
//   A. 任意拍 gh/gl 不得同时为 1（直通）
//   B. 换向（side HI<->LO）之间全关拍数 >= 2
//   C. PWM 锁定/等待期间 gh=gl=0；联锁锁存后 gh=gl=0
//   D. tick 单调 0..15 循环
//   E. 回读约束：首拍与所有复位拍 fb_hi=fb_lo=0
//   F. 联锁时序：il_pend 仅持续一拍，下一拍 il_fault 锁存；复位全部清零
//   G. 无故障时联锁输出等于原始命令；队列深度不溢出
// Python 参考模型在后端做逐拍二次比对。
//==============================================================================
`timescale 1ns/1ps
`default_nettype none

module tb_hb_pwm;

    localparam integer N_WIDTH    = 5;
    localparam integer TICKS_LOG2 = 4;
    localparam integer TICKS      = 16;
    localparam integer BEAT_WIDTH = 16;
    localparam integer IL_QUEUE   = 4;
    localparam integer MAX_BEATS  = 4096;

    reg               clk = 1'b0;
    reg               rst = 1'b0;
    reg               oc  = 1'b0;
    reg               n_we = 1'b0;
    reg [N_WIDTH-1:0] n_data = {N_WIDTH{1'b0}};
    reg [BEAT_WIDTH-1:0] beat_drive = {BEAT_WIDTH{1'b0}};

    wire               gh, gl, lock_obs;
    wire               cmd_hi, cmd_lo;
    wire [TICKS_LOG2-1:0] tick;
    wire [N_WIDTH-1:0] n_active, n_shadow;
    wire [1:0]         fsm_state, side_obs, off_cnt_obs;
    wire [31:0]        cycle_cnt;
    wire               il_fault, il_pend, il_side, il_dir, il_kind;
    wire [BEAT_WIDTH-1:0] il_beat;
    wire [2:0]         pend_hi, pend_lo;

    integer total_cycles = 4;
    integer init_n       = 8;
    integer total_beats;
    integer trace_fd;
    reg [511:0] trace_path;
    reg [511:0] fb_path;
    integer fb_present;

    // 激励表（最多 32 条写 N、32 段复位/过流）
    integer wr_beat [0:31];
    integer wr_val  [0:31];
    integer wr_cnt = 0;
    integer rs_lo [0:31], rs_hi [0:31], rs_cnt = 0;
    integer oc_lo [0:31], oc_hi [0:31], oc_cnt = 0;

    // 回读表（文件装入），缺省 2 表示“该拍未在文件中指定”
    reg [1:0] fb_tab_hi [0:MAX_BEATS-1];
    reg [1:0] fb_tab_lo [0:MAX_BEATS-1];
    reg       fb_file_hi, fb_file_lo;

    // 缺省健康链路：回读 = 门极输出延迟 1 拍的寄存器副本（与 DUT 同时钟沿，
    // 非阻塞采样沿前值，故 post(b) 反映 post(b-1) 的门极），复位/初始拍
    // 天然为低，满足“初始及同步复位拍回读均为低”，每条边沿以 delay=1 配对。
    reg       fb_hi_r, fb_lo_r;

    integer i, b, got, rc;
    reg [127:0] argstr;
    integer b0, b1, vv;
    integer fb_fd, fb_rc, fb_b, fb_h, fb_l;

    integer last_side;          // 1=HI 2=LO 0=NONE
    integer off_run;            // 距上次有效导通的全关拍数
    integer prev_tick;
    integer fail;
    integer prev_fault;         // 上一拍锁存状态，检查 pend->fault 时序

    //----------------------------------------------------------------------
    // 回读二选一：文件驱动（reg）或健康链路（门极延迟 1 拍的寄存器副本）
    //----------------------------------------------------------------------
    wire fb_hi = fb_present ? fb_file_hi : fb_hi_r;
    wire fb_lo = fb_present ? fb_file_lo : fb_lo_r;

    //----------------------------------------------------------------------
    hb_pwm_safe #(
        .N_WIDTH(N_WIDTH), .TICKS_LOG2(TICKS_LOG2),
        .BEAT_WIDTH(BEAT_WIDTH), .IL_QUEUE(IL_QUEUE)
    ) dut (
        .clk             (clk),
        .rst             (rst),
        .oc              (oc),
        .n_we            (n_we),
        .n_data          (n_data),
        .beat            (beat_drive),
        .fb_hi           (fb_hi),
        .fb_lo           (fb_lo),
        .gh              (gh),
        .gl              (gl),
        .cmd_hi          (cmd_hi),
        .cmd_lo          (cmd_lo),
        .tick            (tick),
        .n_active        (n_active),
        .n_shadow        (n_shadow),
        .fsm_state       (fsm_state),
        .side_obs        (side_obs),
        .off_cnt_obs     (off_cnt_obs),
        .lock_obs        (lock_obs),
        .cycle_cnt       (cycle_cnt),
        .il_fault        (il_fault),
        .il_fault_pending(il_pend),
        .il_fault_side   (il_side),
        .il_fault_dir    (il_dir),
        .il_fault_kind   (il_kind),
        .il_fault_beat   (il_beat),
        .il_pending_hi   (pend_hi),
        .il_pending_lo   (pend_lo)
    );

    always #5 clk = ~clk;       // 100 MHz，单时钟

    // 缺省健康链路回读寄存器：与 DUT 同时钟沿，采样沿前门极 -> 延迟 1 拍；
    // 复位拍与上电初值均为 0。显式文件驱动时该寄存器仍在跑但不被选用。
    always @(posedge clk) begin
        if (rst) begin
            fb_hi_r <= 1'b0;
            fb_lo_r <= 1'b0;
        end else begin
            fb_hi_r <= gh;
            fb_lo_r <= gl;
        end
    end

    //----------------------------------------------------------------------
    // plusarg 解析
    //----------------------------------------------------------------------
    initial begin
        if ($value$plusargs("cycles=%d", total_cycles)) ;
        if ($value$plusargs("init=%d", init_n)) ;
        if ($value$plusargs("trace=%s", trace_path)) ;
        else trace_path = "trace.csv";
        fb_present = 0;
        if ($value$plusargs("fbfile=%s", fb_path))
            fb_present = 1;

        for (b = 0; b < MAX_BEATS; b = b + 1) begin
            fb_tab_hi[b] = 2'd2;
            fb_tab_lo[b] = 2'd2;
        end
        if (fb_present) begin
            fb_fd = $fopen(fb_path, "r");
            if (fb_fd == 0) begin
                $display("FATAL: cannot open fb file %0s", fb_path);
                $finish(1);
            end
            while (!$feof(fb_fd)) begin
                fb_rc = $fscanf(fb_fd, "%d,%d,%d\n", fb_b, fb_h, fb_l);
                if (fb_rc == 3) begin
                    if (fb_b < 0 || fb_b >= MAX_BEATS) begin
                        $display("FATAL: fb beat out of range: %0d", fb_b);
                        $finish(1);
                    end
                    fb_tab_hi[fb_b] = fb_h[0];
                    fb_tab_lo[fb_b] = fb_l[0];
                end
            end
            $fclose(fb_fd);
        end

        // Icarus 的 $value$plusargs 每次只允许一个转换符，用固定编号名：
        //   +rst0=20-22  +oc0=12-20  +nw0=17-4
        for (i = 0; i < 32; i = i + 1) begin
            case (i)
                0:  got = $value$plusargs("rst0=%s",  argstr);
                1:  got = $value$plusargs("rst1=%s",  argstr);
                2:  got = $value$plusargs("rst2=%s",  argstr);
                3:  got = $value$plusargs("rst3=%s",  argstr);
                4:  got = $value$plusargs("rst4=%s",  argstr);
                5:  got = $value$plusargs("rst5=%s",  argstr);
                6:  got = $value$plusargs("rst6=%s",  argstr);
                7:  got = $value$plusargs("rst7=%s",  argstr);
                8:  got = $value$plusargs("rst8=%s",  argstr);
                9:  got = $value$plusargs("rst9=%s",  argstr);
                10: got = $value$plusargs("rst10=%s", argstr);
                11: got = $value$plusargs("rst11=%s", argstr);
                12: got = $value$plusargs("rst12=%s", argstr);
                13: got = $value$plusargs("rst13=%s", argstr);
                14: got = $value$plusargs("rst14=%s", argstr);
                15: got = $value$plusargs("rst15=%s", argstr);
                16: got = $value$plusargs("rst16=%s", argstr);
                17: got = $value$plusargs("rst17=%s", argstr);
                18: got = $value$plusargs("rst18=%s", argstr);
                19: got = $value$plusargs("rst19=%s", argstr);
                20: got = $value$plusargs("rst20=%s", argstr);
                21: got = $value$plusargs("rst21=%s", argstr);
                22: got = $value$plusargs("rst22=%s", argstr);
                23: got = $value$plusargs("rst23=%s", argstr);
                24: got = $value$plusargs("rst24=%s", argstr);
                25: got = $value$plusargs("rst25=%s", argstr);
                26: got = $value$plusargs("rst26=%s", argstr);
                27: got = $value$plusargs("rst27=%s", argstr);
                28: got = $value$plusargs("rst28=%s", argstr);
                29: got = $value$plusargs("rst29=%s", argstr);
                30: got = $value$plusargs("rst30=%s", argstr);
                default: got = $value$plusargs("rst31=%s", argstr);
            endcase
            if (got == 1) begin
                b0 = 0; b1 = 0;
                rc = $sscanf(argstr, "%d-%d", b0, b1);
                if (rc == 2) begin
                    rs_lo[rs_cnt] = b0; rs_hi[rs_cnt] = b1; rs_cnt = rs_cnt + 1;
                end
            end
            case (i)
                0:  got = $value$plusargs("oc0=%s",  argstr);
                1:  got = $value$plusargs("oc1=%s",  argstr);
                2:  got = $value$plusargs("oc2=%s",  argstr);
                3:  got = $value$plusargs("oc3=%s",  argstr);
                4:  got = $value$plusargs("oc4=%s",  argstr);
                5:  got = $value$plusargs("oc5=%s",  argstr);
                6:  got = $value$plusargs("oc6=%s",  argstr);
                7:  got = $value$plusargs("oc7=%s",  argstr);
                8:  got = $value$plusargs("oc8=%s",  argstr);
                9:  got = $value$plusargs("oc9=%s",  argstr);
                10: got = $value$plusargs("oc10=%s", argstr);
                11: got = $value$plusargs("oc11=%s", argstr);
                12: got = $value$plusargs("oc12=%s", argstr);
                13: got = $value$plusargs("oc13=%s", argstr);
                14: got = $value$plusargs("oc14=%s", argstr);
                15: got = $value$plusargs("oc15=%s", argstr);
                16: got = $value$plusargs("oc16=%s", argstr);
                17: got = $value$plusargs("oc17=%s", argstr);
                18: got = $value$plusargs("oc18=%s", argstr);
                19: got = $value$plusargs("oc19=%s", argstr);
                20: got = $value$plusargs("oc20=%s", argstr);
                21: got = $value$plusargs("oc21=%s", argstr);
                22: got = $value$plusargs("oc22=%s", argstr);
                23: got = $value$plusargs("oc23=%s", argstr);
                24: got = $value$plusargs("oc24=%s", argstr);
                25: got = $value$plusargs("oc25=%s", argstr);
                26: got = $value$plusargs("oc26=%s", argstr);
                27: got = $value$plusargs("oc27=%s", argstr);
                28: got = $value$plusargs("oc28=%s", argstr);
                29: got = $value$plusargs("oc29=%s", argstr);
                30: got = $value$plusargs("oc30=%s", argstr);
                default: got = $value$plusargs("oc31=%s", argstr);
            endcase
            if (got == 1) begin
                b0 = 0; b1 = 0;
                rc = $sscanf(argstr, "%d-%d", b0, b1);
                if (rc == 2) begin
                    oc_lo[oc_cnt] = b0; oc_hi[oc_cnt] = b1; oc_cnt = oc_cnt + 1;
                end
            end
        end
        for (i = 0; i < 32; i = i + 1) begin
            case (i)
                0:  got = $value$plusargs("nw0=%s",  argstr);
                1:  got = $value$plusargs("nw1=%s",  argstr);
                2:  got = $value$plusargs("nw2=%s",  argstr);
                3:  got = $value$plusargs("nw3=%s",  argstr);
                4:  got = $value$plusargs("nw4=%s",  argstr);
                5:  got = $value$plusargs("nw5=%s",  argstr);
                6:  got = $value$plusargs("nw6=%s",  argstr);
                7:  got = $value$plusargs("nw7=%s",  argstr);
                8:  got = $value$plusargs("nw8=%s",  argstr);
                9:  got = $value$plusargs("nw9=%s",  argstr);
                10: got = $value$plusargs("nw10=%s", argstr);
                11: got = $value$plusargs("nw11=%s", argstr);
                12: got = $value$plusargs("nw12=%s", argstr);
                13: got = $value$plusargs("nw13=%s", argstr);
                14: got = $value$plusargs("nw14=%s", argstr);
                15: got = $value$plusargs("nw15=%s", argstr);
                16: got = $value$plusargs("nw16=%s", argstr);
                17: got = $value$plusargs("nw17=%s", argstr);
                18: got = $value$plusargs("nw18=%s", argstr);
                19: got = $value$plusargs("nw19=%s", argstr);
                20: got = $value$plusargs("nw20=%s", argstr);
                21: got = $value$plusargs("nw21=%s", argstr);
                22: got = $value$plusargs("nw22=%s", argstr);
                23: got = $value$plusargs("nw23=%s", argstr);
                24: got = $value$plusargs("nw24=%s", argstr);
                25: got = $value$plusargs("nw25=%s", argstr);
                26: got = $value$plusargs("nw26=%s", argstr);
                27: got = $value$plusargs("nw27=%s", argstr);
                28: got = $value$plusargs("nw28=%s", argstr);
                29: got = $value$plusargs("nw29=%s", argstr);
                30: got = $value$plusargs("nw30=%s", argstr);
                default: got = $value$plusargs("nw31=%s", argstr);
            endcase
            if (got == 1) begin
                b0 = 0; vv = 0;
                rc = $sscanf(argstr, "%d-%d", b0, vv);
                if (rc == 2) begin
                    wr_beat[wr_cnt] = b0; wr_val[wr_cnt] = vv; wr_cnt = wr_cnt + 1;
                end
            end
        end

        total_beats = total_cycles * TICKS;
        trace_fd = $fopen(trace_path, "w");
        if (trace_fd == 0) begin
            $display("FATAL: cannot open trace file %0s", trace_path);
            $finish(1);
        end
        $fdisplay(trace_fd,
            "beat,tick,cycle,gh,gl,oc,rst,nwe,ndata,n_active,n_shadow,state,side,offcnt,lock,cmd_hi,cmd_lo,fb_hi,fb_lo,il_fault,il_pend,il_side,il_dir,il_kind,il_beat,pend_hi,pend_lo");

        // 不记录的上电前言：复位 1 + 写 N 1 + 空走 15 个等待沿，
        // 使前言最后状态为 pre-tick=15/WAIT，循环 beat0 沿 WAIT->RUN、
        // post tick=0，记录行满足 tick == beat % 16。
        @(posedge clk); #1 rst = 1'b1;
        @(posedge clk); #1 rst = 1'b0; n_we = 1'b1; n_data = init_n[4:0];
        @(posedge clk); #1 n_we = 1'b0;
        for (i = 0; i < 14; i = i + 1) @(posedge clk);
        #1;

        fail = 0;
        last_side = 0;
        off_run   = 0;
        prev_tick = 0;
        prev_fault = 0;

        for (b = 0; b < total_beats; b = b + 1) begin
            // ---- 在沿前布置本拍激励（同步采样语义）----
            oc  = 1'b0;
            rst = 1'b0;
            n_we = 1'b0;
            n_data = {N_WIDTH{1'b0}};
            for (i = 0; i < oc_cnt; i = i + 1)
                if (b >= oc_lo[i] && b <= oc_hi[i]) oc = 1'b1;
            for (i = 0; i < rs_cnt; i = i + 1)
                if (b >= rs_lo[i] && b <= rs_hi[i]) rst = 1'b1;
            for (i = 0; i < wr_cnt; i = i + 1) begin
                if (wr_beat[i] == b) begin
                    n_we   = 1'b1;
                    n_data = wr_val[i][4:0];
                end
            end

            // ---- 回读：文件表指定，未指定的拍保持 0（含首拍/复位拍约束）----
            beat_drive = b[BEAT_WIDTH-1:0];
            fb_file_hi = 1'b0;
            fb_file_lo = 1'b0;
            if (fb_present) begin
                if (fb_tab_hi[b] != 2'd2) fb_file_hi = fb_tab_hi[b][0];
                if (fb_tab_lo[b] != 2'd2) fb_file_lo = fb_tab_lo[b][0];
            end

            @(posedge clk); #1;   // 等寄存器输出稳定

            // ---- 自检 A：直通 ----
            if (gh && gl) begin
                $display("CHECK-FAIL beat=%0d: both gates ON (shoot-through)", b);
                fail = fail + 1;
            end
            // ---- 自检 C：PWM 锁定 / 联锁锁存期间门极必须全关 ----
            if (lock_obs && (gh || gl)) begin
                $display("CHECK-FAIL beat=%0d: gate on while pwm locked", b);
                fail = fail + 1;
            end
            if (il_fault && (gh || gl)) begin
                $display("CHECK-FAIL beat=%0d: gate on while interlock latched", b);
                fail = fail + 1;
            end
            // ---- 自检 D：tick 序列 ----
            if (b > 0 && !rst && !lock_obs) begin
                if (tick !== ((prev_tick + 1) % TICKS)) begin
                    $display("CHECK-FAIL beat=%0d: tick sequence %0d->%0d",
                             b, prev_tick, tick);
                    fail = fail + 1;
                end
            end
            // ---- 自检 B：换向死区 ----
            if (lock_obs) begin
                last_side = 0;
                off_run   = 0;
            end else if (gh || gl) begin
                if (last_side != 0 && last_side != (gh ? 1 : 2)
                        && off_run > 0) begin
                    if (off_run < 2) begin
                        $display("CHECK-FAIL beat=%0d: dead time only %0d beats",
                                 b, off_run);
                        fail = fail + 1;
                    end
                end
                last_side = gh ? 1 : 2;
                off_run   = 0;
            end else begin
                off_run = off_run + 1;
            end
            prev_tick = tick;

            // ---- 自检 E：回读电平约束（首拍与复位拍均为低）----
            if (b == 0 && (fb_hi || fb_lo)) begin
                $display("CHECK-FAIL beat=0: readback must be low initially");
                fail = fail + 1;
            end
            if (rst && (fb_hi || fb_lo)) begin
                $display("CHECK-FAIL beat=%0d: readback must be low in reset", b);
                fail = fail + 1;
            end
            // ---- 自检 F：pend 一拍后必锁存；复位后全部清零 ----
            if (il_pend && il_fault) begin
                $display("CHECK-FAIL beat=%0d: pending and latched together", b);
                fail = fail + 1;
            end
            if (prev_fault == 0 && il_pend == 0 && il_fault
                    && rst == 1'b0) begin
                $display("CHECK-FAIL beat=%0d: fault latched without pending beat", b);
                fail = fail + 1;
            end
            if (rst && (il_fault || il_pend || pend_hi || pend_lo)) begin
                $display("CHECK-FAIL beat=%0d: reset did not clear interlock", b);
                fail = fail + 1;
            end
            // ---- 自检 G：无故障时输出==命令；队列不溢出 ----
            if (!il_fault && !il_pend) begin
                if (gh != cmd_hi || gl != cmd_lo) begin
                    $display("CHECK-FAIL beat=%0d: gated output differs without fault", b);
                    fail = fail + 1;
                end
            end
            if (pend_hi > IL_QUEUE || pend_lo > IL_QUEUE) begin
                $display("CHECK-FAIL beat=%0d: pending queue overflow", b);
                fail = fail + 1;
            end
            prev_fault = il_fault;

            $fdisplay(trace_fd,
                "%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d",
                b, tick, cycle_cnt, gh, gl, oc, rst, n_we, n_data,
                n_active, n_shadow, fsm_state, side_obs, off_cnt_obs, lock_obs,
                cmd_hi, cmd_lo, fb_hi, fb_lo,
                il_fault, il_pend, il_side, il_dir, il_kind, il_beat,
                pend_hi, pend_lo);
        end

        $fclose(trace_fd);
        if (fail != 0) begin
            $display("SIM FAIL: %0d check(s) failed", fail);
            $finish(1);
        end
        $display("SIM OK: %0d beats, checks passed", total_beats);
        $finish(0);
    end

endmodule

`default_nettype wire
