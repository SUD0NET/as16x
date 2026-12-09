# SPDX-License-Identifier: Apache-2.0
import os
import re
from pathlib import Path

import cocotb
from cocotb.clock import Clock
from cocotb.triggers import ClockCycles, FallingEdge
from cocotb_tools.runner import get_runner

from as16asm import ADD, IF_NZ, LD, PC, STO, XOR, ins

SRAM_BASE, SRAM_WORDS = 0x8000, 8192
# set STRIDE to a power of two (e.g. 16) to shorten slow gate-level runs
STRIDE = int(os.getenv("STRIDE", "1"))
assert SRAM_WORDS % STRIDE == 0
RESULT = 0x4000          # external words the program reports into
SUB_ROM = 0x0200         # routine copied from external memory into SRAM


def build_program():
    rom, labels, fixups = [], {}, []

    def emit(*a, **k):
        rom.extend(ins(*a, **k))

    def jump(name, **k):
        emit(LD, PC, imm=0, **k)
        fixups.append((len(rom) - 1, name))

    def label(name):
        labels[name] = len(rom)

    # 1. write every SRAM word with address ^ 0x5A5A
    emit(LD, 1, imm=SRAM_BASE)
    label("fill")
    emit(LD, 3, src=1)
    emit(XOR, 3, imm=0x5A5A)
    emit(STO, 3, src=1)
    emit(ADD, 1, imm=STRIDE)
    emit(LD, 4, src=1)
    emit(XOR, 4, imm=SRAM_BASE + SRAM_WORDS)
    jump("fill", pred=IF_NZ)
    # 2. read it all back
    emit(LD, 1, imm=SRAM_BASE)
    label("check")
    emit(LD, 5, src=1, mem=True)
    emit(LD, 3, src=1)
    emit(XOR, 3, imm=0x5A5A)
    emit(XOR, 5, src=3)
    jump("fail", pred=IF_NZ)
    emit(ADD, 1, imm=STRIDE)
    emit(LD, 4, src=1)
    emit(XOR, 4, imm=SRAM_BASE + SRAM_WORDS)
    jump("check", pred=IF_NZ)
    # 3. GPIO
    emit(LD, 6, imm=0x3F)
    emit(STO, 6, imm=0xFF02)
    emit(LD, 6, imm=0x2A)
    emit(STO, 6, imm=0xFF01)
    emit(LD, 8, imm=0xFF00, mem=True)
    emit(STO, 8, imm=RESULT + 2)
    emit(LD, 9, imm=0xFF03, mem=True)
    emit(STO, 9, imm=RESULT + 3)
    # 4. copy a routine into SRAM and execute from there
    emit(LD, 10, imm=0)
    label("copy")
    emit(LD, 11, src=10, imm=SUB_ROM, mem=True)
    emit(STO, 11, src=10, imm=0x9000)
    emit(ADD, 10, imm=1)
    emit(LD, 4, src=10)
    emit(XOR, 4, imm=32)
    jump("copy", pred=IF_NZ)
    emit(LD, PC, imm=0x9000)
    label("back")
    emit(LD, 12, imm=0x600D)
    emit(STO, 12, imm=RESULT)
    label("done")
    jump("done")
    label("fail")
    emit(LD, 12, imm=0xBAD0)
    emit(STO, 12, imm=RESULT)
    jump("done")

    for at, name in fixups:
        rom[at] = labels[name]

    # routine that runs from SRAM: long, short and memory-operand forms
    sub = []
    sub += ins(LD, 7, imm=0x1234)
    sub += ins(LD, 13, imm=1)
    sub += ins(ADD, 7, src=13)                 # single-word instruction
    sub += ins(ADD, 7, src=13)                 # back-to-back
    sub += ins(STO, 7, imm=0x9100)
    sub += ins(LD, 14, imm=0x9100, mem=True)   # SRAM data read from SRAM code
    sub += ins(STO, 14, imm=RESULT + 1)
    sub += ins(LD, PC, imm=labels["back"])
    assert len(rom) < SUB_ROM and len(sub) <= 32
    return rom, sub


async def run_program(dut, random_wait):
    rom, sub = build_program()
    for i in range(1024):
        dut.mem[i].value = 0
    for i, w in enumerate(rom):
        dut.mem[i].value = w
    for i, w in enumerate(sub):
        dut.mem[SUB_ROM + i].value = w
    for i in range(4):
        dut.mem[RESULT + i].value = 0
    dut.gpi.value = 0x5A3
    dut.random_wait.value = int(random_wait)
    dut.rst_n.value = 0
    await ClockCycles(dut.clk, 10)
    await FallingEdge(dut.clk)
    dut.rst_n.value = 1

    for _ in range(2000):
        await ClockCycles(dut.clk, 1000)
        status = dut.mem[RESULT].value
        if status.is_resolvable and int(status) != 0:
            break

    got = [int(dut.mem[RESULT + i].value) for i in range(4)]
    cocotb.log.info("results: %s", [hex(g) for g in got])
    assert got == [0x600D, 0x1236, 0x5A3, 0x2A]
    assert int(dut.bad_writes.value) == 0


@cocotb.test()
async def test_sram_gpio_exec(dut):
    """All 16 KiB, GPIO, and execution from SRAM, then again with EXT_WAIT."""
    cocotb.start_soon(Clock(dut.clk, 40, "ns").start())
    await run_program(dut, random_wait=False)
    await run_program(dut, random_wait=True)


def cell_sim_model(vendor: Path, out: Path):
    """Give flip-flop outputs 1 ns of delay. With zero delay, unequal clock
    tree depths in the layout netlist can let data race ahead of the clock."""
    text, count = re.subn(r"\b(not|buf)(\s+MGM_BG_\d+\(\s*QN?\s*,\s*IQ\d+\s*\))",
                          r"\1 #1\2", vendor.read_text())
    assert count, "no flip-flop outputs found in the cell models"
    out.parent.mkdir(exist_ok=True)
    out.write_text("`timescale 1ns/1ps\n" + text)
    return out


def sram_sim_model(vendor: Path, out: Path):
    """The vendor model samples 100 ps after CLK, which races in zero-delay
    simulation. Wrap it so that every non-clock input arrives 1 ns late."""
    cell = "gf180mcu_fd_ip_sram__sram512x8m8wm1"
    text = vendor.read_text()
    text = re.sub(rf"module\s+{cell}\b", f"module {cell}_vendor", text)
    out.parent.mkdir(exist_ok=True)
    out.write_text(text + f"""
`timescale 1ps/1ps
module {cell} (CLK, CEN, GWEN, WEN, A, D, Q, VDD, VSS);
    input CLK, CEN, GWEN;
    input [7:0] WEN, D;
    input [8:0] A;
    output [7:0] Q;
    inout VDD, VSS;
    wire #1000 cen_d = CEN;
    wire #1000 gwen_d = GWEN;
    wire [7:0] #1000 wen_d = WEN;
    wire [7:0] #1000 d_d = D;
    wire [8:0] #1000 a_d = A;
    {cell}_vendor u (.CLK(CLK), .CEN(cen_d), .GWEN(gwen_d), .WEN(wen_d),
                     .A(a_d), .D(d_d), .Q(Q), .VDD(VDD), .VSS(VSS));
endmodule
""")
    return out


def chip_top_runner():
    here = Path(__file__).resolve().parent
    pdk = Path(os.getenv("PDK_ROOT", here / "../gf180mcu")) / os.getenv("PDK", "gf180mcuD") / "libs.ref"
    scl = os.getenv("SCL", "gf180mcu_fd_sc_mcu7t5v0")
    pad = os.getenv("PAD", "gf180mcu_fd_io")
    gl = os.getenv("GL")
    defines = {"SLOT_1X1": True, f"PAD_{pad}": True}

    if gl:
        netlist = Path(os.getenv("NETLIST", here / "../final/pnl/chip_top.pnl.v"))
        cells = cell_sim_model(pdk / scl / "verilog" / f"{scl}.v", here / "sim_build/cells_sim.v")
        sources = [cells, pdk / scl / "verilog/primitives.v", netlist]
        cpu = here / "../ip/as16/pnl/as16.pnl.v"
        if cpu.exists():
            sources.append(cpu)
        defines.update({"FUNCTIONAL": True, "USE_POWER_PINS": True})
    else:
        sources = [here / "../src/chip_top.sv", here / "../src/chip_core.sv", here / "../src/as16.v"]

    sources += [
        pdk / pad / "verilog" / f"{pad}.v",
        sram_sim_model(
            pdk / "gf180mcu_fd_ip_sram/verilog/gf180mcu_fd_ip_sram__sram512x8m8wm1.v",
            here / "sim_build/sram_sim.v"),
        *sorted(here.glob("../ip/*/vh/*.v")),
        here / "tb.sv",
    ]

    runner = get_runner(os.getenv("SIM", "icarus"))
    runner.build(sources=sources, hdl_toplevel="tb", defines=defines, always=True,
                 includes=[here / "../src"], build_args=["-g2012"],
                 timescale=("1ns", "1ps"))
    runner.test(hdl_toplevel="tb", test_module="chip_top_tb",
                waves=bool(os.getenv("WAVES")))


if __name__ == "__main__":
    chip_top_runner()
