#!/usr/bin/env python3
"""Insert the (already generated + DRC'd) art macro GDS into the final chip GDS.

Run by the LibreLane step in art_step.py after KLayout.SealRing / KLayout.Filler and before
KLayout.Density / Magic.DRC / KLayout.DRC, so every final check sees the real art.

    python3 insert_art.py --input in.gds --output out.gds --art ip/as16x_art/gds/as16x_art.gds

What it does:
  1. finds the art cell (as16x_art) in the chip and where it is placed (adds it at --x/--y if missing)
  2. removes the dummy fill the flow put under/around the block (the PMNDMY marker wants 6 um clearance)
  3. replaces the cell's contents with the art GDS and writes the new chip GDS
Only needs klayout (python module) + numpy.  No gdstk / PIL.
"""
import argparse
import sys

import klayout.db as db
import numpy as np

CELL = "as16x_art"
OUTLINE = (0, 0)
FILL_CONTAINERS = ["COMP_FILL", "POLY2_FILL"] + [f"METAL{i}_FILL" for i in range(1, 6)]
DUMMY_LAYERS = [(22, 4), (30, 4), (34, 4), (36, 4), (42, 4), (46, 4), (81, 4)]


def log(m):
    print(f"[insert_art] {m}", flush=True)


def placements(ly, top, cell_index):
    """All placements of cell_index below top as (ICplxTrans) list (depth-first)."""
    found = []

    def walk(cell, trans):
        for inst in cell.each_inst():
            ci = inst.cell_inst
            for t in ci.each_cplx_trans():
                tt = trans * t
                if ci.cell_index == cell_index:
                    found.append(tt)
                else:
                    walk(ly.cell(ci.cell_index), tt)

    walk(top, db.ICplxTrans())
    return found


def clear_fill(ly, zone):
    removed = 0
    for name in FILL_CONTAINERS:
        cont = ly.cell(name)
        if cont is None:
            continue
        arrays = []
        for inst in cont.each_inst():
            ci = inst.cell_inst
            if ci.is_complex() or ci.trans.angle != 0 or ci.trans.is_mirror():
                sys.exit(f"unexpected rotated/mirrored fill array in {name}")
            arrays.append((ci.cell_index, ci.trans.disp, ci.a, ci.b, max(ci.na, 1), max(ci.nb, 1)))
        out = []
        for idx, origin, a, b, na, nb in arrays:
            cb = ly.cell(idx).bbox()
            ii, jj = np.indices((na, nb))
            x = origin.x + ii * a.x + jj * b.x
            y = origin.y + ii * a.y + jj * b.y
            hit = ((x + cb.right > zone.left) & (x + cb.left < zone.right) &
                   (y + cb.top > zone.bottom) & (y + cb.bottom < zone.top))
            if not hit.any():
                out.append((idx, origin, a, b, na, nb))
                continue
            removed += int(hit.sum())
            keep = ~hit
            if na > nb:
                keep, a, b = keep.T, b, a
            n_outer, n_inner = keep.shape
            for i in range(n_outer):
                j = 0
                while j < n_inner:
                    if not keep[i, j]:
                        j += 1
                        continue
                    j0 = j
                    while j < n_inner and keep[i, j]:
                        j += 1
                    out.append((idx, db.Vector(origin.x, origin.y) + a * i + b * j0, a, b, 1, j - j0))
        cont.clear_insts()
        for idx, origin, a, b, na, nb in out:
            if na * nb > 1:
                cont.insert(db.CellInstArray(idx, db.Trans(origin), a, b, na, nb))
            else:
                cont.insert(db.CellInstArray(idx, db.Trans(origin)))
    return removed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--art", required=True, help="art macro GDS (as16x_art.gds)")
    ap.add_argument("--cell", default=CELL)
    ap.add_argument("--top", default="chip_top")
    ap.add_argument("--x", type=float, default=3030.0, help="um, used only if the cell is not in the chip")
    ap.add_argument("--y", type=float, default=500.0)
    a = ap.parse_args()

    art_ly = db.Layout()
    art_ly.read(a.art)
    art_src = art_ly.cell(a.cell) or art_ly.top_cell()
    ab = art_src.bbox()
    log(f"art: {a.art}  ({ab.width() * art_ly.dbu:g} x {ab.height() * art_ly.dbu:g} um)")

    ly = db.Layout()
    ly.read(a.input)
    top = ly.cell(a.top) or ly.top_cells()[0]

    cell = ly.cell(a.cell)
    if cell is None:
        log(f"{a.cell} not in chip GDS: creating it and placing at ({a.x}, {a.y})")
        cell = ly.create_cell(a.cell)
        top.insert(db.CellInstArray(cell.cell_index(), db.Trans(int(round(a.x / ly.dbu)), int(round(a.y / ly.dbu)))))

    pls = placements(ly, top, cell.cell_index())
    if not pls:
        sys.exit(f"{a.cell} exists but is not instantiated under {top.name}")

    # dummy fill must stay 6 um away from the art's PMNDMY marker
    removed = 0
    scale = db.ICplxTrans(art_ly.dbu / ly.dbu)
    box = ab.transformed(scale)  # art bbox in chip dbu
    for t in pls:
        placed = box.transformed(t)
        zone = placed.enlarged(int(6.0 / ly.dbu))
        removed += clear_fill(ly, zone)
        log(f"art placed at {placed * ly.dbu}")
    log(f"removed {removed} dummy fill squares around the art")

    cell.clear_shapes()
    cell.clear_insts()
    for li in art_ly.layer_indexes():
        info = art_ly.get_info(li)
        cell.shapes(ly.layer(info.layer, info.datatype)).insert(art_src.shapes(li), scale)

    left = 0
    for t in pls:
        placed = box.transformed(t)
        zone = placed.enlarged(int(6.0 / ly.dbu))
        for l, d in DUMMY_LAYERS:
            li = ly.find_layer(l, d)
            if li is not None:
                left += db.Region(top.begin_shapes_rec_overlapping(li, zone)).count()
    if left:
        sys.exit(f"{left} dummy shapes still overlap the art zone")

    ly.write(a.output)
    log(f"wrote {a.output}")


if __name__ == "__main__":
    main()
