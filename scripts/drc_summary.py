#!/usr/bin/env python3
"""Summarise KLayout and Magic DRC reports by rule and by where on the chip they are.

    python3 scripts/drc_summary.py [RUN_DIR]     (default: newest run in librelane/runs)

Paste the output when asking for help. Reports are found at
  <run>/*klayout-drc/reports/drc.klayout.lyrdb   <run>/*magic-drc/reports/drc.magic.rpt
Re-run just the DRC steps on the last run with: make librelane-klayoutdrc librelane-magicdrc
"""
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRAM_SIZE = (484.88, 431.86)          # as placed (rotated W/E)
CPU_SIZE = (500, 360)
ART_SIZE = (400, 360)
CORE = (442, 442, 3490, 4680)
NUM = r"-?\d+(?:\.\d+)?(?:[eE]-?\d+)?"


def regions():
    import yaml
    out = []
    macros = yaml.safe_load((ROOT / "librelane/macros/macros_5v.yaml").read_text())["MACROS"]
    for name, m in macros.items():
        if not ("sram" in name or name in ("as16", "as16x_art")):
            continue   # template ID macros sit in the die corners
        size = SRAM_SIZE if "sram" in name else CPU_SIZE if name == "as16" else ART_SIZE
        for inst, i in m.get("instances", {}).items():
            x, y = i["location"]
            out.append((inst.split(".")[-1], x, y, x + size[0], y + size[1]))
    return out


def where(x, y, regs):
    for name, x0, y0, x1, y1 in regs:
        if x0 <= x <= x1 and y0 <= y <= y1:
            return "SRAM macro" if name.startswith("sram") else f"{name} macro"
    if CORE[0] <= x <= CORE[2] and CORE[1] <= y <= CORE[3]:
        return "core, between macros"
    return "outside core (pad ring / seal ring)"


def read_klayout(path):
    items = []
    for it in ET.parse(path).getroot().iter("item"):
        rule = (it.findtext("category") or "?").strip("'\" ")
        for v in it.iter("value"):
            pts = re.findall(rf"({NUM}),({NUM})", v.text or "")
            if pts:
                xs = [float(a) for a, _ in pts]
                ys = [float(b) for _, b in pts]
                items.append((rule, (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2))
                break
        else:
            items.append((rule, None, None))
    return items


def read_magic(path):
    items, rule, prev_dash = [], None, False
    lines = path.read_text(errors="replace").splitlines()
    for n, line in enumerate(lines):
        c = re.findall(rf"({NUM})um", line)
        if len(c) == 4:
            x0, y0, x1, y1 = map(float, c)
            items.append((rule, (x0 + x1) / 2, (y0 + y1) / 2))
        elif line.startswith("-----"):
            continue
        elif line.strip() and n >= 2:
            rule = line.strip()
    return items


def report(title, items, regs):
    print(f"\n=== {title}: {len(items)} violations ===")
    if not items:
        return
    by_rule = defaultdict(list)
    for rule, x, y in items:
        by_rule[rule].append((x, y))
    total_where = Counter()
    for rule, pts in sorted(by_rule.items(), key=lambda kv: -len(kv[1]))[:20]:
        w = Counter(where(x, y, regs) if x is not None else "no location" for x, y in pts)
        total_where.update(w)
        ex = ", ".join(f"({x:.0f},{y:.0f})" for x, y in pts[:3] if x is not None)
        print(f"{len(pts):6d}  {rule[:70]}")
        print(f"        {dict(w)}  e.g. {ex}")
    if len(by_rule) > 20:
        print(f"  ... and {len(by_rule) - 20} more rules")
    print("where (top 20 rules):", dict(total_where))


def main():
    runs = ROOT / "librelane/runs"
    run = Path(sys.argv[1]) if len(sys.argv) > 1 else max(runs.iterdir(), key=lambda p: p.stat().st_mtime)
    print("run:", run)
    regs = regions()
    found = False
    for p in sorted(run.glob("**/drc.klayout.lyrdb")):
        found = True
        report(f"KLayout ({p.parent.parent.name})", read_klayout(p), regs)
    for p in sorted(run.glob("**/drc.magic.rpt")):
        found = True
        report(f"Magic ({p.parent.parent.name})", read_magic(p), regs)
    if not found:
        print("no DRC reports found; run: make librelane-klayoutdrc librelane-magicdrc")


if __name__ == "__main__":
    main()
