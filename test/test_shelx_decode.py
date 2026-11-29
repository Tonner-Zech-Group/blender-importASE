"""SHELXL fixed / free-variable parameter coding (no Blender needed: shelx.py is loaded by path)."""
import importlib
import sys
import types
from pathlib import Path

import pytest

# a stub package, so shelx.py's relative import of .adp works without running the add-on's __init__ (bpy)
_pkg = types.ModuleType("_bia_pure")
_pkg.__path__ = [str(Path(__file__).resolve().parents[1] / "blender_importASE")]
sys.modules.setdefault("_bia_pure", _pkg)
shelx = importlib.import_module("_bia_pure.shelx")

FV = [0.5, 0.7, 0.2]          # fv(1) = scale, fv(2) = 0.7, fv(3) = 0.2


@pytest.mark.parametrize("x, want", [
    (0.1234, 0.1234),          # refined
    (-0.25, -0.25),
    (11.0, 1.0),               # fixed at 1 (occupancy)
    (10.25, 0.25),             # fixed positive coordinate
    (9.75, -0.25),             # fixed negative coordinate, SHELXL's 10 + p
    (-10.25, -0.25),           # m = -1: fixed
    (21.0, 0.7),               # p * fv(2)
    (-21.0, 1.0 - 0.7),        # p * (fv(2) - 1) with p = -1
    (30.5, 0.5 * 0.2),         # fv(3)
    (41.0, 1.0),               # undefined fv(4) -> 1.0
])
def test_decode(x, want):
    assert shelx._decode(x, FV) == pytest.approx(want)
