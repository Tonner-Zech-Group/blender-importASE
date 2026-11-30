"""ASE force comparison: animated force arrows of several models or methods on selected atoms, and an energy scale
with one marker per source, for a frame series written by ``force_compare_data.write_bundle``.

File > Import > "ASE force comparison (.extxyz)" builds the structure with the add-on's geometry-nodes atoms and
bonds (Blender frame n x step = bundle frame n), one arrow per selected atom and source (colour of the source),
and an energy scale parented to the scene camera: a bar over the range of relative energies, one row per source
with its name and a marker at its energy in the current frame. The sidebar panel (View3D > Sidebar > ASE Forces)
changes arrow scale, mode, reference, energy zero, unit and range; "Apply" redraws arrows and scale from the stored
bundle without re-importing the structure.

Animation: each arrow is an empty at the atom (location and rotation keyed, linear) with a shaft and a head as
children (length keyed), so with frames per step > 1 the arrows interpolate together with the atoms; the
structure's own frame curve is made linear for the same reason. Keys are written in bulk, not one call per key.

Look (defaults after Hendrik Weiske's review, 2026-11-30): arrows in a flat colour (emission, a markup style
independent of the lighting; toon or shaded on request) with the same outline as the atoms; a white energy panel
with a thin separator line. Optionally the arrows and the energy scale render on their own view layer, composited
over the structure, so no atom hides an arrow. Lighting is the scene's: the group's startup file lights through
its world and needs no lamp.
"""
from __future__ import annotations

import os

import bpy
import numpy as np
from bpy_extras.io_utils import ImportHelper

from . import force_compare_data as fcd
from .node_networks.bond_mat import create_bondmat
from .node_networks.compat import alpha_over_sockets, compositor_output, compositor_tree, set_mod_input
from .node_networks.hide_atoms import hide_atoms
from .node_networks.nodes_atoms_and_bonds import atoms_and_bonds, read_structure, set_atoms_node_group
from .node_networks.outline import outline_objects, outline_setup
from .utils import atomcolors

SHAFT_RADIUS = 0.07     # A
HEAD_RADIUS = 0.18      # A
HEAD_LENGTH = 0.35      # A
ATOM_SCALE = 0.66       # display radius = ATOM_SCALE x covalent radius (atoms_and_bonds input Socket_2)
MIN_ARROW = 0.05        # A: shorter arrows are hidden
NAME_MAX = 14           # legend names longer than this are cut
TEXT_COLOR = "#262A31"
PANEL_COLOR = "#FFFFFF"
SEPARATOR_COLOR = "#9AA0A8"   # thin line between the scene and the energy panel
ROLE = "fc_role"        # custom property marking the collections this module owns: comparison, structure,
#                         arrows, scale
LAYER_LABEL = "fc_layer"  # compositor nodes of the arrows-on-top layering


# ── keys, materials, meshes ─────────────────────────────────────────────────────────────────────────────────
_INTERP = {"CONSTANT": 0, "LINEAR": 1, "BEZIER": 2}


def _fcurve(id_, data_path: str, index: int):
    ad = id_.animation_data or id_.animation_data_create()
    if ad.action is None:
        ad.action = bpy.data.actions.new(f"{id_.name}_fc")
    act = ad.action
    if hasattr(act, "fcurve_ensure_for_datablock"):          # layered actions (Blender 4.4+)
        return act.fcurve_ensure_for_datablock(id_, data_path, index=index)
    return act.fcurves.find(data_path, index=index) or act.fcurves.new(data_path, index=index)


def write_keys(id_, data_path: str, index: int, frames, values, interpolation: str = "LINEAR") -> None:
    """Replace the keys of one channel in one go (keyframe_points.add + foreach_set)."""
    fc = _fcurve(id_, data_path, index)
    kp = fc.keyframe_points
    kp.clear()
    kp.add(len(frames))
    co = np.empty(2 * len(frames))
    co[0::2], co[1::2] = frames, values
    kp.foreach_set("co", co)
    try:
        kp.foreach_set("interpolation", [_INTERP[interpolation]] * len(frames))
    except (TypeError, AttributeError, KeyError):
        for k in kp:
            k.interpolation = interpolation
    fc.update()


def all_fcurves(id_) -> list:
    ad = id_.animation_data
    if ad is None or ad.action is None:
        return []
    act = ad.action
    if getattr(act, "layers", None):                         # layered action: the assigned slot's channelbag
        from bpy_extras import anim_utils
        cb = anim_utils.action_get_channelbag_for_slot(act, ad.action_slot)
        return list(cb.fcurves) if cb else []
    return list(getattr(act, "fcurves", []))


def _rgba(hexcol: str) -> tuple:
    h = hexcol.lstrip("#")
    srgb = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb]
    return (*lin, 1.0)


def _material(name: str, hexcol: str, emissive: bool) -> bpy.types.Material:
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    if emissive:      # scale and labels: flat colour, independent of the lighting
        sh = nt.nodes.new("ShaderNodeEmission")
        sh.inputs["Color"].default_value = _rgba(hexcol)
        sh.inputs["Strength"].default_value = 1.0
    else:
        sh = nt.nodes.new("ShaderNodeBsdfPrincipled")
        sh.inputs["Base Color"].default_value = _rgba(hexcol)
        sh.inputs["Roughness"].default_value = 0.4
    nt.links.new(sh.outputs[0], out.inputs["Surface"])
    mat.diffuse_color = _rgba(hexcol)
    return mat


def _arrow_material(name: str, hexcol: str, shading: str) -> bpy.types.Material:
    """'flat': emission, the colour as given whatever the lighting; 'toon': toon shader; 'shaded': principled."""
    if shading != "toon":
        return _material(name, hexcol, emissive=shading == "flat")
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    sh = nt.nodes.new("ShaderNodeBsdfToon")
    sh.inputs["Color"].default_value = _rgba(hexcol)
    nt.links.new(sh.outputs[0], nt.nodes.new("ShaderNodeOutputMaterial").inputs["Surface"])
    mat.diffuse_color = _rgba(hexcol)
    return mat


def _add_outline(objects) -> None:
    """The add-on's outline (the atoms' node group) as a modifier on each object, through the data API: the
    arrows share their meshes, so no material slot is appended (the group sets the outline material itself)."""
    node, mat, ident = outline_setup()
    for ob in objects:
        mod = ob.modifiers.new("fc_outline", "NODES")
        mod.node_group = node
        set_mod_input(mod, ident, mat)


def _cylinder_mesh(name: str, r_base: float, r_top: float, segments: int = 24) -> bpy.types.Mesh:
    """Unit-height cylinder or cone along +z with its base at the origin; smooth sides, flat caps."""
    import bmesh
    me = bpy.data.meshes.get(name)
    if me is not None:
        return me
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segments, radius1=r_base, radius2=r_top,
                          depth=1.0)
    bmesh.ops.translate(bm, verts=bm.verts, vec=(0.0, 0.0, 0.5))
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        p.use_smooth = abs(p.normal.z) < 0.99
    return me


def _panel_mesh() -> bpy.types.Mesh:
    """Unit square in the xy plane with its lower-left corner at the origin (faces the camera along +z)."""
    me = bpy.data.meshes.get("fc_panel_mesh")
    if me is None:
        me = bpy.data.meshes.new("fc_panel_mesh")
        me.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
    return me


def _new_object(name: str, data, coll: bpy.types.Collection, mat=None, parent=None) -> bpy.types.Object:
    ob = bpy.data.objects.new(name, data)
    coll.objects.link(ob)
    if mat is not None:
        if len(ob.data.materials) == 0:
            ob.data.materials.append(mat)
        ob.material_slots[0].link = "OBJECT"
        ob.material_slots[0].material = mat
    if data is not None:
        ob.visible_shadow = False
    ob.parent = parent
    return ob


def _child_collection(parent: bpy.types.Collection, name: str, role: str) -> bpy.types.Collection:
    c = bpy.data.collections.new(name)
    c[ROLE] = role
    parent.children.link(c)
    return c


def _remove_collection(coll: bpy.types.Collection) -> None:
    """Remove a collection with its objects, their actions and text curves (shared meshes stay)."""
    for child in list(coll.children):
        _remove_collection(child)
    for ob in list(coll.objects):
        act = ob.animation_data.action if ob.animation_data else None
        data = ob.data
        bpy.data.objects.remove(ob, do_unlink=True)
        if act is not None and act.users == 0:
            bpy.data.actions.remove(act)
        if isinstance(data, bpy.types.TextCurve) and data.users == 0:
            bpy.data.curves.remove(data)
    bpy.data.collections.remove(coll)


def _children_with_role(coll: bpy.types.Collection, role: str) -> list:
    return [c for c in coll.children if c.get(ROLE) == role]


# ── structure ───────────────────────────────────────────────────────────────────────────────────────────────
def draw_structure(frames, name: str, resolution: int = 16, step: int = 1, outline: bool = True) -> bpy.types.Object:
    """The add-on's geometry-nodes atoms and bonds, positions keyed so Blender frame n x step = frames[n]. With
    step > 1 the structure's frame curve is linear, the same interpolation the arrows use. ``outline`` adds the
    add-on's outline (as its own nodes import does), which keeps white hydrogens visible on a light background."""
    atoms = frames[0]
    atomcolors().setup_materials(atoms, colorbonds=False)
    if len(frames) > 1:
        obj, mesh = read_structure(frames, name, animate=True, frame_interpolation=step)
        if step > 1 and mesh.shape_keys is not None:
            for fc in all_fcurves(mesh.shape_keys):
                if fc.data_path == "eval_time":
                    for k in fc.keyframe_points:
                        k.interpolation = "LINEAR"
                    fc.update()
    else:
        obj, _ = read_structure(atoms, name, animate=False)
    hide_atoms(obj, atoms, modifier="GeometryNodes")
    set_atoms_node_group()
    bondmat = create_bondmat(colorbonds=False, name="_".join(sorted(set(atoms.get_chemical_symbols()))))
    group = atoms_and_bonds(obj, atoms, "GeometryNodes.001", bondmat=bondmat)
    mod = obj.modifiers["GeometryNodes.001"]
    mod.node_group = group
    set_mod_input(mod, "Socket_2", ATOM_SCALE)
    set_mod_input(mod, "Socket_3", 0.1)
    set_mod_input(mod, "Socket_4", resolution)
    if outline:
        outline_objects([obj], modifier="GeometryNodes.002")
    return obj


# ── arrows ──────────────────────────────────────────────────────────────────────────────────────────────────
def draw_arrows(bundle: dict, coll: bpy.types.Collection, tag: str, scale: float, mode: str, ref: int,
                from_surface: bool = True, step: int = 1, gain: float = 1.0, exponent: float = 1.0,
                shading: str = "flat", outline: bool = True) -> int:
    """Per selected atom and source an empty at the atom (location and rotation keyed, linear, quaternion sign
    continuous) with a shaft and a head (length keyed). The tail sits on the drawn atom sphere when
    ``from_surface``; the length is scale x |vector|^exponent (``gain`` magnifies each source's difference to
    the reference in mode 'forces'); arrows shorter than MIN_ARROW are hidden. In mode 'diff' the reference is not
    drawn. ``shading`` 'flat', 'toon' or 'shaded' (`_arrow_material`); ``outline`` adds the atoms' outline.
    Returns the number of arrows."""
    from ase.data import covalent_radii
    vec = fcd.arrow_vectors(bundle["forces"], bundle["atoms"], mode, ref, gain if mode == "forces" else 1.0)
    vec = fcd.scale_vectors(vec, scale, exponent)
    numbers = bundle["frames"][0].get_atomic_numbers()
    positions = np.array([f.positions for f in bundle["frames"]])
    frames = np.arange(len(bundle["frames"]), dtype=float) * step
    shaft_me = _cylinder_mesh("fc_arrow_shaft", SHAFT_RADIUS, SHAFT_RADIUS)
    head_me = _cylinder_mesh("fc_arrow_head", HEAD_RADIUS, 0.0)
    n = 0
    for s, (src, col) in enumerate(zip(bundle["sources"], bundle["colors"])):
        if mode == "diff" and s == ref:
            continue
        mat = _arrow_material(f"fc_{tag}_arrow_{src}", col, shading)
        for k, atom in enumerate(bundle["atoms"]):
            v = vec[s, :, k]
            length = np.linalg.norm(v, axis=1)
            length = np.where(np.isfinite(length), length, 0.0)
            show = length >= MIN_ARROW
            head = np.where(show, np.minimum(HEAD_LENGTH, 0.5 * length), 0.0)
            shaft_len = np.where(show, length - head, 0.0)
            r_atom = ATOM_SCALE * covalent_radii[numbers[atom]] if from_surface else 0.0
            q = fcd.arrow_rotations(v)
            base = f"fc_{tag}_{src}_a{atom}"
            pivot = _new_object(base, None, coll)
            pivot.empty_display_size = 0.2
            pivot.rotation_mode = "QUATERNION"
            shaft = _new_object(f"{base}_shaft", shaft_me, coll, mat, parent=pivot)
            tip = _new_object(f"{base}_head", head_me, coll, mat, parent=pivot)
            if outline:
                _add_outline((shaft, tip))
            shaft.location = (0.0, 0.0, r_atom)
            for i in range(3):
                write_keys(pivot, "location", i, frames, positions[:, atom, i])
            for i in range(4):
                write_keys(pivot, "rotation_quaternion", i, frames, q[:, i])
            on = show.astype(float)
            for i, val in enumerate((on, on, shaft_len)):
                write_keys(shaft, "scale", i, frames, val)
            write_keys(tip, "location", 2, frames, r_atom + shaft_len)
            for i, val in enumerate((on, on, head)):
                write_keys(tip, "scale", i, frames, val)
            n += 1
    return n


# ── energy scale ────────────────────────────────────────────────────────────────────────────────────────────
def _scene_camera(scene, center, radius: float) -> bpy.types.Object:
    from mathutils import Vector
    if scene.camera is not None:
        return scene.camera
    cam = bpy.data.objects.new("fc_camera", bpy.data.cameras.new("fc_camera"))
    scene.collection.objects.link(cam)
    direction = Vector((0.0, -1.0, 0.6)).normalized()
    cam.location = Vector(center) + direction * max(5.0 * radius, 18.0)
    cam.rotation_mode = "QUATERNION"
    cam.rotation_quaternion = (-direction).to_track_quat("-Z", "Y")
    cam.data.shift_y = -0.08          # lift the subject above the energy scale band
    scene.camera = cam
    return cam


def _frame_box(scene, cam: bpy.types.Object, depth: float) -> tuple:
    """(x0, x1, y0, y1) of the visible frame at distance ``depth`` in camera coordinates."""
    corners = cam.data.view_frame(scene=scene)
    xs, ys, z = [c.x for c in corners], [c.y for c in corners], abs(corners[0].z)
    k = depth / z if cam.data.type == "PERSP" else 1.0
    return min(xs) * k, max(xs) * k, min(ys) * k, max(ys) * k


def _text(name: str, body: str, coll, mat, size: float, loc: tuple, align: str, parent) -> bpy.types.Object:
    cu = bpy.data.curves.new(name, type="FONT")
    cu.body = body
    cu.size = size
    cu.align_x = align
    cu.align_y = "CENTER"
    ob = _new_object(name, cu, coll, parent=parent)
    ob.data.materials.append(mat)
    ob.location = loc
    return ob


def _label(v: float, lo: float, hi: float) -> str:
    return f"{v:.0f}" if abs(hi - lo) >= 10 else f"{v:.3g}"


def _lighter(hexcol: str, amount: float = 0.55) -> str:
    h = hexcol.lstrip("#")
    rgb = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(c + (255 - c) * amount):02X}" for c in rgb)


def draw_energy_scale(bundle: dict, coll: bpy.types.Collection, tag: str, scene, rel, lo: float, hi: float,
                      unit: str, step: int = 1, histogram: str = "off", bins: int = 30) -> None:
    """Panel, bar, tick labels, unit, and per source a row with swatch, name and a marker keyed per frame: at its
    value inside the range, at the end pointing outwards when outside it, hidden when the energy is not finite.
    ``histogram`` 'all' adds in each row a histogram of that source's energies over all frames, 'cumulative' one
    over the frames up to the current frame (bars keyed per frame); both scaled to the source's final maximum."""
    pos = np.array([f.positions for f in bundle["frames"]])[:, bundle["atoms"]].reshape(-1, 3)
    cam = _scene_camera(scene, pos.mean(axis=0), float(np.ptp(pos, axis=0).max() or 5.0))
    depth = max(cam.data.clip_start * 1.5, 0.01)       # just past the near clip plane, in front of everything
    x0, x1, y0, y1 = _frame_box(scene, cam, depth)
    w, h = x1 - x0, y1 - y0
    z = -depth
    textmat = _material("fc_text", TEXT_COLOR, emissive=True)
    names = [n if len(n) <= NAME_MAX else n[:NAME_MAX - 1] + "…" for n in bundle["sources"]]
    n_src = len(names)
    size = 0.028 * h
    row_h = 0.035 * h
    bar_y = y0 + 0.06 * h
    bx0 = x0 + max(0.22 * w, 0.06 * w + 0.6 * size * max(len(n) for n in names) + 0.03 * w)
    bx1 = x1 - 0.12 * w
    panel = _new_object(f"fc_{tag}_scale_panel", _panel_mesh(), coll, _material("fc_panel", PANEL_COLOR, True),
                        parent=cam)
    panel.location = (x0 - 0.05 * w, y0 - 0.05 * h, z - 0.005 * depth)   # just behind, past the frame edges
    panel.scale = (1.1 * w, bar_y + (n_src + 0.8) * row_h - y0 + 0.05 * h, 1.0)
    line = _new_object(f"fc_{tag}_scale_separator", _panel_mesh(), coll,
                       _material("fc_separator", SEPARATOR_COLOR, True), parent=cam)
    line.location = (panel.location.x, panel.location.y + panel.scale.y - 0.0015 * h, z - 0.003 * depth)
    line.scale = (panel.scale.x, 0.0015 * h, 1.0)
    bar = _new_object(f"fc_{tag}_scale_bar", _cylinder_mesh("fc_scale_bar_mesh", 1.0, 1.0, 8), coll, textmat,
                      parent=cam)
    bar.rotation_euler = (0.0, np.pi / 2, 0.0)
    bar.location = (bx0, bar_y, z)
    bar.scale = (0.0025 * h, 0.0025 * h, bx1 - bx0)
    _text(f"fc_{tag}_scale_lo", _label(lo, lo, hi), coll, textmat, size, (bx0, bar_y - 0.03 * h, z), "CENTER", cam)
    _text(f"fc_{tag}_scale_hi", _label(hi, lo, hi), coll, textmat, size, (bx1, bar_y - 0.03 * h, z), "CENTER", cam)
    t0, _ = fcd.scale_position(0.0, lo, hi)
    if lo < 0.0 < hi and 0.08 < t0 < 0.92:              # a zero label close to an end would collide with it
        _text(f"fc_{tag}_scale_zero", "0", coll, textmat, size, (bx0 + t0 * (bx1 - bx0), bar_y - 0.03 * h, z),
              "CENTER", cam)
    _text(f"fc_{tag}_scale_unit", unit, coll, textmat, size, (bx1 + 0.02 * w, bar_y, z), "LEFT", cam)
    marker_me = _cylinder_mesh("fc_marker_mesh", 1.0, 0.0, 3)
    frames = np.arange(rel.shape[1], dtype=float) * step
    # cone tip along local +z; down (inside the range), right (above), left (below)
    turn = {0: (np.pi / 2, 0.0, 0.0), 1: (0.0, np.pi / 2, 0.0), -1: (0.0, -np.pi / 2, 0.0)}
    for s, (src, name, col) in enumerate(zip(bundle["sources"], names, bundle["colors"])):
        y = bar_y + (n_src - s) * row_h
        mat = _material(f"fc_{tag}_label_{src}", col, emissive=True)
        _text(f"fc_{tag}_name_{src}", name, coll, textmat, size, (x0 + 0.06 * w, y, z), "LEFT", cam)
        sw = _new_object(f"fc_{tag}_swatch_{src}", _panel_mesh(), coll, mat, parent=cam)
        sw.location = (x0 + 0.035 * w, y - 0.35 * size, z)
        sw.scale = (0.7 * size, 0.7 * size, 1.0)
        m = _new_object(f"fc_{tag}_marker_{src}", marker_me, coll, mat, parent=cam)
        m.location = (bx0, y + 0.011 * h, z)
        placed = [fcd.scale_position(v, lo, hi) for v in rel[s]]
        xs = np.array([bx0 + (t if t is not None else 0.0) * (bx1 - bx0) for t, _ in placed])
        visible = np.array([t is not None for t, _ in placed], dtype=float)
        write_keys(m, "location", 0, frames, xs)
        if histogram != "off":
            cum = fcd.histograms(rel[s:s + 1], lo, hi, bins, cumulative=True)[0]      # (n_frames, bins)
            top = cum[-1].max() or 1.0
            hmat = _material(f"fc_{tag}_hist_{src}", _lighter(col), emissive=True)
            bw = (bx1 - bx0) / bins
            base_y, full = y - 0.45 * row_h, 0.8 * row_h
            for j in range(bins):
                if cum[-1, j] == 0:
                    continue
                bar_j = _new_object(f"fc_{tag}_hist_{src}_{j:03d}", _panel_mesh(), coll, hmat, parent=cam)
                bar_j.location = (bx0 + (j + 0.05) * bw, base_y, z - 0.002 * depth)   # behind the marker
                bar_j.scale = (0.9 * bw, full * cum[-1, j] / top, 1.0)
                if histogram == "cumulative":
                    write_keys(bar_j, "scale", 1, frames, full * cum[:, j] / top, "CONSTANT")
        for i, ang in enumerate(zip(*[turn[side] for _, side in placed])):
            write_keys(m, "rotation_euler", i, frames, np.array(ang), "CONSTANT")
        for i, size_i in enumerate((0.012 * h, 0.012 * h, 0.022 * h)):
            write_keys(m, "scale", i, frames, visible * size_i, "CONSTANT")


# ── build and settings ──────────────────────────────────────────────────────────────────────────────────────
def _sources(coll) -> list:
    return fcd._decode(coll.get("fc_sources", "")) if coll is not None and coll.get("fc_sources") else []


def prepare(coll: bpy.types.Collection, st) -> tuple:
    """Everything that can fail, before anything is removed: (bundle, ref index, rel energies, lo, hi, render
    range).
    Raises ValueError with a message for the user."""
    path = coll.get("fc_bundle")
    if not path or not os.path.isfile(bpy.path.abspath(path)):
        raise ValueError(f"bundle file {path!r} not found - re-import it")
    bundle = fcd.read_bundle(bpy.path.abspath(path))
    if st.reference not in bundle["sources"]:
        raise ValueError(f"reference {st.reference!r} is not a source of this bundle")
    ref = bundle["sources"].index(st.reference)
    if not 0 <= st.ref_frame < len(bundle["frames"]):
        raise ValueError(f"reference frame {st.ref_frame} outside 0..{len(bundle['frames']) - 1} (bundle frames)")
    rel = fcd.relative_energies(bundle["energies"], st.energy_zero.lower(), st.ref_frame, ref, st.fixed_energy,
                                st.unit)
    lo, hi = fcd.energy_range(rel, st.range_mode.lower(), st.range_min, st.range_max)
    rrange = fcd.parse_render_range(st.render_range, len(bundle["frames"]))
    return bundle, ref, rel, lo, hi, rrange


def build_overlay(context, coll: bpy.types.Collection) -> dict:
    """(Re)draw arrows and energy scale of one comparison with the scene's current settings; only the active
    comparison's scale is shown. Raises ValueError (nothing changed) when the settings do not fit the bundle."""
    st = context.scene.fc_settings
    bundle, ref, rel, lo, hi, rrange = prepare(coll, st)
    for role in ("arrows", "scale"):
        for old in _children_with_role(coll, role):
            _remove_collection(old)
    tag = coll.get("fc_tag", coll.name)
    step = int(coll.get("fc_step", 1))
    arrows = _child_collection(coll, f"fc_arrows_{tag}", "arrows")
    diff = st.mode == "DIFF"
    n = draw_arrows(bundle, arrows, tag, st.diff_scale if diff else st.arrow_scale, st.mode.lower(), ref,
                    st.from_surface, step, st.gain, st.exponent, st.arrow_shading.lower(), st.arrow_outline)
    if st.show_scale:
        scale = _child_collection(coll, f"fc_scale_{tag}", "scale")
        draw_energy_scale(bundle, scale, tag, context.scene, rel, lo, hi, st.unit, step, st.histogram.lower(),
                          st.hist_bins)
    start, end, every = rrange
    context.scene.frame_start, context.scene.frame_end = start * step, end * step
    # step 1 renders every timeline frame (interpolated ones included); a larger step every n-th bundle frame
    context.scene.frame_step = 1 if every == 1 else every * step
    for other in bpy.data.collections:                 # one scale on screen: the active comparison's
        if other.get(ROLE) == "scale":
            mine = other.name in {c.name for c in coll.children}
            other.hide_viewport = other.hide_render = not mine
    layer_on_top(context.scene, coll, st.arrows_on_top)
    return {"arrows": n, "range": (lo, hi) if st.show_scale else None, "sources": bundle["sources"]}


def _walk(layer_collection):
    for child in layer_collection.children:
        yield child
        yield from _walk(child)


def _contains(coll: bpy.types.Collection, targets: list) -> bool:
    return coll in targets or any(_contains(c, targets) for c in coll.children)


def _structure_collection(coll: bpy.types.Collection) -> bpy.types.Collection:
    """The comparison's structure in a child collection of its own (created on first use, moving the objects
    an import put straight into the comparison), so a view layer can leave it out."""
    kids = _children_with_role(coll, "structure")
    sub = kids[0] if kids else _child_collection(coll, f"fc_structure_{coll.get('fc_tag', coll.name)}", "structure")
    for ob in list(coll.objects):
        sub.objects.link(ob)
        coll.objects.unlink(ob)
    return sub


def layer_on_top(scene, coll: bpy.types.Collection, on: bool) -> None:
    """``on``: render the comparison's arrows and energy scale on a view layer of their own and alpha-over it onto
    a layer with everything else, so no atom hides an arrow. Film > Transparent is switched on. Blender 5: the
    scene gets a compositing tree of its own while this is on, and its own tree back when it is switched off;
    Blender 4 has one tree per scene, which is rebuilt (with a warning if it held other nodes). The first view
    layer keeps showing everything in the viewport and is taken out of the render. ``off``: undo all that."""
    names = (f"{scene.name}_fc_scene", f"{scene.name}_fc_overlay")
    base = scene.view_layers[0]
    legacy = hasattr(scene, "node_tree")                          # Blender 4: Scene.node_tree
    if not on:
        if not any(scene.view_layers.get(n) is not None and scene.view_layers[n].use for n in names):
            return
        for n in names:
            if scene.view_layers.get(n) is not None:
                scene.view_layers[n].use = False
        base.use = True
        scene.render.film_transparent = bool(scene.get("fc_prev_film_transparent", scene.render.film_transparent))
        if legacy:
            tree = scene.node_tree
            for node in [n for n in tree.nodes if n.label == LAYER_LABEL]:
                tree.nodes.remove(node)
            if not tree.nodes:
                scene.use_nodes = False
        else:
            scene.compositing_node_group = bpy.data.node_groups.get(scene.get("fc_prev_compositor", ""))
        return
    _structure_collection(coll)
    top = [c for c in coll.children if c.get(ROLE) in ("arrows", "scale")]
    layers = []
    for n in names:
        vl = scene.view_layers.get(n) or scene.view_layers.new(n)
        vl.use = True
        layers.append(vl)
    for lc in _walk(layers[0].layer_collection):                 # everything but this comparison's overlay
        lc.exclude = lc.collection in top
    for lc in _walk(layers[1].layer_collection):                 # only the overlay (and the collections above it)
        lc.exclude = not _contains(lc.collection, top)
    loose = [ob.name for ob in scene.collection.objects if ob.type in {"MESH", "CURVE", "FONT", "VOLUME"}]
    if loose:
        print("force comparison: objects straight in the scene collection render on both layers: " + ", ".join(loose))
    if base.use:                                                 # first switch-on: remember what to restore
        scene["fc_prev_film_transparent"] = scene.render.film_transparent
    base.use = False
    scene.render.film_transparent = True
    if legacy:
        tree = compositor_tree(scene)
        foreign = [n.name for n in tree.nodes if n.label != LAYER_LABEL
                   and n.bl_idname not in ("CompositorNodeRLayers", "CompositorNodeComposite")]
        if foreign:
            print("force comparison: WARNING the compositor tree is rebuilt for the arrow layer; removed: "
                  + ", ".join(foreign))
    else:
        prev = scene.compositing_node_group
        if prev is not None and prev.get(ROLE) != "layers":
            scene["fc_prev_compositor"] = prev.name
            prev.use_fake_user = True                            # kept while unassigned
        name = f"fc_layers_{scene.name}"
        tree = bpy.data.node_groups.get(name) or bpy.data.node_groups.new(name, "CompositorNodeTree")
        tree[ROLE] = "layers"
        scene.compositing_node_group = tree
    for node in list(tree.nodes):
        tree.nodes.remove(node)
    below, above = (tree.nodes.new("CompositorNodeRLayers") for _ in range(2))
    over = tree.nodes.new("CompositorNodeAlphaOver")
    for node, vl, y in ((below, layers[0], 0), (above, layers[1], -300)):
        node.scene, node.layer, node.location = scene, vl.name, (-400, y)
    background, foreground, factor = alpha_over_sockets(over)
    factor.default_value = 1.0
    tree.links.new(below.outputs["Image"], background)
    tree.links.new(above.outputs["Image"], foreground)
    output, image_socket = compositor_output(tree)
    output.location = (200, 0)
    tree.links.new(over.outputs["Image"], image_socket)
    for node in tree.nodes:
        node.label = LAYER_LABEL


_ENUM_CACHE: list = []


def _reference_items(self, context):
    names = _sources(self.active) or ["(none)"]
    _ENUM_CACHE[:] = [(n, n, f"source {n}") for n in names]     # Blender needs the strings kept alive
    return _ENUM_CACHE


def _is_comparison(self, coll) -> bool:
    return coll.get(ROLE) == "comparison"


class FCSettings(bpy.types.PropertyGroup):
    active: bpy.props.PointerProperty(name="Comparison", type=bpy.types.Collection, poll=_is_comparison,
                                      description="The imported comparison the panel acts on")
    arrow_scale: bpy.props.FloatProperty(name="Arrow scale (A per eV/A)", default=2.0, min=0.0,
                                         description="Arrow length per force; arrows below 0.05 A are hidden")
    diff_scale: bpy.props.FloatProperty(name="Difference scale (A per eV/A)", default=10.0, min=0.0,
                                        description="Arrow length per force difference, used in Difference mode")
    gain: bpy.props.FloatProperty(name="Difference gain", default=1.0, min=0.0,
                                  description="Forces mode: each arrow = reference + gain x (source - reference); "
                                              "1 shows the true forces, > 1 magnifies the disagreement")
    exponent: bpy.props.FloatProperty(name="Length exponent", default=1.0, min=0.05, max=2.0,
                                      description="Arrow length = scale x |F|^exponent; < 1 compresses long arrows "
                                                  "so short ones stay visible (1 = linear)")
    from_surface: bpy.props.BoolProperty(name="Arrows from atom surface", default=True,
                                         description="Start arrows on the drawn atom sphere, not at its centre")
    arrow_shading: bpy.props.EnumProperty(name="Arrow shading", items=[
        ("FLAT", "Flat", "Emission: the source colour whatever the lighting (markup style)"),
        ("TOON", "Toon", "Toon shader: flat bands of light and shade"),
        ("SHADED", "Shaded", "Principled shader, lit like the atoms")], default="FLAT")
    arrow_outline: bpy.props.BoolProperty(name="Outline arrows", default=True,
                                          description="The atoms' outline around shafts and heads")
    arrows_on_top: bpy.props.BoolProperty(name="Arrows on top (render)", default=False,
                                          description="Render arrows and energy scale on their own view layer, "
                                                      "composited over the structure, so no atom hides an arrow. "
                                                      "Switches Film > Transparent on and rebuilds the compositor")
    mode: bpy.props.EnumProperty(name="Arrows", items=[
        ("FORCES", "Forces", "Each source's own force"),
        ("DIFF", "Difference", "Each source minus the reference source (reference not drawn)")], default="FORCES")
    reference: bpy.props.EnumProperty(name="Reference source", items=_reference_items)
    energy_zero: bpy.props.EnumProperty(name="Energy zero", items=[
        ("OWN_FRAME", "Own, at reference frame", "Each source minus its own energy at the reference frame"),
        ("REF_METHOD", "Reference method", "Every source minus the reference source's energy at the reference frame"),
        ("FIXED", "Fixed value", "Every source minus a fixed energy (eV)")], default="OWN_FRAME")
    ref_frame: bpy.props.IntProperty(name="Reference frame (bundle)", default=0, min=0,
                                     description="Index in the bundle, not the timeline frame (timeline = index x step)")
    fixed_energy: bpy.props.FloatProperty(name="Fixed energy (eV)", default=0.0)
    unit: bpy.props.EnumProperty(name="Unit", items=[("kJ/mol", "kJ/mol", ""), ("eV", "eV", "")], default="kJ/mol")
    range_mode: bpy.props.EnumProperty(name="Range", items=[
        ("AUTO", "Automatic", "All frames and sources, widened to round numbers"),
        ("FIXED", "Fixed", "Range set below, in the display unit")], default="AUTO")
    range_min: bpy.props.FloatProperty(name="Min (display unit)", default=-50.0)
    range_max: bpy.props.FloatProperty(name="Max (display unit)", default=50.0)
    show_scale: bpy.props.BoolProperty(name="Energy scale", default=True)
    histogram: bpy.props.EnumProperty(name="Histogram", items=[
        ("OFF", "Off", "No histogram"),
        ("ALL", "All frames", "Each source's energies over all frames, in its row"),
        ("CUMULATIVE", "Up to current frame", "Each source's energies over the frames up to the current one")],
        default="OFF")
    hist_bins: bpy.props.IntProperty(name="Histogram bins", default=30, min=3, max=200)
    render_range: bpy.props.StringProperty(name="Render frames (bundle)", default="",
                                           description="start-end[:step] in bundle frames, e.g. 10-40:2; empty = all. "
                                                       "Sets the scene's frame range and step; the timeline keeps "
                                                       "every frame")


class ImportForceComparison(bpy.types.Operator, ImportHelper):
    """Import a force-comparison bundle (extended XYZ written by force_compare_data.write_bundle)"""
    bl_idname = "import_mesh.ase_force_comparison"
    bl_label = "Import ASE force comparison"
    bl_options = {"REGISTER", "UNDO"}
    filename_ext = ".extxyz"
    filter_glob: bpy.props.StringProperty(default="*.extxyz;*.xyz", options={"HIDDEN"})
    # the file dialog fills directory + files (several bundles at once); a script may pass either form
    directory: bpy.props.StringProperty(subtype="DIR_PATH", options={"HIDDEN", "SKIP_SAVE"})
    files: bpy.props.CollectionProperty(type=bpy.types.OperatorFileListElement, options={"HIDDEN", "SKIP_SAVE"})
    resolution: bpy.props.IntProperty(name="Atom resolution", default=16, min=4)
    outline: bpy.props.BoolProperty(name="Outline atoms", default=True,
                                    description="The add-on's outline around atoms and bonds (keeps H visible)")
    frame_step: bpy.props.IntProperty(name="Frames per step", default=1, min=1,
                                      description="Timeline frames between bundle frames; > 1 interpolates "
                                                  "(e.g. for a few NEB images or DFT frames)")

    def execute(self, context):
        paths = [os.path.join(self.directory, f.name) for f in self.files] if self.files and self.directory \
            else [self.filepath]
        st, done = context.scene.fc_settings, 0
        for path in paths:
            try:
                meta = fcd.read_metadata(path)
                bundle = fcd.read_bundle(path)
            except (OSError, ValueError, KeyError) as exc:
                self.report({"ERROR"}, f"{os.path.basename(path)}: {exc}")
                continue
            name = os.path.splitext(os.path.basename(path))[0]
            coll = bpy.data.collections.new(f"fc_{name}")
            coll[ROLE] = "comparison"
            coll["fc_tag"] = coll.name                 # stable even if the user renames the collection later
            coll["fc_bundle"] = os.path.abspath(path)
            coll["fc_step"] = self.frame_step
            coll["fc_sources"] = fcd._encode(meta["sources"])
            context.scene.collection.children.link(coll)
            context.view_layer.active_layer_collection = context.view_layer.layer_collection.children[coll.name]
            draw_structure(bundle["frames"], f"fc_structure_{name}", self.resolution, self.frame_step,
                           self.outline)
            st.active = coll
            st.reference = meta["sources"][0]
            st.ref_frame = min(st.ref_frame, len(bundle["frames"]) - 1)
            rr = meta["render_range"]
            st.render_range = f"{rr[0]}-{rr[1]}:{rr[2]}" if rr else ""
            try:
                info = build_overlay(context, coll)
            except ValueError as exc:
                self.report({"ERROR"}, f"{name}: {exc}")
                continue
            done += 1
            self.report({"INFO"}, f"{name}: {len(bundle['frames'])} frames, sources {', '.join(info['sources'])}")
        return {"FINISHED"} if done else {"CANCELLED"}


class ApplyForceComparison(bpy.types.Operator):
    """Redraw arrows and energy scale of the active comparison with the current settings"""
    bl_idname = "ase.force_comparison_apply"
    bl_label = "Apply"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        coll = context.scene.fc_settings.active
        if coll is None:
            self.report({"ERROR"}, "no force comparison selected")
            return {"CANCELLED"}
        try:
            build_overlay(context, coll)
        except (ValueError, OSError) as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        return {"FINISHED"}


class VIEW3D_PT_force_comparison(bpy.types.Panel):
    bl_label = "ASE Forces"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASE Forces"

    def draw(self, context):
        st, lay = context.scene.fc_settings, self.layout
        lay.prop(st, "active")
        if st.active is not None:
            lay.label(text="Sources: " + ", ".join(_sources(st.active)))
        for p in ("arrow_scale", "diff_scale", "gain", "exponent", "from_surface", "arrow_shading",
                  "arrow_outline", "arrows_on_top", "mode", "reference",
                  "energy_zero", "ref_frame", "fixed_energy", "unit", "range_mode", "range_min", "range_max",
                  "show_scale", "histogram", "hist_bins", "render_range"):
            lay.prop(st, p)
        lay.operator(ApplyForceComparison.bl_idname)


CLASSES = (FCSettings, ImportForceComparison, ApplyForceComparison, VIEW3D_PT_force_comparison)


def menu_func_import(self, context):
    self.layout.operator(ImportForceComparison.bl_idname, text="ASE force comparison (.extxyz)")


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.fc_settings = bpy.props.PointerProperty(type=FCSettings)
    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)


def unregister():
    bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    del bpy.types.Scene.fc_settings
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
