#!/usr/bin/env python3
"""Generate AprilTag calibration targets: exact-size PNG sheets, tiled A4 sheets,
and printable 3MF targets (self-standing two-colour tag, and a flat plate).

Sizes are parameterised by the printer bed so the same script can be re-run for
a different machine.

CRITICAL SIZE DEFINITION
------------------------
For DICT_APRILTAG_36h11 the tag is an 8x8 module grid: a 6x6 data area plus a
one-module black border on every side.  ``cv2.aruco.generateImageMarker`` returns
exactly that 8x8 black square and does NOT include the white quiet zone.

Therefore:
  * ``marker_length`` (the value passed to solvePnP / pose estimation) is the
    edge length of the BLACK SQUARE.
  * The white quiet zone is extra and must be added around it.  AprilTag needs at
    least one module of white on every side; we default to one module
    (= black_square / 8).

Confusing these two is the most common AprilTag calibration error and it scales
every distance you measure by that ratio.

ALWAYS MEASURE THE FINISHED PART with calipers and use the measured black-square
edge as ``marker_length``.  Integer-pixel rounding at a given DPI means the
printed size is never exactly the nominal value (the script prints the achieved
value).

Usage
-----
    python3 make_apriltag_targets.py --list
    python3 make_apriltag_targets.py --bed 320
    python3 make_apriltag_targets.py --bed 350 --tag-mm 272 --ids 0 1 2 3
    python3 make_apriltag_targets.py --tag-mm 480 --tile-a4
"""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import cv2
import numpy as np

DICT = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
MODULES = 8          # 6 data + 1 black border on each side
QUIET_MODULES = 1.0  # AprilTag minimum quiet zone, in modules
RIM_W = 5.0          # route A: width of the raised registration rim

OUT = Path(__file__).resolve().parent


# --------------------------------------------------------------------------
# tag bitmaps
# --------------------------------------------------------------------------
def tag_bitmap(tag_id: int) -> np.ndarray:
    """8x8 boolean module grid (True = black) for ``tag_id``."""
    img = cv2.aruco.generateImageMarker(DICT, int(tag_id), MODULES)
    return (img < 128).reshape(MODULES, MODULES)


def quiet_mm_for(tag_mm: float) -> float:
    return (tag_mm / MODULES) * QUIET_MODULES


def tag_sheet(tag_id: int, tag_mm: float, dpi: int = 300) -> tuple[np.ndarray, float, float]:
    """Render the tag with its quiet zone at an exact physical size.

    Returns (rgb image, sheet_size_mm, achieved_black_square_mm).
    """
    quiet = quiet_mm_for(tag_mm)
    total_mm = tag_mm + 2.0 * quiet
    modules_total = MODULES + 2  # + quiet zone on each side
    module_px = max(1, int(round(total_mm / 25.4 * dpi / modules_total)))
    side_px = module_px * modules_total
    marker_px = module_px * MODULES

    canvas = np.full((side_px, side_px), 255, dtype=np.uint8)
    canvas[module_px:module_px + marker_px, module_px:module_px + marker_px] = \
        cv2.aruco.generateImageMarker(DICT, int(tag_id), marker_px)

    achieved_black = marker_px / dpi * 25.4
    achieved_sheet = side_px / dpi * 25.4
    return cv2.cvtColor(canvas, cv2.COLOR_GRAY2RGB), achieved_sheet, achieved_black


def write_png(path: Path, rgb: np.ndarray, dpi: int) -> None:
    from PIL import Image
    Image.fromarray(rgb).save(path, dpi=(dpi, dpi))


def write_pdf(path: Path, rgb: np.ndarray, dpi: int) -> None:
    """Single-page PDF at the exact physical size.

    Print shops honour an explicit PDF page size far more reliably than a PNG
    whose DPI they may ignore.  Page size = pixels / dpi.
    """
    from PIL import Image
    Image.fromarray(rgb).save(path, "PDF", resolution=float(dpi))


def tile_a4(tag_id: int, tag_mm: float, dpi: int = 300) -> list[tuple[str, np.ndarray]]:
    """Split a large tag across A4 sheets with alignment crosses (10 mm overlap)."""
    quiet = quiet_mm_for(tag_mm)
    total_mm = tag_mm + 2.0 * quiet
    px = int(round(total_mm / 25.4 * dpi))
    img = np.full((px, px), 255, dtype=np.uint8)
    marker_px = int(round(tag_mm / 25.4 * dpi))
    q = (px - marker_px) // 2
    img[q:q + marker_px, q:q + marker_px] = \
        cv2.aruco.generateImageMarker(DICT, int(tag_id), marker_px)

    tile_px = int(round(190.0 / 25.4 * dpi))
    overlap_px = int(round(10.0 / 25.4 * dpi))
    step = tile_px - overlap_px
    sheet_h = int(round(277.0 / 25.4 * dpi))
    cross = cv2.drawMarker(np.zeros((40, 40), np.uint8), (20, 20), 255,
                           cv2.MARKER_CROSS, 30, 2)

    out: list[tuple[str, np.ndarray]] = []
    row = 0
    y = 0
    while y < px:
        col = 0
        x = 0
        while x < px:
            crop = img[y:y + tile_px, x:x + tile_px]
            sheet = np.full((sheet_h, tile_px), 255, dtype=np.uint8)
            h, w = crop.shape
            sheet[:h, :w] = crop
            for (cy, cx) in ((10, 10), (10, w - 50), (h - 50, 10), (h - 50, w - 50)):
                if 0 <= cy < sheet_h - 40 and 0 <= cx < tile_px - 40:
                    sheet[cy:cy + 40, cx:cx + 40] = cross
            out.append((f"r{row}c{col}", cv2.cvtColor(sheet, cv2.COLOR_GRAY2RGB)))
            x += step
            col += 1
        y += step
        row += 1
    return out


# --------------------------------------------------------------------------
# minimal 3MF writer (Core spec, inline base materials)
# --------------------------------------------------------------------------
class Mesh:
    def __init__(self) -> None:
        self.verts: list[tuple[float, float, float]] = []
        self.tris: list[tuple[int, int, int]] = []

    def _v(self, x: float, y: float, z: float) -> int:
        self.verts.append((x, y, z))
        return len(self.verts) - 1

    def box(self, x0: float, x1: float, y0: float, y1: float,
            z0: float, z1: float) -> None:
        x0, x1 = min(x0, x1), max(x0, x1)
        y0, y1 = min(y0, y1), max(y0, y1)
        z0, z1 = min(z0, z1), max(z0, z1)
        v = [self._v(x0, y0, z0), self._v(x1, y0, z0), self._v(x1, y1, z0), self._v(x0, y1, z0),
             self._v(x0, y0, z1), self._v(x1, y0, z1), self._v(x1, y1, z1), self._v(x0, y1, z1)]
        for a, b, c, d in ((0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4),
                           (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
            self.tris.append((v[a], v[b], v[c]))
            self.tris.append((v[a], v[c], v[d]))


def _mesh_xml(m: Mesh) -> str:
    vs = "".join(f'<vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}"/>' for x, y, z in m.verts)
    ts = "".join(f'<triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in m.tris)
    return f"<mesh><vertices>{vs}</vertices><triangles>{ts}</triangles></mesh>"


def write_3mf(path: Path, objects: list[tuple[str, Mesh, int]],
              materials: list[tuple[str, str]]) -> None:
    mats = "".join(f'<base name="{escape(n)}" displaycolor="{c}"/>' for n, c in materials)
    res = [f'<basematerials id="1">{mats}</basematerials>']
    build = []
    for i, (name, mesh, mat) in enumerate(objects):
        oid = i + 2
        res.append(f'<object id="{oid}" type="model" name="{escape(name)}" '
                   f'pid="1" pindex="{mat}">{_mesh_xml(mesh)}</object>')
        build.append(f'<item objectid="{oid}"/>')
    parts = {
        "[Content_Types].xml":
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
            '</Types>',
        "_rels/.rels":
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            '</Relationships>',
        "3D/3dmodel.model":
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<model unit="millimeter" xml:lang="en-US" '
            'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">'
            f'<resources>{"".join(res)}</resources>'
            f'<build>{"".join(build)}</build>'
            '</model>',
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)


# --------------------------------------------------------------------------
# target geometry
#
# Print orientation is always "L profile in the XY plane, extruded in +Z",
# so nothing needs support and layer lines run along the part (strongest).
# To use it, stand the part up: the front face (Z = thickness) then faces the
# robot and the base (Y < 0) lies on the ground.
# --------------------------------------------------------------------------
def black_runs(tag_id: int):
    """Yield (row, col_start, col_end_inclusive) horizontal runs of black modules.

    Emitting one box per run instead of one per cell removes most of the
    coincident internal faces and halves the triangle count.  Adjacent rows still
    share a face, which every slicer unions away.
    """
    bits = tag_bitmap(tag_id)
    for r in range(MODULES):
        c = 0
        while c < MODULES:
            if not bits[r, c]:
                c += 1
                continue
            c0 = c
            while c + 1 < MODULES and bits[r, c + 1]:
                c += 1
            yield r, c0, c
            c += 1


def tag_pads(tag_id: int, tag_mm: float, center_x: float, center_y: float,
             z0: float, z1: float) -> Mesh:
    """Black modules of the tag as raised pads on a face at z0..z1."""
    m = Mesh()
    module = tag_mm / MODULES
    for r, c0, c1 in black_runs(tag_id):
        x0 = center_x - tag_mm / 2.0 + c0 * module
        x1 = center_x - tag_mm / 2.0 + (c1 + 1) * module
        y_top = center_y + tag_mm / 2.0 - r * module   # image row 0 is the top
        m.box(x0, x1, y_top - module, y_top, z0, z1)
    return m


def slot_base(base_mm: float, plate_thickness: float = 5.0,
              slot_clearance: float = 0.6, depth: float = 200.0,
              height: float = 24.0, floor: float = 8.0) -> Mesh:
    """Flat-printing base with a slot that holds the tag plate vertically.

    The slot runs along X, is open at the top and at BOTH X ends, and is centred
    on Y, so the plate may be wider than the base and just overhang.  The two
    rails are tied together by the floor.

    Insert the plate rotated 90 deg about X: its printed top face (the tag) then
    faces -Y, and the plate's lower edge rests ``floor`` mm above the ground.
    That offset is constant; report it, or simply measure the tag height.

    Print flat (footprint base_mm x depth, height <= 25 mm) - no supports.
    """
    m = Mesh()
    q = base_mm / 2.0
    half_slot = (plate_thickness + slot_clearance) / 2.0
    m.box(-q, q, -depth / 2.0, -half_slot, 0.0, height)   # rail, robot side (-Y)
    m.box(-q, q, half_slot, depth / 2.0, 0.0, height)     # rail, far side (+Y)
    m.box(-q, q, -half_slot, half_slot, 0.0, floor)       # slot floor
    return m


def flat_plate(plate_mm: float, tag_mm: float, tag_id: int,
               thickness: float = 5.0, relief: float = 0.6) -> tuple[Mesh, Mesh]:
    """Flat two-colour tag plate (mount it however you like)."""
    white = Mesh()
    q = plate_mm / 2.0
    white.box(-q, q, -q, q, 0.0, thickness)
    black = tag_pads(tag_id, tag_mm, 0.0, 0.0, thickness, thickness + relief)
    return white, black


def black_components(tag_id: int) -> int:
    """Number of 4-connected components in the tag's black module set."""
    bits = tag_bitmap(tag_id)
    seen = np.zeros_like(bits, dtype=bool)
    count = 0
    for i in range(MODULES):
        for j in range(MODULES):
            if not bits[i, j] or seen[i, j]:
                continue
            count += 1
            stack = [(i, j)]
            seen[i, j] = True
            while stack:
                y, x = stack.pop()
                for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                    ny, nx = y + dy, x + dx
                    if 0 <= ny < MODULES and 0 <= nx < MODULES \
                            and bits[ny, nx] and not seen[ny, nx]:
                        seen[ny, nx] = True
                        stack.append((ny, nx))
    return count


def split_target(plate_mm: float, tag_mm: float, tag_id: int,
                 thickness: float = 5.0, sheet: float = 1.6,
                 clearance: float = 0.2) -> tuple[Mesh, Mesh]:
    """NO-PURGE-TOWER design: two single-colour prints, FLUSH when assembled.

    A prime tower exists to hold the purge produced by mid-print filament swaps.
    This design removes the swaps entirely by putting the two colours at
    different heights instead of interleaving them in every layer:

      * WHITE = a slab plus raised white cells.  Every non-black area (the white
        data cells, the quiet zone and the plate margin) is raised to the full
        thickness, so the only recess is exactly the shape of the black pattern.
        The raised islands are tied together by the slab underneath, so this is
        one printable part and no CSG is needed.
      * BLACK = the tag's black modules as a thick sheet of thickness ``sheet``.
        The black set of tag36h11 is a single 4-connected blob (ids 1,2,3), so
        this prints as ONE part and the white cells come out as enclosed holes.

    Drop the black sheet into the pattern-shaped recess.  Its top ends up level
    with the white cells, so there is **no step at any black/white edge** - which
    matters because a step would shade ~1.8 mm of every module edge at the
    camera's ~41 deg grazing view (6 percent of a 29 mm module).

    Two single-material prints -> no filament changes -> no tower.

    Check ``black_components(id)`` first: id 0 has one detached cell.
    """
    white = Mesh()
    black = Mesh()
    q = plate_mm / 2.0
    half = tag_mm / 2.0
    module = tag_mm / MODULES
    z_floor = thickness - sheet
    c = clearance / 2.0

    # --- white: continuous slab, then raise everything that is not black ---
    white.box(-q, q, -q, q, 0.0, z_floor)
    # margin around the tag square (i.e. the quiet zone and beyond)
    white.box(-q, q, half, q, z_floor, thickness)
    white.box(-q, q, -q, -half, z_floor, thickness)
    white.box(-q, -half, -half, half, z_floor, thickness)
    white.box(half, q, -half, half, z_floor, thickness)
    # white data cells inside the tag square
    bits = tag_bitmap(tag_id)
    for r in range(MODULES):
        for col in range(MODULES):
            if bits[r, col]:
                continue
            x0 = -half + col * module
            y_top = half - r * module
            white.box(x0, x0 + module, y_top - module, y_top, z_floor, thickness)

    # --- black: same pattern, thickness `sheet`, inset for assembly clearance ---
    for r, c0, c1 in black_runs(tag_id):
        x0 = -half + c0 * module + c
        x1 = -half + (c1 + 1) * module - c
        y_top = half - r * module - c
        black.box(x0, x1, y_top - module + 2 * c, y_top, 0.0, sheet)
    return white, black


def paper_area_mm(plate_mm: float, rim_w: float = RIM_W) -> float:
    """Side length of the recessed paper area (plate minus the rim on both sides)."""
    return plate_mm - 2.0 * rim_w


def paper_carrier(plate_mm: float, thickness: float = 5.0,
                  rim: float = 0.4, rim_w: float = RIM_W) -> Mesh:
    """Single-mesh, single-material carrier plate for a printed paper tag.

    1. **Print in ONE colour** -> no purge/prime tower, so the plate may use the
       whole bed.  The 3MF carries exactly one object and one material.
    2. A shallow raised rim runs around the plate's outer edge, framing a recessed
       paper area.  Print the tag sheet at ``paper_area_mm()`` and drop it inside:
       the rim is a hard registration stop and protects the paper edge.

    This is the optically best route: matte paper has no specular gloss, no layer
    lines and no dual-colour bleed, all of which hurt detection at distance.
    """
    m = Mesh()
    q = plate_mm / 2.0
    m.box(-q, q, -q, q, 0.0, thickness)                       # plate

    inner = paper_area_mm(plate_mm, rim_w) / 2.0
    z0, z1 = thickness, thickness + rim
    for sign in (1.0, -1.0):                                  # top / bottom bars
        m.box(-q, q, sign * inner, sign * q, z0, z1)
    for sign in (1.0, -1.0):                                  # left / right bars
        m.box(sign * inner, sign * q, -inner, inner, z0, z1)
    return m


def preset(bed_mm: float, tag_mm: float | None, tower_mm: float = 60.0,
           margin_mm: float = 10.0) -> tuple[float, float, float]:
    """Return (colour_plate_mm, plain_plate_mm, tag_mm).

    ``colour_plate_mm`` leaves room on the bed for the purge/prime tower that
    multi-material printing requires; ``plain_plate_mm`` is the single-material
    carrier and may use the whole bed.
    """
    if tag_mm is None:
        plain = round(bed_mm - 2 * margin_mm, 1)
        colour = round(bed_mm - tower_mm - margin_mm, 1)
        tag = round(colour * MODULES / (MODULES + 2 * QUIET_MODULES), 1)
        return colour, plain, tag
    tag = float(tag_mm)
    sheet = tag + 2 * quiet_mm_for(tag)
    colour = round(sheet, 1)                       # route B: no rim
    plain = round(sheet + 2 * RIM_W, 1)            # route A: sheet + rim on both sides
    return colour, plain, round(tag, 1)


# --------------------------------------------------------------------------
def fov_limit_table(calib_path: Path, step_mm: float = 50.0) -> None:
    """Print the tallest tag each camera can show in full, per ground distance.

    A standing tag is limited by the camera's VERTICAL field of view, which is
    very tight at close range on this robot (camera ~11 cm up, steeply pitched).
    Run this before choosing a tag size: a tag taller than the limit is clipped
    and AprilTag will not detect it at all.
    """
    data = np.load(str(calib_path), allow_pickle=False)
    H = np.asarray(data["H"], dtype=np.float64)
    K = np.asarray(data["K"], dtype=np.float64)
    M = np.linalg.inv(K) @ H
    s = float(np.sqrt(np.linalg.norm(M[:, 0]) * np.linalg.norm(M[:, 1])))
    r1, r2, t = M[:, 0] / s, M[:, 1] / s, M[:, 2] / s
    r3 = np.cross(r1, r2)
    R = np.linalg.svd(np.column_stack([r1, r2, r3]))[0] @ \
        np.linalg.svd(np.column_stack([r1, r2, r3]))[2]
    if (K @ (R @ np.array([0.0, 300.0, 0.0]) + t))[2] < 0:   # pick the front sign
        R = R.copy(); R[:, 0] *= -1; R[:, 1] *= -1; t = -t
    height = abs(float(np.dot(np.cross(R[:, 0], R[:, 1]), t))) / 10.0
    w, h = [int(v) for v in np.asarray(data["image_size"]).reshape(-1)[:2]]

    print(f"{calib_path.name}: camera height {height:.1f} cm, image {w}x{h}")
    print(f"{'ground dist':>12} | {'tallest tag that fits':>22}")
    print("-" * 40)
    for dist in np.arange(step_mm * 3, 3001.0, step_mm):
        best = 0.0
        for z in np.arange(0.0, 900.0, 1.0):
            p = K @ (R @ np.array([0.0, float(dist), float(z)]) + t)
            if p[2] <= 0:
                continue
            if 0.0 <= p[1] / p[2] <= h - 1:
                best = z
        print(f"{dist:>9.0f} mm | {best:>19.0f} mm")


# --------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--calib", type=Path, default=None,
                    help="path to a CalibrationData*.npz: print the tallest tag "
                         "that camera can show in full vs ground distance, then exit")
    ap.add_argument("--bed", type=float, default=320.0, help="square bed size, mm")
    ap.add_argument("--tower-mm", type=float, default=60.0,
                    help="bed space to reserve for the purge/prime tower "
                         "(multi-material). Default 60 mm; single-material needs none.")
    ap.add_argument("--tag-mm", type=float, default=None,
                    help="black-square edge in mm (overrides the --bed preset)")
    ap.add_argument("--ids", type=int, nargs="+", default=[0, 1, 2, 3])
    ap.add_argument("--dpi", type=int, default=300)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--tile-a4", action="store_true")
    ap.add_argument("--sheet-mm", type=float, default=1.6,
                    help="thickness of the black sheet in route C (the split, "
                         "no-purge-tower design). 1.6 mm = 8 layers; below ~1.2 mm "
                         "a 200 mm+ sheet warps.")
    ap.add_argument("--base-mm", type=float, default=None,
                    help="outer size of the physical target board the slot base must "
                         "hold, mm. Use this when a vendor supplies the board at a "
                         "given outer size (e.g. --base-mm 185 for a 185 mm板) instead "
                         "of the default carrier-plate size (sheet + 2*RIM_W).")
    ap.add_argument("--no-3mf", action="store_true")
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()

    if args.calib is not None:
        fov_limit_table(args.calib)
        return

    if args.list:
        print_range_table()
        return

    args.out.mkdir(parents=True, exist_ok=True)
    colour_mm, plain_mm, colour_tag_mm = preset(args.bed, args.tag_mm, args.tower_mm)
    # the paper route uses the full-size carrier, so its tag is the largest one
    area_mm = paper_area_mm(plain_mm)
    paper_tag_mm = (round(colour_tag_mm, 1) if args.tag_mm is not None
                    else round(area_mm * MODULES / (MODULES + 2 * QUIET_MODULES), 1))
    sheet_mm_nom = round(paper_tag_mm + 2 * quiet_mm_for(paper_tag_mm), 1)

    print(f"bed {args.bed:.0f} mm, prime tower reserved {args.tower_mm:.0f} mm")
    print(f"  route A (paper, single material, NO tower):")
    print(f"    carrier {plain_mm:.1f} mm | recessed paper area {area_mm:.1f} mm "
          f"| tag black square {paper_tag_mm:.1f} mm")
    print(f"  route B (two-colour filament, NEEDS tower):")
    print(f"    plate {colour_mm:.1f} mm | tag black square {colour_tag_mm:.1f} mm "
          f"| quiet zone {quiet_mm_for(colour_tag_mm):.1f} mm")
    print(f"  route A module {paper_tag_mm / MODULES:.2f} mm | "
          f"marker_length = {paper_tag_mm:.1f} mm (NOT {sheet_mm_nom:.1f} mm)")
    print(f"  route B module {colour_tag_mm / MODULES:.2f} mm | "
          f"marker_length = {colour_tag_mm:.1f} mm (NOT {colour_mm:.1f} mm)")
    if args.tower_mm > 0:
        print(f"  NOTE: route B's plate is {plain_mm - colour_mm:.0f} mm smaller than the "
              f"bed allows so the purge tower fits beside it; route A needs no tower.")

    for tid in args.ids:
        rgb, sheet_mm, achieved = tag_sheet(tid, paper_tag_mm, args.dpi)
        p = args.out / (f"tag36h11_id{tid:02d}_black{paper_tag_mm:.0f}mm"
                        f"_sheet{sheet_mm:.0f}mm.png")
        write_png(p, rgb, args.dpi)
        write_pdf(p.with_suffix(".pdf"), rgb, args.dpi)
        print(f"  {p.name} + .pdf: {rgb.shape[1]}px @{args.dpi}dpi -> sheet "
              f"{sheet_mm:.1f} mm, black square {achieved:.2f} mm  <-- use MEASURED value")

    if args.tile_a4:
        for name, sheet in tile_a4(args.ids[0], paper_tag_mm, args.dpi):
            write_png(args.out / f"tile_id{args.ids[0]:02d}_{name}.png", sheet, args.dpi)
        print(f"  wrote tiled A4 sheets for id{args.ids[0]:02d}")

    if args.no_3mf:
        return

    # --- route A: single-material carrier for a printed paper tag (no tower) ---
    carrier = paper_carrier(plain_mm)
    p = args.out / f"apriltag_carrier_{plain_mm:.0f}mm.3mf"
    write_3mf(p, [("carrier", carrier, 0)], [("White", "#F2F2F2FF")])
    print(f"  {p.name}: carrier {len(carrier.tris)} tris, 1 object / 1 material "
          f"(no purge tower needed)")

    # --- route B: two-colour plate, sized to leave tower room ---
    w, b = flat_plate(colour_mm, colour_tag_mm, args.ids[0])
    p = args.out / f"apriltag_plate_{colour_mm:.0f}mm_id{args.ids[0]:02d}.3mf"
    write_3mf(p, [("plate", w, 0), ("tag", b, 1)],
              [("White", "#F2F2F2FF"), ("Black", "#101010FF")])
    print(f"  {p.name}: plate {len(w.tris)} tris + tag {len(b.tris)} tris "
          f"(needs a prime tower beside it)")

    # --- route C: split two-piece, single-colour each -> NO purge tower ---
    split_id = args.ids[0]
    if black_components(split_id) > 1:
        split_id = next((i for i in args.ids if black_components(i) == 1), split_id)
    w, b = split_target(plain_mm, paper_tag_mm, split_id, sheet=args.sheet_mm)
    p = args.out / f"apriltag_split_white_{plain_mm:.0f}mm.3mf"
    write_3mf(p, [("plate", w, 0)], [("White", "#F2F2F2FF")])
    print(f"  {p.name}: white recessed plate {len(w.tris)} tris, 1 material "
          f"(no purge tower needed)")
    p = args.out / f"apriltag_split_black_id{split_id:02d}.3mf"
    write_3mf(p, [("tag", b, 0)], [("Black", "#101010FF")])
    print(f"  {p.name}: black sheet {len(b.tris)} tris, 1 material, "
          f"{black_components(split_id)} connected piece(s) (no purge tower needed)")
    print(f"  route C uses id{split_id:02d}: single connected black blob, drop into "
          f"the recess - flush and self-aligning")

    # slot base for the target board (slot open at both ends, plate overhangs).
    # --base-mm overrides the default carrier-plate size when a vendor supplies
    # the physical board at a fixed outer size (e.g. 185 mm or 290 mm).
    base_mm = round(args.base_mm if args.base_mm else plain_mm, 1)
    base = slot_base(base_mm, plate_thickness=5.0)
    p = args.out / f"apriltag_base_{base_mm:.0f}mm_for_plate{base_mm:.0f}mm.3mf"
    write_3mf(p, [("base", base, 0)],
              [("White", "#F2F2F2FF"), ("Black", "#101010FF")])
    print(f"  {p.name}: base {len(base.tris)} tris | slot 5.6 mm wide, "
          f"plate lower edge sits 8.0 mm above the ground when inserted")


def print_range_table(f_px: float = 204.0) -> None:
    print(f"Xelerators front camera: f = {f_px:.0f} px, 640x480, HFOV ~115 deg")
    print("module_px = f * (tag_mm/8) / dist ; require module_px >= N")
    print("N = px per module: 4 = detection floor, 8 = robust, 10 = comfortable\n")
    hdr = f"{'dist':>7} |" + "".join(f"{'N=' + str(n) + ' tag_mm':>12}" for n in (4, 6, 8, 10))
    print(hdr)
    print("-" * len(hdr))
    for d_mm in (500, 1000, 1500, 2000, 2500, 3000):
        cells = "".join(f"{n * MODULES * d_mm / f_px:>12.0f}" for n in (4, 6, 8, 10))
        print(f"{d_mm / 1000:>6.1f}m |{cells}")
    print()
    for size in (240, 300, 480, 600):
        row = "  ".join(f"{d / 1000:.1f}m:N={f_px * (size / MODULES) / d:.1f}"
                        for d in (1000, 1500, 2000, 3000))
        print(f"tag {size:>3d} mm ->  {row}")


if __name__ == "__main__":
    main()
