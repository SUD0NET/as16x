"""Minimal AS16 assembler used by the testbench."""
LD, ADD, AND, OR, XOR, ROR, ADC, STO = range(8)
ALWAYS, IF_Z, IF_NZ = 0xC000, 0x8000, 0xA000
PC = 15


def ins(op, dst, src=0, imm=None, mem=False, pred=ALWAYS):
    """dst = dst OP (src + imm); mem=True reads memory[src + imm]. STO: memory[src + imm] = dst."""
    word = pred | (imm is not None) << 12 | mem << 11 | op << 8 | src << 4 | dst
    return [word] if imm is None else [word, imm & 0xFFFF]
