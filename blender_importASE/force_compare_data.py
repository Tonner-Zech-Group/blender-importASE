"""Force-comparison bundles: data layer of the "ASE force comparison" import (no bpy; ASE and numpy only).

A bundle is one extended-XYZ file. Every frame carries the positions, the cell and, per source (a model or a
method), the forces of all atoms (array ``forces__<source>``) and the energy (info ``energy__<source>``, eV).
Header keys in every frame's info: ``fc_sources`` (comma list), ``fc_colors`` (comma list of hex colours),
``fc_atoms`` (comma list of the atom indices to draw arrows on, 0-based), ``fc_label`` (free text).

Outside Blender, build a bundle with :func:`write_bundle` (Python) or ``tools/force_bundle.py`` (command line);
inside Blender, :mod:`blender_importASE.force_compare` reads it with :func:`read_bundle`. The arrow and energy
logic (:func:`arrow_vectors`, :func:`relative_energies`, :func:`energy_range`) is here so it can be tested
without Blender.
"""
from __future__ import annotations

import numpy as np

# Universitaet Leipzig colours granat, aquamarin, basalt first; then distinct extras (karneol is close to granat,
# so it comes late)
PALETTE = ("#B02F2C", "#8AC2D1", "#262A31", "#E3A33B", "#5B8C5A", "#7E5AA6", "#D8413E", "#9A9A9A")
EV_TO_KJMOL = 96.48533212


def _clean_name(name: str) -> str:
    if not name or any(c in name for c in ", =\"'") or "__" in name:
        raise ValueError(f"source name {name!r}: no commas, spaces, '=', quotes or double underscores")
    return name


def unwrap(frames, pbc=(True, True, False)):
    """Copies of the frames with positions unwrapped step by step (minimum image against the previous frame), so
    an atom crossing a periodic boundary moves continuously instead of jumping across the cell."""
    from ase.geometry import find_mic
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


def write_bundle(path, frames, sources, atoms, colors=None, label="", do_unwrap=True, pbc=(True, True, False)):
    """Write a bundle.

    frames   list of ase.Atoms (positions are drawn; calculators are ignored)
    sources  dict name -> (energies (n_frames,), forces (n_frames, n_atoms, 3)), in drawing order; the first
             source is the default reference
    atoms    atom indices (0-based) to draw arrows on
    colors   hex colours per source (default PALETTE in order)
    """
    from ase.io import write
    names = [_clean_name(n) for n in sources]
    if not names:
        raise ValueError("no sources")
    n_f, n_a = len(frames), len(frames[0])
    colors = list(colors) if colors else [PALETTE[i % len(PALETTE)] for i in range(len(names))]
    if len(colors) != len(names):
        raise ValueError(f"{len(colors)} colours for {len(names)} sources")
    atoms = [int(i) for i in atoms]
    if not atoms or min(atoms) < 0 or max(atoms) >= n_a:
        raise ValueError(f"atom indices {atoms} outside 0..{n_a - 1}")
    for n in names:
        e, f = sources[n]
        if np.shape(e) != (n_f,) or np.shape(f) != (n_f, n_a, 3):
            raise ValueError(f"source {n}: energies {np.shape(e)}, forces {np.shape(f)}; need ({n_f},), "
                             f"({n_f}, {n_a}, 3)")
    shown = unwrap(frames, pbc) if do_unwrap else [a.copy() for a in frames]
    out = []
    for i, a in enumerate(shown):
        b = a.copy()
        b.calc = None
        b.info = {"fc_sources": ",".join(names), "fc_colors": ",".join(colors),
                  "fc_atoms": ",".join(map(str, atoms)), "fc_label": label or "-", "fc_frame": i}
        for n in names:
            e, f = sources[n]
            b.info[f"energy__{n}"] = float(e[i])
            b.new_array(f"forces__{n}", np.asarray(f[i], dtype=float))
        out.append(b)
    write(str(path), out, format="extxyz")


def _as_list(x, conv=str) -> list:
    """extxyz parses a comma list of numbers into an array (and one number into a scalar): accept every form."""
    if isinstance(x, str):
        return [conv(v) for v in x.split(",")]
    return [conv(v) for v in np.atleast_1d(x)]


def read_bundle(path) -> dict:
    """{'frames', 'sources', 'colors', 'atoms', 'label', 'energies' (n_src, n_frames), 'forces'
    (n_src, n_frames, n_atoms, 3)} from a bundle file."""
    from ase.io import read
    frames = read(str(path), index=":", format="extxyz")
    info = frames[0].info
    names = _as_list(info["fc_sources"])
    colors = _as_list(info["fc_colors"])
    sel = _as_list(info["fc_atoms"], int)
    energies = np.array([[a.info[f"energy__{n}"] for a in frames] for n in names], dtype=float)
    forces = np.array([[a.arrays[f"forces__{n}"] for a in frames] for n in names], dtype=float)
    return {"frames": frames, "sources": names, "colors": colors, "atoms": sel,
            "label": str(info.get("fc_label", "")), "energies": energies, "forces": forces}


def arrow_vectors(forces, atoms, mode="forces", ref=0):
    """Arrow vectors per source on the selected atoms: shape (n_src, n_frames, n_sel, 3).
    mode 'forces': each source's force; 'diff': source minus the reference source (the reference row is zero)."""
    v = np.asarray(forces)[:, :, atoms, :]
    if mode == "forces":
        return v.copy()
    if mode == "diff":
        return v - v[ref][None]
    raise ValueError(f"mode {mode!r}")


def relative_energies(energies, mode="own_frame", ref_frame=0, ref=0, fixed=0.0, unit="kJ/mol"):
    """Energies on the scale, shape (n_src, n_frames), in ``unit`` (kJ/mol or eV).
    own_frame   each source minus its own energy at ``ref_frame``
    ref_method  every source minus the reference source's energy at ``ref_frame`` (one shared zero)
    fixed       every source minus ``fixed`` (eV)"""
    e = np.asarray(energies, dtype=float)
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


def energy_range(rel, mode="auto", vmin=None, vmax=None, pad=0.05):
    """(lo, hi) of the scale: 'auto' spans every source and frame plus ``pad`` of the span on each side;
    'fixed' uses vmin/vmax as given."""
    if mode == "fixed":
        if vmin is None or vmax is None or not vmax > vmin:
            raise ValueError(f"fixed range needs vmin < vmax, got {vmin}, {vmax}")
        return float(vmin), float(vmax)
    lo, hi = float(np.nanmin(rel)), float(np.nanmax(rel))
    span = hi - lo if hi > lo else 1.0
    return lo - pad * span, hi + pad * span


def scale_position(value, lo, hi):
    """Fraction 0..1 along the scale, clipped (a value outside a fixed range sits at the end)."""
    return float(np.clip((value - lo) / (hi - lo), 0.0, 1.0))
