#!/usr/bin/env python
"""Build a force-comparison bundle for Blender's "ASE force comparison" import (blender-importASE), outside Blender.

    python tools/force_bundle.py OUT.extxyz --traj md.traj --index ::10 --atoms 3,7,12 \\
        --source DFT=labels:vasprun.xml --source MACE=mace:model.model --source old=array:preds.npz

Source kinds (one ``--source NAME=KIND:ARG`` per model or method, drawn in the given order, the first is the
default reference):
  labels:FILE   frames with energies and forces readable by ASE (vasprun.xml, OUTCAR, extxyz, ...): either the
                whole trajectory (--index is applied to it too) or just the selected frames; positions must
                match the trajectory frames within 1e-3 A
  mace:MODEL    a MACE model evaluated on the frames (needs mace-torch; head via --mace-head, device --device)
  array:NPZ     arrays ``energies`` (n_frames,) in eV and ``forces`` (n_frames, n_atoms, 3) in eV/A, for the
                whole trajectory or the selected frames (as labels)
Positions are unwrapped step by step (with the frames' own periodicity) unless --no-unwrap. Only ASE and numpy are needed, plus
mace-torch for mace sources. For corrections such as subtracting analytic D3 from DFT, use the Python API
(``force_compare_data.evaluate`` / ``from_labelled`` with ``correction=``).
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

import numpy as np

_spec = importlib.util.spec_from_file_location(
    "force_compare_data", Path(__file__).resolve().parents[1] / "blender_importASE" / "force_compare_data.py")
fcd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fcd)


def _mace(model: str, head: str | None, device: str):
    try:
        from mace.calculators import MACECalculator
    except ImportError:
        sys.exit("mace source needs mace-torch (pip install mace-torch)")
    kw = {"head": head} if head else {}
    return MACECalculator(model_paths=model, device=device, default_dtype="float64", **kw)


POS_TOL = 1e-3          # A: labelled frames must sit where the trajectory frames are


def _pick(n_given: int, n_full: int, sel: np.ndarray, what: str) -> np.ndarray:
    """Rows of a source to use: the --index selection when the source spans the whole trajectory, all rows
    when it already holds just the selected frames."""
    if n_given == n_full:
        return sel
    if n_given == len(sel):
        return np.arange(n_given)
    sys.exit(f"{what}: {n_given} frames, but the trajectory has {n_full} and the selection {len(sel)}")


def load_source(spec: str, frames, n_full: int, sel: np.ndarray, args):
    name, _, rest = spec.partition("=")
    kind, _, arg = rest.partition(":")
    if not name or not kind or not arg:
        sys.exit(f"--source {spec!r}: expected NAME=KIND:ARG")
    if kind == "labels":
        from ase.geometry import find_mic
        from ase.io import read
        lab = read(arg, index=":")
        lab = [lab[i] for i in _pick(len(lab), n_full, sel, f"source {name}")]
        worst = max(float(np.linalg.norm(find_mic(a.positions - b.positions, b.cell, pbc=b.pbc)[0], axis=1).max())
                    for a, b in zip(lab, frames))
        if worst > POS_TOL:
            sys.exit(f"source {name}: labelled frames differ from the trajectory frames by up to {worst:.3g} A "
                     f"(different frames or order?)")
        return name, fcd.from_labelled(lab)
    if kind == "mace":
        return name, fcd.evaluate(frames, _mace(arg, args.mace_head, args.device))
    if kind == "array":
        z = np.load(arg)
        rows = _pick(len(z["energies"]), n_full, sel, f"source {name}")
        return name, (np.asarray(z["energies"], dtype=float)[rows], np.asarray(z["forces"], dtype=float)[rows])
    sys.exit(f"source {name}: unknown kind {kind!r} (labels, mace, array)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", help="bundle file to write (.extxyz)")
    ap.add_argument("--traj", required=True, help="frames to draw (any ASE-readable file)")
    ap.add_argument("--index", default=":", help="ASE index string for --traj (default ':')")
    ap.add_argument("--atoms", required=True, help="0-based atom indices for arrows, comma separated")
    ap.add_argument("--source", action="append", required=True, help="NAME=KIND:ARG, repeatable")
    ap.add_argument("--colors", help="hex colours per source, comma separated (default UL palette)")
    ap.add_argument("--label", default="", help="free text stored in the bundle")
    ap.add_argument("--no-unwrap", action="store_true", help="keep positions as stored")
    ap.add_argument("--render", default=None,
                    help="default frames to render, start-end[:step] in bundle frames (all frames stay in the bundle)")
    ap.add_argument("--mace-head", default=None)
    ap.add_argument("--device", default="cpu")
    args = ap.parse_args(argv)
    from ase.io import read
    from ase.io.formats import string2index
    full = read(args.traj, index=":")
    sel = np.arange(len(full))[string2index(args.index)]
    sel = np.atleast_1d(sel)
    frames = [full[i] for i in sel]
    names = [spec.partition("=")[0] for spec in args.source]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        sys.exit(f"duplicate source names: {', '.join(dup)}")
    sources = dict(load_source(s, frames, len(full), sel, args) for s in args.source)
    fcd.write_bundle(args.out, frames, sources, [int(i) for i in args.atoms.split(",")],
                     colors=args.colors.split(",") if args.colors else None, label=args.label,
                     do_unwrap=not args.no_unwrap, render_range=args.render)
    print(f"wrote {args.out}: {len(frames)} frames, sources {', '.join(sources)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
