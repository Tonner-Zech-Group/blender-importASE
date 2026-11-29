#!/usr/bin/env python
"""Build a force-comparison bundle for Blender's "ASE force comparison" import (blender-importASE), outside Blender.

    python tools/force_bundle.py OUT.extxyz --traj md.traj --index ::10 --atoms 3,7,12 \\
        --source DFT=labels:vasprun.xml --source MACE=mace:model.model --source old=array:preds.npz

Source kinds (one ``--source NAME=KIND:ARG`` per model or method, drawn in the given order, the first is the
default reference):
  labels:FILE   frames with energies and forces readable by ASE (vasprun.xml, OUTCAR, extxyz, ...); must hold
                as many frames as the selected trajectory frames, in the same order
  mace:MODEL    a MACE model evaluated on the frames (needs mace-torch; head via --mace-head, device --device)
  array:NPZ     arrays ``energies`` (n_frames,) in eV and ``forces`` (n_frames, n_atoms, 3) in eV/A
Positions are unwrapped step by step (x, y periodic) unless --no-unwrap. Only ASE and numpy are needed, plus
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


def load_source(spec: str, frames, args) -> tuple[str, tuple[np.ndarray, np.ndarray]]:
    name, _, rest = spec.partition("=")
    kind, _, arg = rest.partition(":")
    if not name or not kind or not arg:
        sys.exit(f"--source {spec!r}: expected NAME=KIND:ARG")
    if kind == "labels":
        from ase.io import read
        lab = read(arg, index=":")
        if len(lab) != len(frames):
            sys.exit(f"source {name}: {len(lab)} labelled frames for {len(frames)} trajectory frames")
        return name, fcd.from_labelled(lab)
    if kind == "mace":
        return name, fcd.evaluate(frames, _mace(arg, args.mace_head, args.device))
    if kind == "array":
        z = np.load(arg)
        return name, (np.asarray(z["energies"], dtype=float), np.asarray(z["forces"], dtype=float))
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
    ap.add_argument("--mace-head", default=None)
    ap.add_argument("--device", default="cpu")
    args = ap.parse_args(argv)
    from ase.io import read
    frames = read(args.traj, index=args.index)
    frames = frames if isinstance(frames, list) else [frames]
    sources = dict(load_source(s, frames, args) for s in args.source)
    fcd.write_bundle(args.out, frames, sources, [int(i) for i in args.atoms.split(",")],
                     colors=args.colors.split(",") if args.colors else None, label=args.label,
                     do_unwrap=not args.no_unwrap)
    print(f"wrote {args.out}: {len(frames)} frames, sources {', '.join(sources)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
