#!/usr/bin/env python3
"""Draw the as16x art block (5-metal rainbow etc.), check it against the foundry DRC deck,
and optionally patch it into a finished chip GDS without re-running the flow.

    python3 scripts/make_art.py                      # draw + DRC the art macro (seconds)
    python3 scripts/make_art.py --orig orig.gds      # ... and patch it into the chip -> chip_top.gds
    python3 scripts/make_art.py custom.png           # use another image for Kilroy

Files used (looked up next to this script, then in the project root):
    kilroy.png  as16.png  orig.gds (only for patching)

Needs: pip install gdstk pillow klayout ;  klayout application + PDK for the DRC step.

Two ways to get the art onto the chip:
  1. make art      writes the whole IP (ip/as16x_art/{gds,lef,lib,vh}, like the other IPs); the flow then includes it,
                   keeps dummy fill out of the block (PMNDMY marker), and cuts the power grid around it.
  2. patching      replaces the art inside an existing chip GDS, removes the dummy fill the flow put
                   there, and DRCs a window around the block, so no full-chip run or upload is needed.
"""
import argparse
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import gdstk
import klayout.db as db

T0 = time.perf_counter()


def log(msg):
    print(f"[{time.perf_counter() - T0:6.2f}s] {msg}", flush=True)


W, H = 400.0, 360.0
MARGIN = 3.0
M1 = (34, 0)  # Metal1 in gf180mcuD
M2 = (36, 0)  # Metal2
M3 = (42, 0)  # Metal3
M4 = (46, 0)  # Metal4
M5 = (81, 0)  # MetalTop in gf180mcuD
OUTLINE = (0, 0)
PMNDMY = (152, 5)  # "no dummy fill here" marker; the foundry wants dummy metal 6 um away from it
CELL = "as16x_art"

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
OUT = ROOT / "ip/as16x_art/gds/as16x_art.gds"


def direct_lookup(filename):
    for folder in (Path.cwd(), SCRIPT_DIR, ROOT):
        p = folder / filename
        if p.exists():
            return p
    return ROOT / filename


DEFAULT_KILROY = direct_lookup("kilroy.png")
DEFAULT_AS16 = direct_lookup("as16.png")
ORIG_GDS = direct_lookup("orig.gds")
PATCHED_GDS = ROOT / "chip_top.gds"


def snap(val, grid=0.005):
    return round(val / grid) * grid


def snap_5nm(val_nm):
    return int(round(val_nm / 5.0)) * 5


def make_5nm_box(x0, y0, x1, y1):
    return db.Box(snap_5nm(x0), snap_5nm(y0), snap_5nm(x1), snap_5nm(y1))


def gdstk_polys_to_region(polys):
    reg = db.Region()
    for p in polys:
        pts = [db.Point(snap_5nm(x * 1000.0), snap_5nm(y * 1000.0)) for x, y in p.points]
        reg.insert(db.Polygon(pts))
    return reg


def manhattanize_region(reg, step_nm=600):
    """Rasterize gdstk shapes onto an exact 600 nm orthogonal grid (0 width, 0 space<0.6, 0 acute, 0 offgrid)."""
    merged = reg.merged()
    if merged.is_empty():
        return merged

    bb = merged.bbox()
    gx0 = (bb.left // step_nm) * step_nm
    gy0 = (bb.bottom // step_nm) * step_nm
    nx = ((bb.right - gx0) // step_nm) + 2
    ny = ((bb.top - gy0) // step_nm) + 2

    half = step_nm // 2
    probes = db.Region()
    for ix in range(nx):
        cx = gx0 + ix * step_nm + half
        for iy in range(ny):
            cy = gy0 + iy * step_nm + half
            probes.insert(db.Box(cx - 5, cy - 5, cx + 5, cy + 5))

    hits = probes & merged
    cells = set()
    for poly in hits.each():
        pbb = poly.bbox()
        ix = ((pbb.left + pbb.right) // 2 - gx0) // step_nm
        iy = ((pbb.bottom + pbb.top) // 2 - gy0) // step_nm
        cells.add((ix, iy))

    # Eliminate diagonal corner-kissing cells (which create 0-width pinch points) by bridging orthogonally
    changed = True
    while changed:
        changed = False
        to_add = set()
        for ix, iy in list(cells):
            if (ix + 1, iy + 1) in cells and (ix + 1, iy) not in cells and (ix, iy + 1) not in cells:
                to_add.add((ix + 1, iy))
                changed = True
            if (ix + 1, iy - 1) in cells and (ix + 1, iy) not in cells and (ix, iy - 1) not in cells:
                to_add.add((ix + 1, iy))
                changed = True
        cells |= to_add

    out = db.Region()
    for ix, iy in cells:
        x0 = gx0 + ix * step_nm
        y0 = gy0 + iy * step_nm
        out.insert(db.Box(x0, y0, x0 + step_nm, y0 + step_nm))
    return out.merged()


def add_clean_vector_text(text_str, size, pos, target_reg, align="left"):
    """Render actual gdstk.text() default font with 5nm-snapped DRC-clean orthogonal punctuation."""
    x0, y0 = snap(pos[0]), snap(pos[1])
    if align == "right":
        full_polys = gdstk.text(text_str, size, (0, 0))
        if full_polys:
            max_x = max(p.bounding_box()[1][0] for p in full_polys)
            x0 = snap(x0 - max_x)

    clean_str = text_str
    for ch in ".,!'":
        clean_str = clean_str.replace(ch, " ")
    target_reg += gdstk_polys_to_region(gdstk.text(clean_str, size, (x0, y0)))

    for ch_i, ch in enumerate(text_str):
        if ch in ".,!'":
            prefix = gdstk.text(text_str[:ch_i] + "I", size, (x0, y0))
            px = snap_5nm(max(p.bounding_box()[1][0] for p in prefix) * 1000.0 - 150.0)
            py = snap_5nm(y0 * 1000.0)
            if ch == ".":
                target_reg.insert(make_5nm_box(px, py, px + 1200, py + 1200))
            elif ch == ",":
                target_reg.insert(make_5nm_box(px, py - 600, px + 1200, py + 1200))
            elif ch == "'":
                target_reg.insert(make_5nm_box(px, py + int(size * 650), px + 1200, py + int(size * 950)))
            elif ch == "!":
                target_reg.insert(make_5nm_box(px, py, px + 1200, py + 1200))
                target_reg.insert(make_5nm_box(px, py + 1800, px + 1200, py + int(size * 950)))


def build_art_layout(kilroy_path=None, as16_path=None):
    ly = db.Layout()
    ly.dbu = 0.001
    cell = ly.create_cell(CELL)

    l_outline = ly.layer(*OUTLINE)
    l_pmndmy = ly.layer(*PMNDMY)
    layer_ids = {m: ly.layer(*m) for m in (M1, M2, M3, M4, M5)}

    block = make_5nm_box(0, 0, int(W * 1000), int(H * 1000))
    cell.shapes(l_outline).insert(block)
    cell.shapes(l_pmndmy).insert(block)  # keeps the flow's dummy fill out of (and 6 um away from) the block

    text_reg = db.Region()
    pixel_reg = db.Region()

    # 1. Border frame (3.0 um wide, kept safely inside MARGIN)
    m = MARGIN + 3.0
    border = gdstk.FlexPath([(m, m), (W - m, m), (W - m, H - m), (m, H - m), (m, m)], 3.0)
    pixel_reg += gdstk_polys_to_region(border.to_polygons())

    # Helper to add pixel art into Region (enforces >= 0.76 um sq & >= 0.60 um space for M4.2a/MT.2a)
    def add_pixels(path, box, target_reg, gap_ratio=0.44, threshold=110):
        from PIL import Image

        img_path = Path(path)
        if not img_path.exists():
            log(f"Note: {img_path} not found; skipping pixel art.")
            return
        raw = Image.open(img_path).convert("RGBA")
        bg = Image.new("RGBA", raw.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, raw).convert("L")

        pixels_all = list(img.getdata())
        invert = sum(1 for v in pixels_all if v < threshold) > (len(pixels_all) / 2)

        bx0, by0, bx1, by1 = box
        pitch = snap(min((bx1 - bx0) / img.width, (by1 - by0) / img.height))
        sq_size = snap(pitch * (1.0 - gap_ratio))
        gap_size = snap(pitch - sq_size)
        assert sq_size >= 0.76 and gap_size >= 0.60, (
            f"Pixel pitch {pitch} um violates gf180mcuD wide-metal DRC for {img_path.name} (sq={sq_size}, gap={gap_size}); "
            f"use a smaller image"
        )

        ox = snap(bx0 + ((bx1 - bx0) - img.width * pitch) / 2)
        oy = snap(by0 + ((by1 - by0) - img.height * pitch) / 2)
        sq_dbu = snap_5nm(sq_size * 1000.0)

        count = 0
        for y in range(img.height):
            for x in range(img.width):
                val = img.getpixel((x, img.height - 1 - y))
                if (val >= threshold) if invert else (val < threshold):
                    x0 = snap_5nm(snap(ox + x * pitch) * 1000.0)
                    y0 = snap_5nm(snap(oy + y * pitch) * 1000.0)
                    target_reg.insert(make_5nm_box(x0, y0, x0 + sq_dbu, y0 + sq_dbu))
                    count += 1
        log(f"placed {count} pixels on Metal4 & Metal5 from {img_path.name} (invert={invert})")

    # 2. 64x64 "as16.png" in the TOP-LEFT corner
    if as16_path:
        add_pixels(as16_path, box=(14.0, H - 106.0, 106.0, H - 14.0), target_reg=pixel_reg, gap_ratio=0.44)

    # 3. Main SoC text block in upper-center/right using actual default gdstk.text()
    lines = [
        "AS16X: A small 16-bit SoC,",
        "with hardware predication!",
        "AS16 core by Adnan Saad",
        "Made using GF180 PDK.",
        "Taped out on wafer.space run 3.",
        "Dec 2026",
    ]
    for idx, line in enumerate(lines):
        add_clean_vector_text(line, 15.0, (114.0, snap(H - 34.0 - idx * 24.5)), text_reg, align="left")

    # 4. Easter Egg 1: Kilroy 32x32 image at bottom-left
    if kilroy_path:
        add_pixels(kilroy_path, box=(16.0, 16.0, 96.0, 96.0), target_reg=pixel_reg, gap_ratio=0.40, threshold=110)

    # 5. Easter Egg 2: "World's smallest eye test" at bottom-right using actual default gdstk.text()
    eye_chart = [
        ("WORLD'S SMALLEST EYE TEST", 10.8, 43.0),
        ("E F P T O Z L P E D", 10.2, 29.5),
        ("IF YOU CAN READ THIS", 9.8, 16.0),
        ("YOUR SEM IS AMAZING", 9.4, 2.5),
    ]
    for text_str, size, dy in eye_chart:
        add_clean_vector_text(
            text_str,
            size,
            (snap(W - m - 6.0), snap(m + 4.0 + dy)),
            text_reg,
            align="right",
        )

    clean_text = manhattanize_region(text_reg, step_nm=600)
    merged_art = (clean_text + pixel_reg).merged()
    cell.shapes(layer_ids[M4]).insert(merged_art)
    cell.shapes(layer_ids[M5]).insert(merged_art)

    # 6. 5-Layer Rainbow right below the paragraph (0.60 um Manhattan-stepped)
    rb_cx, rb_cy = 245.0, 112.0
    rainbow_metals = [M1, M2, M3, M4, M5]
    band_w = 6.0
    band_step = 8.5
    for idx, metal in enumerate(rainbow_metals):
        r_mid = 38.0 + idx * band_step + (band_w / 2.0)
        n_pts = 96
        pts = [
            (rb_cx + r_mid * math.cos(math.pi * i / n_pts), rb_cy + r_mid * math.sin(math.pi * i / n_pts))
            for i in range(n_pts + 1)
        ]
        arch_path = gdstk.FlexPath(pts, band_w, ends="round", tolerance=0.02)
        arch_reg = manhattanize_region(gdstk_polys_to_region(arch_path.to_polygons()), step_nm=600)
        cell.shapes(layer_ids[metal]).insert(arch_reg)

    return ly


def check(ly):
    """Quick self-check with the same limits as the foundry deck, plus bounds and margin."""
    top = ly.top_cell()
    dbu = ly.dbu
    bb = top.bbox()
    assert (bb.left, bb.bottom, bb.right, bb.top) == (0, 0, int(W / dbu), int(H / dbu)), f"Bounds mismatch: {bb}"

    bad = 0
    for li in ly.layer_indexes():
        info = ly.get_info(li)
        if (info.layer, info.datatype) in (OUTLINE, PMNDMY):
            continue
        is_mtop = (info.layer, info.datatype) == M5
        min_w = 0.44 if is_mtop else 0.28
        min_s = 0.60  # wide-metal spacing (M?.2b / MT.2b), applied everywhere to be safe
        min_a = 0.5625 if is_mtop else 0.1444

        r = db.Region(top.begin_shapes_rec(li)).merged()
        offgrid = sum(1 for poly in r.each() for pt in poly.each_point_hull() if (pt.x % 5 != 0 or pt.y % 5 != 0))
        inner = db.Region(db.Box(*[int(v / dbu) for v in (MARGIN, MARGIN, W - MARGIN, H - MARGIN)]))
        out = r - inner
        w = r.width_check(int(round(min_w / dbu))).count()
        s = r.space_check(int(round(min_s / dbu))).count()
        wide = r.sized(-int(round(15.0 / dbu))).count()
        min_a_dbu = int(round(min_a / (dbu * dbu)))
        small_area = (r - r.with_area(min_a_dbu, 10**15)).count()
        log(
            f"layer {info.layer}/{info.datatype} ({'MetalTop' if is_mtop else 'Metal'}): "
            f"{r.count()} shapes, width<{min_w}: {w}, space<{min_s}: {s}, "
            f"area<{min_a}: {small_area}, offgrid: {offgrid}, "
            f"wider than 30um: {wide}, outside margin: {out.count()}"
        )
        bad += w + s + wide + small_area + offgrid + out.count()
    assert bad == 0, f"self-check FAILED with {bad} problems"
    log("self-check: OK")


# --------------------------------------------------------------------------------------
# foundry DRC deck, run locally on just the art (or a window around it)
# --------------------------------------------------------------------------------------
DRC_TABLES = ["metal1", "metal2", "metal3", "metal4", "metaltop", "mslot", "geom", "dummy_exclude",
              "dummy_metal1", "dummy_metal2", "dummy_metal3", "dummy_metal4", "dummy_metal5"]


DRC_REL = "gf180mcuD/libs.tech/klayout/tech/drc"
# density rules the plain deck reports once at the centre of a lone macro (see foundry_drc)
WHOLE_CELL_DENSITY_RULES = {"DCF.1b", "PL.8", "M1.4", "M2.4", "M3.4", "M4.4", "M5.4", "MT.3"}


def pdk_bases():
    bases = []
    if os.environ.get("PDK_ROOT"):
        bases.append(Path(os.environ["PDK_ROOT"]))
    bases += [ROOT / "gf180mcu", Path.home() / ".ciel"]
    return [b for b in bases if b.exists()]


def find_pdk_drc_file(name):
    """Find libs.tech/klayout/tech/drc/<name> in the PDK (via the gf180mcuD link, or inside ciel/)."""
    for base in pdk_bases():
        direct = base / DRC_REL / name
        if direct.exists():
            return direct
        for p in base.glob(f"**/{DRC_REL}/{name}"):
            return p
    return None


def find_run_drc():
    return find_pdk_drc_file("run_drc.py")


def parse_lyrdb(path):
    """-> list of (rule, center_x_um, center_y_um) from a KLayout report database."""
    import re
    items = []
    num = r"-?\d+(?:\.\d+)?(?:[eE]-?\d+)?"
    for it in ET.parse(path).getroot().iter("item"):
        rule = (it.findtext("category") or "?").strip("'\" ")
        pts = None
        for v in it.iter("value"):
            pts = re.findall(rf"({num}),({num})", v.text or "")
            if pts:
                break
        if pts:
            xs, ys = [float(a) for a, _ in pts], [float(b) for _, b in pts]
            items.append((rule, (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2))
        else:
            items.append((rule, None, None))
    return items


def foundry_drc(gds, topcell, label, ignore_outside=None):
    """Run the PDK's own KLayout DRC on `gds`. Returns the number of violations.

    Uses the PDK's run_drc.py when present, otherwise the plain gf180mcu.drc deck
    (same call as ip/gf180mcu_ws_ip__logo/Makefile).
    ignore_outside: (x0, y0, x1, y1) in um; violations outside it are ignored (cut edges of a clip)."""
    klayout = shutil.which("klayout")
    run_drc = find_run_drc()
    deck = find_pdk_drc_file("gf180mcu.drc")
    if klayout is None or (run_drc is None and deck is None):
        roots = [str(b) for b in pdk_bases()]
        log(f"DRC skipped for {label}: need the klayout application and the PDK deck")
        log(f"  klayout application : {klayout or 'NOT FOUND on PATH'}")
        log(f"  run_drc.py          : {run_drc or 'not found'}")
        log(f"  gf180mcu.drc        : {deck or 'not found'}")
        log(f"  PDK_ROOT            : {os.environ.get('PDK_ROOT', '(unset)')}   searched: {roots or 'nothing exists'}")
        for b in pdk_bases():
            try:
                log(f"  ls {b}: {sorted(x.name for x in b.iterdir())[:20]}")
            except OSError:
                pass
        return 0
    log(f"foundry DRC on {label} ({'run_drc.py' if run_drc else 'gf180mcu.drc'}) ...")
    with tempfile.TemporaryDirectory() as run_dir:
        if run_drc:
            cmd = [sys.executable, str(run_drc), f"--path={gds}", "--variant=D", f"--topcell={topcell}",
                   f"--run_dir={run_dir}", "--mp=4"] + [f"--table={t}" for t in DRC_TABLES]
        else:
            cmd = [klayout, "-b", "-zz", "-r", str(deck), "-rd", f"input={gds}",
                   "-rd", f"report={Path(run_dir) / 'art.lyrdb'}", "-rd", "feol=false", "-rd", "beol=true",
                   "-rd", f"topcell={topcell}"]
        res = subprocess.run(cmd, capture_output=True, text=True)
        items = []
        reports = list(Path(run_dir).glob("*.lyrdb"))
        for rdb in reports:
            items += parse_lyrdb(rdb)
        if not reports:
            log(f"foundry DRC on {label}: FAILED TO RUN (exit {res.returncode}, no report written)")
            for line in (res.stdout + res.stderr).strip().splitlines()[-15:]:
                print(f"      {line}")
            return 1
    if ignore_outside:
        x0, y0, x1, y1 = ignore_outside
        items = [i for i in items if i[1] is None or (x0 <= i[1] <= x1 and y0 <= i[2] <= y1)]
    if topcell == CELL and deck is not None and run_drc is None:
        # The plain gf180mcu.drc deck also runs the density rules. On a lone macro those are reported
        # once, at the centre of the whole cell, and can't be met (no poly/COMP, a sparse top metal).
        # They are chip-level checks: the flow's full-chip DRC excludes density and its density check
        # runs on the finished chip. Only these rules, only at the cell centre, are ignored.
        cx, cy = W / 2, H / 2
        whole = [i for i in items if i[0] in WHOLE_CELL_DENSITY_RULES and i[1] is not None
                 and abs(i[1] - cx) <= 1.0 and abs(i[2] - cy) <= 1.0]
        if whole:
            log(f"foundry DRC on {label}: ignoring {len(whole)} whole-cell density rule(s) "
                f"({', '.join(sorted({i[0] for i in whole}))}) - chip-level checks, not geometry errors")
            items = [i for i in items if i not in whole]
    if not items:
        log(f"foundry DRC on {label}: CLEAN")
        return 0
    log(f"foundry DRC on {label}: {len(items)} VIOLATIONS")
    for rule, n in Counter(r for r, _, _ in items).most_common(12):
        ex = next((f"({x:.0f},{y:.0f})" for r, x, y in items if r == rule and x is not None), "")
        print(f"      {n:6d}  {rule}  e.g. {ex}")
    return len(items)


# --------------------------------------------------------------------------------------
# patching a finished chip GDS
# --------------------------------------------------------------------------------------
FILL_CONTAINERS = ["COMP_FILL", "POLY2_FILL"] + [f"METAL{i}_FILL" for i in range(1, 6)]
DUMMY_LAYERS = [(22, 4), (30, 4), (34, 4), (36, 4), (42, 4), (46, 4), (81, 4)]


def clear_fill(ly, zone):
    """Remove dummy-fill instances overlapping `zone` (Box, dbu). Containers are read out,
    cleared and rebuilt because KLayout instance handles go stale when a cell is edited."""
    import numpy as np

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
            # a single (non-array) instance reports na = nb = 0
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
            if na > nb:  # run along the longer axis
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


def patch_top_gds(art_ly, orig_path, out_path, run_drc=True):
    log(f"Reading {orig_path.name} ({orig_path.stat().st_size / 1e6:.1f} MB)...")
    top_ly = db.Layout()
    top_ly.read(str(orig_path))

    art_cell = top_ly.cell(CELL)
    if art_cell is None:
        probe(orig_path)
        sys.exit(2)
    tops = top_ly.top_cells()
    top = next((t for t in tops if t.name == "chip_top"), tops[0])

    it = top.begin_shapes_rec(top_ly.layer(*OUTLINE))
    it.select_cells([art_cell.cell_index()])
    placed = db.Region(it).merged()
    if placed.is_empty():
        sys.exit(f"{CELL} is not instantiated under {top.name}")
    pb = placed.bbox()
    if (pb.width(), pb.height()) != (int(W / top_ly.dbu), int(H / top_ly.dbu)):
        sys.exit(f"{CELL} in {orig_path.name} is {pb.width() * top_ly.dbu} x {pb.height() * top_ly.dbu} um, "
                 f"expected {W} x {H}; rebuild the macro first")
    log(f"art block at {pb * top_ly.dbu}")

    zone = pb.enlarged(int(6.0 / top_ly.dbu))  # dummy metal must stay 6 um from the PMNDMY marker
    removed = clear_fill(top_ly, zone)
    log(f"removed {removed} dummy fill squares around the block")

    art_cell.clear_shapes()
    art_cell.clear_insts()
    src = art_ly.top_cell()
    scale = db.ICplxTrans(art_ly.dbu / top_ly.dbu)
    for li in art_ly.layer_indexes():
        info = art_ly.get_info(li)
        art_cell.shapes(top_ly.layer(info.layer, info.datatype)).insert(src.shapes(li), scale)

    left = 0
    for l, d in DUMMY_LAYERS:
        li = top_ly.find_layer(l, d)
        if li is not None:
            left += db.Region(top.begin_shapes_rec_overlapping(li, zone)).count()
    assert left == 0, f"{left} dummy shapes still overlap the art zone"

    log(f"Writing {out_path} ...")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    top_ly.write(str(out_path))
    log(f"patched {orig_path} -> {out_path}")

    if not run_drc:
        return 0
    # DRC a window around the block in its real surroundings (fill, power grid, routing)
    margin = int(30.0 / top_ly.dbu)
    win = pb.enlarged(margin)
    clip = db.Layout()
    clip.dbu = top_ly.dbu
    cc = clip.create_cell("art_ctx")
    for li in top_ly.layer_indexes():
        info = top_ly.get_info(li)
        r = db.Region(top.begin_shapes_rec_overlapping(li, win)) & db.Region(win)
        if not r.is_empty():
            cc.shapes(clip.layer(info.layer, info.datatype)).insert(r)
    with tempfile.TemporaryDirectory() as d:
        clip_path = Path(d) / "art_ctx.gds"
        clip.write(str(clip_path))
        inner = pb.enlarged(int(12.0 / top_ly.dbu))   # the clip's cut edges are not real
        n = foundry_drc(clip_path, "art_ctx", "art block in chip context",
                        ignore_outside=tuple(v * top_ly.dbu for v in (inner.left, inner.bottom, inner.right, inner.top)))
    return n


def probe(path, quiet=False):
    """Report whether a chip GDS contains the art macro, where, and with how many shapes."""
    ly = db.Layout()
    ly.read(str(path))
    say = (lambda *_: None) if quiet else print
    tops = [t.name for t in ly.top_cells()]
    say(f"{path}: top cell(s) {tops}, {ly.cells()} cells")
    art = ly.cell(CELL)
    if art is None:
        near = [c.name for c in ly.each_cell() if "art" in c.name.lower()]
        say(f"  NO cell named {CELL}.  cells with 'art' in the name: {near or 'none'}")
        say("  -> the chip build did not include the art macro. Check that the build's netlist has the instance "
            "'art' (chip_top.sv) and that librelane/macros/macros_5v.yaml lists as16x_art.")
        return None
    top = next((t for t in ly.top_cells() if t.name == "chip_top"), ly.top_cells()[0])
    it = top.begin_shapes_rec(ly.layer(*OUTLINE))
    it.select_cells([art.cell_index()])
    placed = db.Region(it).merged()
    if placed.is_empty():
        say(f"  cell {CELL} exists but is not placed under {top.name}")
        return None
    box = placed.bbox()
    say(f"  {CELL} placed at {box * ly.dbu}")
    counts = {}
    for name, lay in (("Metal1", M1), ("Metal2", M2), ("Metal3", M3), ("Metal4", M4), ("Metal5", M5), ("PMNDMY", PMNDMY)):
        li = ly.find_layer(*lay)
        n = 0 if li is None else (db.Region(top.begin_shapes_rec_overlapping(li, box)) & db.Region(box)).count()
        counts[name] = n
    say("  shapes inside the block: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    return counts


# --------------------------------------------------------------------------------------
# the other views of the macro, same layout and format as the other IPs (ip/gf180mcu_ws_ip__*):
#   gds/<cell>.gds  lef/<cell>.lef  lib/<cell>.lib  vh/<cell>.v   (blackbox)
# --------------------------------------------------------------------------------------
IP_DIR = ROOT / "ip" / CELL
LEF_LAYERS = ["Metal1", "Metal2", "Metal3", "Metal4", "Metal5"]


def write_ip_views():
    lef = (
        "VERSION 5.7 ;\n"
        "  NOWIREEXTENSIONATPIN ON ;\n"
        '  DIVIDERCHAR "/" ;\n'
        '  BUSBITCHARS "[]" ;\n'
        f"MACRO {CELL}\n"
        "  CLASS BLOCK ;\n"
        f"  FOREIGN {CELL} ;\n"
        "  ORIGIN 0.000 0.000 ;\n"
        f"  SIZE {W} BY {H} ;\n"
        "  OBS\n"
        + "".join(f"      LAYER {m} ;\n        RECT 0.0 0.0 {W} {H} ;\n" for m in LEF_LAYERS)
        + "  END\n"
        f"END {CELL}\n"
        "END LIBRARY\n"
    )
    lib = (
        f"library ({CELL}) {{\n"
        "  input_threshold_pct_fall: 50.0;\n"
        "  input_threshold_pct_rise: 50.0;\n"
        "  output_threshold_pct_fall: 50.0;\n"
        "  output_threshold_pct_rise: 50.0;\n"
        "  slew_lower_threshold_pct_fall: 20.0;\n"
        "  slew_lower_threshold_pct_rise: 20.0;\n"
        "  slew_upper_threshold_pct_fall: 80.0;\n"
        "  slew_upper_threshold_pct_rise: 80.0;\n"
        "  \n"
        f"  cell ({CELL}) {{\n"
        "  }\n"
        "}\n"
    )
    vh = f"(* blackbox *)\nmodule {CELL};\nendmodule\n"
    for sub, ext, text in (("lef", "lef", lef), ("lib", "lib", lib), ("vh", "v", vh)):
        f = IP_DIR / sub / f"{CELL}.{ext}"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        log(f"wrote {f.relative_to(ROOT)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kilroy", nargs="?", help="image for Kilroy (default: kilroy.png)")
    ap.add_argument("--as16", default=None, help="image for the top-left corner (default: as16.png)")
    ap.add_argument("--orig", default=None, help="finished chip GDS to patch (only patches when given; plain runs never patch)")
    ap.add_argument("--out", default=str(PATCHED_GDS), help="patched chip GDS to write")
    ap.add_argument("--no-drc", action="store_true", help="skip the foundry DRC deck")
    ap.add_argument("--probe", metavar="GDS", help="only report whether GDS contains the art macro, then exit")
    a = ap.parse_args()
    if a.probe:
        sys.exit(0 if probe(Path(a.probe)) else 2)

    log("Drawing art block...")
    art_ly = build_art_layout(Path(a.kilroy) if a.kilroy else DEFAULT_KILROY,
                              Path(a.as16) if a.as16 else DEFAULT_AS16)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    art_ly.write(str(OUT))
    log(f"wrote {OUT}")
    write_ip_views()  # lef / lib / blackbox vh, like the other IPs

    check(art_ly)
    bad = 0 if a.no_drc else foundry_drc(OUT, CELL, "art macro")

    # Patching only happens when --orig is given explicitly (make art-patch). A plain `make art`
    # never looks for or touches a chip GDS: the flow ("Implement the Chip") picks up OUT as a macro.
    if a.orig:
        orig = Path(a.orig)
        if not orig.exists():
            print(f"\n*** NOT PATCHED: {orig} does not exist ***")
            sys.exit(2)
        out = Path(a.out)
        bad += patch_top_gds(art_ly, orig, out, run_drc=not a.no_drc)
        counts = probe(out)
        if not counts or counts["Metal5"] == 0:
            print("\n*** FAILED: the art is NOT in the patched GDS ***")
            sys.exit(2)
        print(f"\nOK: art macro is in {out.resolve()}")
    else:
        log(f"art macro written to {OUT.relative_to(ROOT)}; the flow will implement it")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
