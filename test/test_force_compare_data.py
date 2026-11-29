"""Unit tests of the force-comparison data layer (no Blender needed: the module is loaded by path, because
importing the add-on package imports bpy)."""
import importlib.util
from pathlib import Path

import numpy as np
import pytest
from ase import Atoms

_spec = importlib.util.spec_from_file_location(
    "force_compare_data", Path(__file__).resolve().parents[1] / "blender_importASE" / "force_compare_data.py")
fcd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fcd)


def _frames(n=5):
    out = []
    for i in range(n):
        a = Atoms("OH2", positions=[[1.0 + 0.1 * i, 1.0, 1.0], [1.9, 1.0, 1.0], [1.0, 1.9, 1.0]],
                  cell=[5, 5, 10], pbc=[True, True, False])
        out.append(a)
    return out


def _sources(n=5):
    rng = np.random.default_rng(0)
    e_a = np.linspace(0.0, 0.4, n)
    f_a = rng.normal(size=(n, 3, 3))
    return {"dft": (e_a, f_a), "mlp": (e_a + 2.0 + 0.01 * np.arange(n), f_a + 0.1)}


def test_round_trip(tmp_path):
    frames, src = _frames(), _sources()
    p = tmp_path / "b.extxyz"
    fcd.write_bundle(p, frames, src, atoms=[0, 1], label="test")
    b = fcd.read_bundle(p)
    assert b["sources"] == ["dft", "mlp"]
    assert b["atoms"] == [0, 1]
    assert b["colors"] == list(fcd.PALETTE[:2])
    assert b["label"] == "test"
    np.testing.assert_allclose(b["energies"][1], src["mlp"][0])
    np.testing.assert_allclose(b["forces"][0], src["dft"][1])
    np.testing.assert_allclose(b["frames"][3].positions, frames[3].positions)


def test_bad_inputs(tmp_path):
    frames, src = _frames(), _sources()
    with pytest.raises(ValueError):
        fcd.write_bundle(tmp_path / "x.extxyz", frames, {"bad name": src["dft"]}, atoms=[0])
    with pytest.raises(ValueError):
        fcd.write_bundle(tmp_path / "x.extxyz", frames, src, atoms=[3])
    with pytest.raises(ValueError):
        fcd.write_bundle(tmp_path / "x.extxyz", frames, {"dft": (src["dft"][0][:-1], src["dft"][1])}, atoms=[0])


def test_unwrap_continuous():
    a = Atoms("H", positions=[[4.9, 1, 1]], cell=[5, 5, 10], pbc=[True, True, False])
    b = Atoms("H", positions=[[0.1, 1, 1]], cell=[5, 5, 10], pbc=[True, True, False])
    out = fcd.unwrap([a, b])
    np.testing.assert_allclose(out[1].positions[0], [5.1, 1, 1])


def test_arrow_modes():
    f = np.arange(2 * 3 * 3 * 3, dtype=float).reshape(2, 3, 3, 3)
    v = fcd.arrow_vectors(f, [0, 2], "forces")
    np.testing.assert_allclose(v, f[:, :, [0, 2]])
    d = fcd.arrow_vectors(f, [0, 2], "diff", ref=0)
    np.testing.assert_allclose(d[0], 0.0)
    np.testing.assert_allclose(d[1], f[1][:, [0, 2]] - f[0][:, [0, 2]])


def test_energy_zero_modes():
    e = np.array([[1.0, 1.5, 0.5], [3.0, 3.2, 2.9]])
    own = fcd.relative_energies(e, "own_frame", ref_frame=0, unit="eV")
    np.testing.assert_allclose(own, [[0, 0.5, -0.5], [0, 0.2, -0.1]])
    own2 = fcd.relative_energies(e, "own_frame", ref_frame=2, unit="eV")
    np.testing.assert_allclose(own2[:, 2], 0.0)
    ref = fcd.relative_energies(e, "ref_method", ref_frame=0, ref=0, unit="eV")
    np.testing.assert_allclose(ref, e - 1.0)
    fix = fcd.relative_energies(e, "fixed", fixed=2.0, unit="kJ/mol")
    np.testing.assert_allclose(fix, (e - 2.0) * fcd.EV_TO_KJMOL)


def test_energy_range_and_position():
    rel = np.array([[0.0, 10.0], [-5.0, 5.0]])
    lo, hi = fcd.energy_range(rel, "auto", pad=0.0)
    assert (lo, hi) == (-5.0, 10.0)
    assert fcd.energy_range(rel, "fixed", vmin=-20, vmax=20) == (-20.0, 20.0)
    with pytest.raises(ValueError):
        fcd.energy_range(rel, "fixed", vmin=1, vmax=1)
    assert fcd.scale_position(2.5, lo, hi) == pytest.approx(0.5)
    assert fcd.scale_position(99, lo, hi) == 1.0


def test_evaluate_with_correction():
    from ase.calculators.emt import EMT
    frames = [Atoms("Cu2", positions=[[0, 0, 0], [0, 0, 2.5 + 0.1 * i]], cell=[10, 10, 10]) for i in range(3)]
    e, f = fcd.evaluate(frames, EMT())
    e2, f2 = fcd.evaluate(frames, EMT(), correction=lambda a: (1.0, np.ones((len(a), 3))))
    np.testing.assert_allclose(e2, e - 1.0)
    np.testing.assert_allclose(f2, f - 1.0)
