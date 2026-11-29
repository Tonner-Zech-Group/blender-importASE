"""Force-comparison bundles: data layer of the "ASE force comparison" import (no bpy; ASE and numpy only).

A bundle is one extended-XYZ file. Every frame carries the positions, the cell and, per source (a model or a
method), the forces of all atoms (array ``forces__<source>``) and the energy (info ``energy__<source>``, eV).
Header keys in every frame's info, each stored as ``"s:" + comma list`` so the extxyz reader keeps them as text
(it would turn ``T`` into True and ``0,1`` into an array): ``fc_sources``, ``fc_colors`` (``#rrggbb``),
``fc_atoms`` (0-based indices to draw arrows on); plus ``fc_label`` (free text).

Outside Blender, build a bundle with :func:`write_bundle` (Python) or ``tools/force_bundle.py`` (command line);
inside Blender, :mod:`blender_importASE.force_compare` reads it with :func:`read_bundle`. The arrow, energy and
orientation logic (:func:`arrow_vectors`, :func:`arrow_rotations`, :func:`relative_energies`,
:func:`energy_range`, :func:`scale_position`) is here so it can be tested without Blender.
"""
from __future__ import annotations

import re

import numpy as np

# Universitaet Leipzig colours granat, aquamarin, basalt first; then distinct extras (karneol is close to granat,
# so it comes late)
PALETTE = ("#B02F2C", "#8AC2D1", "#262A31", "#E3A33B", "#5B8C5A", "#7E5AA6", "#D8413E", "#9A9A9A")
EV_TO_KJMOL = 96.48533212
_PREFIX = "s:"
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _clean_name(name: str) -> str:
    if not name or any(c in name for c in ", =:\"'") or "__" in name:
        raise ValueError(f"source name {name!r}: no commas, spaces, '=', ':', quotes or double underscores")
    return name


def _encode(values) -> str:
    return _PREFIX + ",".join(str(v) for v in values)


def _decode(x, conv=str) -> list:
    """Inverse of _encode; also accepts what older bundles or the extxyz reader made of a plain comma list
    (a string, a scalar, an array or a list of strings)."""
    s = x if isinstance(x, str) else ",".join(str(v) for v in np.atleast_1d(x))
    if s.startswith(_PREFIX):
        s = s[len(_PREFIX):]
    return [conv(v) for v in s.split(",")]


_as_list = _decode     # name used by earlier versions


def unwrap(frames, pbc=None):
    """Copies of the frames with positions unwrapped step by step (minimum image against the previous frame), so
    an atom crossing a periodic boundary moves continuously instead of jumping across the cell. ``pbc`` defaults
    to the first frame's own periodicity."""
    from ase.geometry import find_mic
    pbc = frames[0].pbc if pbc is None else pbc
    out = [a.copy() for a in frames]
    prev_raw = out[0].positions.copy()
    prev = prev_raw.copy()
    for a in out[1:]:
        step, _ = find_mic(a.positions - prev_raw, a.cell, pbc=pbc)
        prev_raw = a.positions.copy()
        prev = prev + step
        a.positions = prev
    return out


def evaluate(frames, calc, correction=None):
    """(energies, forces) of a calculator on the frames; ``correction(atoms) -> (e, f)`` is subtracted if given
    (e.g. analytic D3, so a dispersion-corrected method compares like with like against a plain model)."""
    e, f = [], []
    for a in frames:
        b = a.copy()
        b.calc = calc
        ei, fi = float(b.get_potential_energy()), np.asarray(b.get_forces(), dtype=float)
        if correction is not None:
            ce, cf = correction(a)
            ei, fi = ei - ce, fi - np.asarray(cf)
        e.append(ei)
        f.append(fi)
    return np.array(e), np.array(f)


def from_labelled(frames, correction=None):
    """(energies, forces) from frames that already carry results (e.g. ``ase.io.read('vasprun.xml', ':')``)."""
    e = np.array([a.get_potential_energy() for a in frames], dtype=float)
    f = np.array([a.get_forces(apply_constraint=False) for a in frames], dtype=float)
    if correction is not None:
        for i, a in enumerate(frames):
            ce, cf = correction(a)
            e[i] -= ce
            f[i] -= np.asarray(cf)
    return e, f


def write_bundle(path, frames, sources, atoms, colors=None, label="", do_unwrap=True, pbc=None,
                 render_range=None):
    """Write a bundle.

    frames   list of ase.Atoms (positions are drawn; calculators are ignored)
    sources  dict name -> (energies (n_frames,), forces (n_frames, n_atoms, 3)), in drawing order; the first
             source is the default reference
    atoms    atom indices (0-based) to draw arrows on
    colors   ``#rrggbb`` per source (default PALETTE in order)
    pbc      periodicity for the unwrap (default: the first frame's)
    render_range  (start, end, step) in bundle frames, or a string "start-end[:step]": the frames to render by
             default (all frames stay on the timeline); None renders all
    """
    from ase.io import write
    names = [_clean_name(n) for n in sources]
    if not names:
        raise ValueError("no sources")
    n_f, n_a = len(frames), len(frames[0])
    colors = list(colors) if colors else [PALETTE[i % len(PALETTE)] for i in range(len(names))]
    if len(colors) != len(names):
        raise ValueError(f"{len(colors)} colours for {len(names)} sources")
    bad = [c for c in colors if not _HEX.match(c)]
    if bad:
        raise ValueError(f"colours must be #rrggbb, got {bad}")
    atoms = [int(i) for i in atoms]
    if not atoms or min(atoms) < 0 or max(atoms) >= n_a:
        raise ValueError(f"atom indices {atoms} outside 0..{n_a - 1}")
    for n in names:
        e, f = sources[n]
        if np.shape(e) != (n_f,) or np.shape(f) != (n_f, n_a, 3):
            raise ValueError(f"source {n}: energies {np.shape(e)}, forces {np.shape(f)}; need ({n_f},), "
                             f"({n_f}, {n_a}, 3)")
    rr = parse_render_range(render_range, n_f) if render_range is not None else None
    shown = unwrap(frames, pbc) if do_unwrap else [a.copy() for a in frames]
    out = []
    for i, a in enumerate(shown):
        b = a.copy()
        b.calc = None
        for key in [k for k in b.arrays if k.startswith("forces__")]:   # frames read back from a bundle
            del b.arrays[key]
        b.info = {"fc_sources": _encode(names), "fc_colors": _encode(colors), "fc_atoms": _encode(atoms),
                  "fc_label": label or "-", "fc_frame": i}
        if rr is not None:
            b.info["fc_render"] = _encode(rr)
        for n in names:
            e, f = sources[n]
            b.info[f"energy__{n}"] = float(e[i])
            b.new_array(f"forces__{n}", np.asarray(f[i], dtype=float))
        out.append(b)
    write(str(path), out, format="extxyz")


def read_metadata(path) -> dict:
    """Sources, colours, atoms, label and frame count without building the force arrays (for the UI)."""
    from ase.io import read
    first = read(str(path), index=0, format="extxyz")
    if "fc_sources" not in first.info:
        raise ValueError(f"{path} is not a force-comparison bundle (no fc_sources)")
    return {"sources": _decode(first.info["fc_sources"]), "colors": _decode(first.info["fc_colors"]),
            "atoms": _decode(first.info["fc_atoms"], int), "label": str(first.info.get("fc_label", "")),
            "render_range": tuple(_decode(first.info["fc_render"], int)) if "fc_render" in first.info else None}


def read_bundle(path) -> dict:
    """{'frames', 'sources', 'colors', 'atoms', 'label', 'energies' (n_src, n_frames), 'forces'
    (n_src, n_frames, n_atoms, 3)} from a bundle file. Raises ValueError for a file that is not a bundle."""
    from ase.io import read
    frames = read(str(path), index=":", format="extxyz")
    info = frames[0].info
    if "fc_sources" not in info:
        raise ValueError(f"{path} is not a force-comparison bundle (no fc_sources)")
    names = _decode(info["fc_sources"])
    colors = _decode(info["fc_colors"])
    sel = _decode(info["fc_atoms"], int)
    if min(sel) < 0 or max(sel) >= len(frames[0]):
        raise ValueError(f"{path}: atom indices {sel} outside 0..{len(frames[0]) - 1}")
    energies = np.array([[a.info[f"energy__{n}"] for a in frames] for n in names], dtype=float)
    forces = np.array([[a.arrays[f"forces__{n}"] for a in frames] for n in names], dtype=float)
    rr = tuple(_decode(info["fc_render"], int)) if "fc_render" in info else None
    return {"frames": frames, "sources": names, "colors": colors, "atoms": sel,
            "label": str(info.get("fc_label", "")), "energies": energies, "forces": forces, "render_range": rr}


def arrow_vectors(forces, atoms, mode="forces", ref=0, gain=1.0):
    """Arrow vectors per source on the selected atoms: shape (n_src, n_frames, n_sel, 3).
    mode 'forces': each source's force; with gain != 1 every source becomes reference + gain x (source -
    reference), so arrows stay near the true force and the differences are magnified (the reference itself is
    unchanged); 'diff': source minus the reference source (the reference row is zero)."""
    v = np.asarray(forces)[:, :, atoms, :]
    if mode == "forces":
        return v.copy() if gain == 1.0 else v[ref][None] + gain * (v - v[ref][None])
    if mode == "diff":
        return v - v[ref][None]
    raise ValueError(f"mode {mode!r}")


def arrow_rotations(vectors, eps=1e-9):
    """Quaternions (w, x, y, z) turning +z onto each vector of a time series, shape (n_frames, 4).

    Axis-angle from +z (exact also close to -z; exactly along -z it turns about the previous frame's axis), and
    every quaternion takes the sign closer to the previous one
    (q and -q are the same rotation, but interpolating between opposite signs swings the arrow around).
    A zero vector keeps the previous orientation."""
    v = np.asarray(vectors, dtype=float)
    out = np.zeros((len(v), 4))
    prev = np.array([1.0, 0.0, 0.0, 0.0])
    for i, vec in enumerate(v):
        n = np.linalg.norm(vec)
        if not np.isfinite(n) or n < eps:
            out[i] = prev
            continue
        d = vec / n
        cross = np.array([-d[1], d[0], 0.0])             # z x d
        s = np.linalg.norm(cross)
        if s > 1e-12:                                    # axis-angle: exact also close to -z
            axis = cross / s
        else:                                            # exactly along +z or -z: keep the previous axis
            axis = prev[1:] - prev[3] * np.array([0.0, 0.0, 1.0])
            axis = axis / np.linalg.norm(axis) if np.linalg.norm(axis) > 1e-9 else np.array([1.0, 0.0, 0.0])
        half = 0.5 * np.arctan2(s, d[2])
        q = np.array([np.cos(half), *(np.sin(half) * axis)])
        if np.dot(q, prev) < 0:
            q = -q
        out[i] = q
        prev = q
    return out


def relative_energies(energies, mode="own_frame", ref_frame=0, ref=0, fixed=0.0, unit="kJ/mol"):
    """Energies on the scale, shape (n_src, n_frames), in ``unit`` (kJ/mol or eV).
    own_frame   each source minus its own energy at ``ref_frame`` (a bundle frame index)
    ref_method  every source minus the reference source's energy at ``ref_frame`` (one shared zero)
    fixed       every source minus ``fixed`` (eV)"""
    e = np.asarray(energies, dtype=float)
    if mode in ("own_frame", "ref_method") and not 0 <= ref_frame < e.shape[1]:
        raise ValueError(f"reference frame {ref_frame} outside 0..{e.shape[1] - 1}")
    if not 0 <= ref < e.shape[0]:
        raise ValueError(f"reference source {ref} outside 0..{e.shape[0] - 1}")
    if mode == "own_frame":
        rel = e - e[:, [ref_frame]]
    elif mode == "ref_method":
        rel = e - e[ref, ref_frame]
    elif mode == "fixed":
        rel = e - float(fixed)
    else:
        raise ValueError(f"energy zero {mode!r}")
    factor = {"kJ/mol": EV_TO_KJMOL, "eV": 1.0}[unit]
    return rel * factor


def _nice_step(span: float) -> float:
    raw = span / 5.0
    mag = 10 ** np.floor(np.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if m * mag >= raw:
            return float(m * mag)
    return float(10 * mag)


def energy_range(rel, mode="auto", vmin=None, vmax=None):
    """(lo, hi) of the scale. 'auto': every finite value of every source and frame, widened to round numbers
    (multiples of a 1/2/2.5/5 x 10^n step), so the end labels are exact; 'fixed': vmin/vmax as given."""
    if mode == "fixed":
        if vmin is None or vmax is None or not vmax > vmin:
            raise ValueError(f"fixed range needs vmin < vmax, got {vmin}, {vmax}")
        return float(vmin), float(vmax)
    finite = np.asarray(rel, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return -1.0, 1.0
    lo, hi = float(finite.min()), float(finite.max())
    if hi - lo < 1e-12:
        lo, hi = lo - 1.0, hi + 1.0
    step = _nice_step(hi - lo)
    return float(np.floor(lo / step) * step), float(np.ceil(hi / step) * step)


def scale_position(value, lo, hi):
    """(fraction 0..1 along the scale, side) with side -1 below, +1 above a fixed range, 0 inside; a value outside
    sits at the end and the caller marks it. (None, 0) for a non-finite value (hide the marker)."""
    if not np.isfinite(value):
        return None, 0
    t = (value - lo) / (hi - lo)
    side = -1 if t < 0 else (1 if t > 1 else 0)
    return float(np.clip(t, 0.0, 1.0)), side


def scale_vectors(v, scale=1.0, exponent=1.0, eps=1e-12):
    """Arrow vectors with length scale x |v|^exponent (exponent 1: linear; < 1 compresses long arrows so short
    ones stay visible), direction unchanged; works on any array whose last axis is xyz."""
    v = np.asarray(v, dtype=float)
    if exponent == 1.0:
        return v * scale
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    with np.errstate(invalid="ignore", divide="ignore"):
        f = np.where(n > eps, scale * n ** exponent / np.maximum(n, eps), 0.0)
    return v * f


def histograms(rel, lo, hi, bins=30, cumulative=False):
    """Counts of each source's energies in ``bins`` equal bins over [lo, hi] (values outside go to the end bins,
    like the markers; non-finite values are left out). Shape (n_src, bins), or with ``cumulative`` (n_src,
    n_frames, bins): the counts over frames 0..f for every frame f."""
    rel = np.asarray(rel, dtype=float)
    idx = np.clip(np.floor((rel - lo) / (hi - lo) * bins), 0, bins - 1)
    ok = np.isfinite(rel)
    one_hot = np.zeros(rel.shape + (bins,))
    s_i, f_i = np.nonzero(ok)
    one_hot[s_i, f_i, idx[ok].astype(int)] = 1.0
    return np.cumsum(one_hot, axis=1) if cumulative else one_hot.sum(axis=1)


def parse_render_range(spec, n_frames) -> tuple:
    """(start, end, step) in bundle frames from "start-end[:step]", "start:end[:step]" (end included) or a
    (start, end[, step]) tuple; checked against 0..n_frames-1."""
    if isinstance(spec, str):
        s = spec.strip()
        if not s:
            return 0, n_frames - 1, 1
        main, _, step = s.partition(":") if "-" in s else (s, "", "")
        if "-" in main:
            a, _, b = main.partition("-")
        else:
            parts = s.split(":")
            a, b, step = parts[0], parts[1] if len(parts) > 1 else parts[0], parts[2] if len(parts) > 2 else ""
        start, end, step = int(a), int(b), int(step) if step else 1
    else:
        t = tuple(int(x) for x in spec)
        start, end, step = (t + (1,))[:3]
    if not (0 <= start <= end < n_frames) or step < 1:
        raise ValueError(f"render range {spec!r}: need 0 <= start <= end <= {n_frames - 1} and step >= 1")
    return start, end, step
