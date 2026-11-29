"""ASE force comparison: animated force arrows of several models or methods on selected atoms, and an energy scale
with one marker per source, for a frame series written by ``force_compare_data.write_bundle``.

File > Import > "ASE force comparison (.extxyz)" builds the structure with the add-on's geometry-nodes atoms and
bonds (Blender frame n = bundle frame n), one arrow per selected atom and source (colour of the source, keyframed
per frame), and an energy scale parented to the scene camera: a bar from the lowest to the highest relative energy,
one row per source with its name and a marker at its energy in the current frame. The sidebar panel
(View3D > Sidebar > ASE Forces) changes arrow scale, mode, reference, energy zero, unit and range; "Apply" rebuilds
arrows and scale from the stored bundle without re-importing the structure.
"""
from __future__ import annotations

import os

import bpy
import numpy as np
from bpy_extras.io_utils import ImportHelper
from mathutils import Vector

from . import force_compare_data as fcd
from .node_networks.bond_mat import create_bondmat
from .node_networks.hide_atoms import hide_atoms
from .node_networks.nodes_atoms_and_bonds import atoms_and_bonds, read_structure, set_atoms_node_group
from .utils import atomcolors

SHAFT_RADIUS = 0.07     # A
HEAD_RADIUS = 0.18      # A
HEAD_LENGTH = 0.35      # A
ATOM_SCALE = 0.66       # display radius = ATOM_SCALE x covalent radius (the atoms_and_bonds default, Socket_2)
MIN_ARROW = 0.05        # A: shorter arrows are hidden
TEXT_COLOR = "#262A31"
PANEL_COLOR = "#F4F4F4"


# ── materials and meshes ────────────────────────────────────────────────────────────────────────────────────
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
        nt.links.new(sh.outputs[0], out.inputs["Surface"])
    else:
        sh = nt.nodes.new("ShaderNodeBsdfPrincipled")
        sh.inputs["Base Color"].default_value = _rgba(hexcol)
        sh.inputs["Roughness"].default_value = 0.4
        nt.links.new(sh.outputs[0], out.inputs["Surface"])
    mat.diffuse_color = _rgba(hexcol)
    return mat


def _cylinder_mesh(name: str, r_base: float, r_top: float, segments: int = 24) -> bpy.types.Mesh:
    """Unit-height cylinder or cone along +z with its base at the origin."""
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
        p.use_smooth = True
    return me


def _panel_mesh() -> bpy.types.Mesh:
    """Unit square in the xy plane with its lower-left corner at the origin (faces the camera along +z)."""
    me = bpy.data.meshes.get("fc_panel_mesh")
    if me is None:
        me = bpy.data.meshes.new("fc_panel_mesh")
        me.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2, 3)])
    return me


def _new_object(name: str, data, coll: bpy.types.Collection, mat=None) -> bpy.types.Object:
    ob = bpy.data.objects.new(name, data)
    coll.objects.link(ob)
    if mat is not None:
        if getattr(ob.data, "materials", None) is not None and len(ob.data.materials) == 0:
            ob.data.materials.append(mat)
        ob.material_slots[0].link = "OBJECT"
        ob.material_slots[0].material = mat
    ob.visible_shadow = False
    return ob


def _child_collection(parent: bpy.types.Collection, name: str) -> bpy.types.Collection:
    c = bpy.data.collections.new(name)
    parent.children.link(c)
    return c


def _remove_collection(coll: bpy.types.Collection) -> None:
    for child in list(coll.children):
        _remove_collection(child)
    for ob in list(coll.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    bpy.data.collections.remove(coll)


try:                    # add-on 2.3+ ships this; 2.1 (main) does not
    from .node_networks.compat import set_mod_input
except ImportError:
    def set_mod_input(mod, identifier, value):
        """Set a geometry-nodes modifier input on any Blender version (5.2 moved them to mod.properties)."""
        if bpy.app.version >= (5, 2, 0):
            getattr(mod.properties.inputs, identifier).value = value
        else:
            mod[identifier] = value
        mod.id_data.update_tag()


# ── structure ───────────────────────────────────────────────────────────────────────────────────────────────
def draw_structure(frames, name: str, resolution: int = 16, step: int = 1) -> bpy.types.Object:
    """The add-on's geometry-nodes atoms and bonds, positions keyed so Blender frame n x step = frames[n]; with
    step > 1 Blender interpolates between frames (needs the add-on's read_structure with frame_interpolation,
    version 2.3 and later)."""
    atoms = frames[0]
    atomcolors().setup_materials(atoms, colorbonds=False)
    if step == 1:
        obj, _ = read_structure(frames if len(frames) > 1 else atoms, name, animate=len(frames) > 1)
    else:
        try:
            obj, _ = read_structure(frames, name, animate=True, frame_interpolation=step)
        except TypeError as exc:
            raise RuntimeError("frames per step > 1 needs blender-importASE 2.3 or later") from exc
    hide_atoms(obj, atoms, modifier="GeometryNodes")
    set_atoms_node_group()
    bondmat = create_bondmat(colorbonds=False, name="_".join(sorted(set(atoms.get_chemical_symbols()))))
    group = atoms_and_bonds(obj, atoms, "GeometryNodes.001", bondmat=bondmat)
    mod = obj.modifiers["GeometryNodes.001"]
    mod.node_group = group
    set_mod_input(mod, "Socket_2", 0.66)
    set_mod_input(mod, "Socket_3", 0.1)
    set_mod_input(mod, "Socket_4", resolution)
    return obj


# ── arrows ──────────────────────────────────────────────────────────────────────────────────────────────────
def draw_arrows(bundle: dict, coll: bpy.types.Collection, scale: float, mode: str, ref: int,
                from_surface: bool = True, step: int = 1) -> int:
    """One shaft + head per selected atom and source, keyed per frame. In mode 'diff' the reference is not drawn.
    With ``from_surface`` the tail sits on the drawn atom sphere instead of its centre (the length stays
    force x scale), so the sphere does not hide the arrow. Returns the number of arrows."""
    from ase.data import covalent_radii
    vec = fcd.arrow_vectors(bundle["forces"], bundle["atoms"], mode, ref)
    numbers = bundle["frames"][0].get_atomic_numbers()
    shaft_me = _cylinder_mesh("fc_arrow_shaft", SHAFT_RADIUS, SHAFT_RADIUS)
    head_me = _cylinder_mesh("fc_arrow_head", HEAD_RADIUS, 0.0)
    zhat = Vector((0.0, 0.0, 1.0))
    n = 0
    for s, (src, col) in enumerate(zip(bundle["sources"], bundle["colors"])):
        if mode == "diff" and s == ref:
            continue
        mat = _material(f"fc_arrow_{src}", col, emissive=False)
        for k, atom in enumerate(bundle["atoms"]):
            shaft = _new_object(f"fc_{src}_a{atom}_shaft", shaft_me, coll, mat)
            head = _new_object(f"fc_{src}_a{atom}_head", head_me, coll, mat)
            for ob in (shaft, head):
                ob.rotation_mode = "QUATERNION"
            r_atom = ATOM_SCALE * covalent_radii[numbers[atom]] if from_surface else 0.0
            for f, frame in enumerate(bundle["frames"]):
                v = Vector(vec[s, f, k]) * scale
                length = v.length
                tail = Vector(frame.positions[atom]) + (v.normalized() * r_atom if length > 1e-9 else Vector())
                q = zhat.rotation_difference(v.normalized()) if length > 1e-9 else zhat.rotation_difference(zhat)
                show = length >= MIN_ARROW
                head_len = min(HEAD_LENGTH, 0.5 * length) if show else 0.0
                shaft.location, shaft.rotation_quaternion = tail, q
                shaft.scale = (1.0, 1.0, max(length - head_len, 0.0)) if show else (0.0, 0.0, 0.0)
                head.location = tail + v.normalized() * (length - head_len) if show else tail
                head.rotation_quaternion = q
                head.scale = (1.0, 1.0, head_len) if show else (0.0, 0.0, 0.0)
                for ob in (shaft, head):
                    ob.keyframe_insert("location", frame=f * step)
                    ob.keyframe_insert("rotation_quaternion", frame=f * step)
                    ob.keyframe_insert("scale", frame=f * step)
            n += 1
    return n


# ── energy scale ────────────────────────────────────────────────────────────────────────────────────────────
def _scene_camera(scene, center: Vector, radius: float) -> bpy.types.Object:
    if scene.camera is not None:
        return scene.camera
    cam = bpy.data.objects.new("fc_camera", bpy.data.cameras.new("fc_camera"))
    scene.collection.objects.link(cam)
    direction = Vector((0.0, -1.0, 0.6)).normalized()
    cam.location = center + direction * max(5.0 * radius, 18.0)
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
    ob = _new_object(name, cu, coll, None)
    ob.data.materials.append(mat)
    ob.parent = parent
    ob.location = loc
    return ob


def draw_energy_scale(bundle: dict, coll: bpy.types.Collection, scene, zero: str, ref_frame: int, ref: int,
                      fixed: float, unit: str, range_mode: str, vmin: float, vmax: float, step: int = 1) -> tuple:
    """Bar, tick labels, unit, and per source a row with its name and a marker keyed per frame. Returns (lo, hi)."""
    rel = fcd.relative_energies(bundle["energies"], zero, ref_frame, ref, fixed, unit)
    lo, hi = fcd.energy_range(rel, range_mode, vmin, vmax)
    pos = np.array([f.positions for f in bundle["frames"]])[:, bundle["atoms"]]
    center = Vector(pos.reshape(-1, 3).mean(axis=0))
    cam = _scene_camera(scene, center, float(np.ptp(pos.reshape(-1, 3), axis=0).max() or 5.0))
    depth = max(cam.data.clip_start * 20.0, 0.5)
    x0, x1, y0, y1 = _frame_box(scene, cam, depth)
    w, h = x1 - x0, y1 - y0
    z = -depth
    textmat = _material("fc_text", TEXT_COLOR, emissive=True)
    n_src = len(bundle["sources"])
    row_h = 0.035 * h
    bar_y = y0 + 0.06 * h
    bx0, bx1 = x0 + 0.22 * w, x1 - 0.12 * w
    panel_top = bar_y + (n_src + 0.8) * row_h
    panel = _new_object("fc_scale_panel", _panel_mesh(), coll, _material("fc_panel", PANEL_COLOR, emissive=True))
    panel.parent = cam
    panel.location = (x0 - 0.05 * w, y0 - 0.05 * h, z - 0.01 * depth)   # just behind, overlapping the frame edges
    panel.scale = (1.1 * w, panel_top - y0 + 0.05 * h, 1.0)
    bar = _new_object("fc_scale_bar", _cylinder_mesh("fc_scale_bar_mesh", 1.0, 1.0, 8), coll, textmat)
    bar.parent = cam
    bar.rotation_euler = (0.0, np.pi / 2, 0.0)
    bar.location = (bx0, bar_y, z)
    bar.scale = (0.0025 * h, 0.0025 * h, bx1 - bx0)
    size = 0.028 * h
    _text("fc_scale_lo", f"{lo:.0f}" if abs(hi - lo) > 5 else f"{lo:.2f}", coll, textmat, size,
          (bx0, bar_y - 0.03 * h, z), "CENTER", cam)
    _text("fc_scale_hi", f"{hi:.0f}" if abs(hi - lo) > 5 else f"{hi:.2f}", coll, textmat, size,
          (bx1, bar_y - 0.03 * h, z), "CENTER", cam)
    if 0.08 < fcd.scale_position(0.0, lo, hi) < 0.92:      # a zero label close to an end would collide with it
        xz = bx0 + fcd.scale_position(0.0, lo, hi) * (bx1 - bx0)
        _text("fc_scale_zero", "0", coll, textmat, size, (xz, bar_y - 0.03 * h, z), "CENTER", cam)
    _text("fc_scale_unit", unit, coll, textmat, size, (bx1 + 0.02 * w, bar_y, z), "LEFT", cam)
    marker_me = _cylinder_mesh("fc_marker_mesh", 1.0, 0.0, 3)
    for s, (src, col) in enumerate(zip(bundle["sources"], bundle["colors"])):
        y = bar_y + (n_src - s) * row_h
        mat = _material(f"fc_label_{src}", col, emissive=True)
        _text(f"fc_name_{src}", src, coll, textmat, size, (x0 + 0.06 * w, y, z), "LEFT", cam)
        sw = _new_object(f"fc_swatch_{src}", _panel_mesh(), coll, mat)      # colour key left of the name
        sw.parent = cam
        sw.location = (x0 + 0.035 * w, y - 0.35 * size, z)
        sw.scale = (0.7 * size, 0.7 * size, 1.0)
        m = _new_object(f"fc_marker_{src}", marker_me, coll, mat)
        m.parent = cam
        m.rotation_euler = (np.pi / 2, 0.0, 0.0)      # cone axis to -y: the tip points down, towards the bar
        m.scale = (0.012 * h, 0.012 * h, 0.022 * h)
        for f in range(rel.shape[1]):
            m.location = (bx0 + fcd.scale_position(rel[s, f], lo, hi) * (bx1 - bx0), y + 0.011 * h, z)
            m.keyframe_insert("location", frame=f * step)
    return lo, hi


# ── build and settings ──────────────────────────────────────────────────────────────────────────────────────
def build_overlay(context, coll: bpy.types.Collection) -> dict:
    """(Re)draw arrows and energy scale of one comparison collection with the scene's current settings."""
    st = context.scene.fc_settings
    bundle = fcd.read_bundle(coll["fc_bundle"])
    for name in ("fc_arrows", "fc_scale"):
        old = coll.children.get(f"{name}_{coll.name}")
        if old is not None:
            _remove_collection(old)
    ref = min(st.reference, len(bundle["sources"]) - 1)
    arrows = _child_collection(coll, f"fc_arrows_{coll.name}")
    step = int(coll.get("fc_step", 1))
    n = draw_arrows(bundle, arrows, st.arrow_scale, st.mode.lower(), ref, st.from_surface, step)
    lo = hi = None
    if st.show_scale:
        scale = _child_collection(coll, f"fc_scale_{coll.name}")
        lo, hi = draw_energy_scale(bundle, scale, context.scene, st.energy_zero.lower(), st.ref_frame, ref,
                                   st.fixed_energy, st.unit, st.range_mode.lower(), st.range_min, st.range_max,
                                   step)
    return {"arrows": n, "range": (lo, hi), "sources": bundle["sources"]}


class FCSettings(bpy.types.PropertyGroup):
    arrow_scale: bpy.props.FloatProperty(name="Arrow scale", description="Arrow length in A per eV/A",
                                         default=2.0, min=0.0)
    mode: bpy.props.EnumProperty(name="Arrows", items=[
        ("FORCES", "Forces", "Each source's own force"),
        ("DIFF", "Difference", "Each source minus the reference source (reference not drawn)")], default="FORCES")
    reference: bpy.props.IntProperty(name="Reference source", description="0-based index in the source list",
                                     default=0, min=0)
    energy_zero: bpy.props.EnumProperty(name="Energy zero", items=[
        ("OWN_FRAME", "Own, at reference frame", "Each source minus its own energy at the reference frame"),
        ("REF_METHOD", "Reference method", "Every source minus the reference source's energy at the reference frame"),
        ("FIXED", "Fixed value", "Every source minus a fixed energy (eV)")], default="OWN_FRAME")
    ref_frame: bpy.props.IntProperty(name="Reference frame", default=0, min=0)
    fixed_energy: bpy.props.FloatProperty(name="Fixed energy (eV)", default=0.0)
    unit: bpy.props.EnumProperty(name="Unit", items=[("kJ/mol", "kJ/mol", ""), ("eV", "eV", "")], default="kJ/mol")
    range_mode: bpy.props.EnumProperty(name="Range", items=[
        ("AUTO", "Automatic", "Lowest to highest relative energy over all frames and sources"),
        ("FIXED", "Fixed", "Range set below")], default="AUTO")
    range_min: bpy.props.FloatProperty(name="Min", default=-50.0)
    range_max: bpy.props.FloatProperty(name="Max", default=50.0)
    show_scale: bpy.props.BoolProperty(name="Energy scale", default=True)
    from_surface: bpy.props.BoolProperty(name="Arrows from atom surface", default=True,
                                         description="Start arrows on the drawn atom sphere, not at its centre")
    active: bpy.props.StringProperty(name="Comparison", description="Collection of the comparison to update")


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
    frame_step: bpy.props.IntProperty(name="Frames per step", default=1, min=1,
                                      description="Blender frames between bundle frames; > 1 interpolates "
                                                  "(add-on 2.3+), e.g. for a few NEB images or DFT frames")

    def execute(self, context):
        paths = [os.path.join(self.directory, f.name) for f in self.files] if self.files and self.directory \
            else [self.filepath]
        for path in paths:
            if not os.path.isfile(path):
                continue
            bundle = fcd.read_bundle(path)
            name = os.path.splitext(os.path.basename(path))[0]
            coll = bpy.data.collections.new(f"fc_{name}")
            context.scene.collection.children.link(coll)
            context.view_layer.active_layer_collection = context.view_layer.layer_collection.children[coll.name]
            coll["fc_bundle"] = os.path.abspath(path)
            coll["fc_step"] = self.frame_step
            draw_structure(bundle["frames"], f"fc_structure_{name}", self.resolution, self.frame_step)
            context.scene.frame_start = 0
            context.scene.frame_end = (len(bundle["frames"]) - 1) * self.frame_step
            context.scene.fc_settings.active = coll.name
            info = build_overlay(context, coll)
            self.report({"INFO"}, f"{name}: {len(bundle['frames'])} frames, sources {', '.join(info['sources'])}")
        return {"FINISHED"}


class ApplyForceComparison(bpy.types.Operator):
    """Redraw arrows and energy scale of the active comparison with the current settings"""
    bl_idname = "ase.force_comparison_apply"
    bl_label = "Apply"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        coll = bpy.data.collections.get(context.scene.fc_settings.active)
        if coll is None or "fc_bundle" not in coll:
            self.report({"ERROR"}, "no force comparison selected")
            return {"CANCELLED"}
        build_overlay(context, coll)
        return {"FINISHED"}


class VIEW3D_PT_force_comparison(bpy.types.Panel):
    bl_label = "ASE Forces"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "ASE Forces"

    def draw(self, context):
        st, lay = context.scene.fc_settings, self.layout
        lay.prop_search(st, "active", bpy.data, "collections")
        coll = bpy.data.collections.get(st.active)
        if coll is not None and "fc_bundle" in coll:
            try:
                names = fcd.read_bundle(coll["fc_bundle"])["sources"]
                lay.label(text="Sources: " + ", ".join(f"{i}={n}" for i, n in enumerate(names)))
            except (OSError, KeyError, ValueError):
                lay.label(text="bundle file not readable", icon="ERROR")
        for p in ("arrow_scale", "from_surface", "mode", "reference", "energy_zero", "ref_frame", "fixed_energy",
                  "unit", "range_mode", "range_min", "range_max", "show_scale"):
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
