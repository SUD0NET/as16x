`timescale 1ns/1ps
// chip_top plus a model of the external parallel memory
module tb;
    reg         clk = 0, rst_n = 0, ext_wait = 0;
    reg  [10:0] gpi = 0;
    reg         random_wait = 0;
    wire        clk_PAD = clk, rst_n_PAD = rst_n;
    wire [11:0] input_PAD = {gpi, ext_wait};
    wire [39:0] bidir_PAD;
    wire [1:0]  analog_PAD;
    `ifdef USE_POWER_PINS
    supply1 VDD;
    supply0 VSS;
    `endif

    chip_top dut (
        `ifdef USE_POWER_PINS .VDD(VDD), .VSS(VSS), `endif  // the netlist has no DVDD/DVSS ports
        .clk_PAD(clk_PAD), .rst_n_PAD(rst_n_PAD), .input_PAD(input_PAD),
        .bidir_PAD(bidir_PAD), .analog_PAD(analog_PAD));

    reg [15:0] mem [0:65535];
    wire [15:0] addr = bidir_PAD[31:16];
    wire        rnw  = bidir_PAD[32];
    wire        mreq = bidir_PAD[33];
    // garbage while waiting, so an early sample would break the program
    assign bidir_PAD[15:0] = rnw ? (ext_wait ? 16'hDEAD : mem[addr]) : 16'hzzzz;

    integer bad_writes = 0;
    always @(negedge clk)
        if (rst_n && rnw === 1'b0) begin
            if (mreq !== 1'b1 || addr[15:13] == 3'b100 || addr[15:4] == 12'hFF0)
                bad_writes = bad_writes + 1;
            if (!ext_wait) mem[addr] = bidir_PAD[15:0];
        end

    always @(posedge clk) #5 ext_wait <= random_wait && ($urandom % 4 == 0);
endmodule
