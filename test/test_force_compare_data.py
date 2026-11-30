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
    lo, hi = fcd.energy_range(rel, "auto")
    assert (lo, hi) == (-5.0, 10.0)                  # span 15 -> step 5: already round
    assert fcd.energy_range(rel, "fixed", vmin=-20, vmax=20) == (-20.0, 20.0)
    with pytest.raises(ValueError):
        fcd.energy_range(rel, "fixed", vmin=1, vmax=1)
    assert fcd.scale_position(2.5, -5.0, 10.0) == (pytest.approx(0.5), 0)
    assert fcd.scale_position(99, -5.0, 10.0) == (1.0, 1)
    assert fcd.scale_position(-99, -5.0, 10.0) == (0.0, -1)
    assert fcd.scale_position(float("nan"), -5.0, 10.0) == (None, 0)


def test_energy_range_round_and_nan():
    lo, hi = fcd.energy_range(np.array([[-47.3, 1.2, np.nan], [0.0, 5.8, 3.0]]))
    assert lo <= -47.3 and hi >= 5.8
    step = fcd._nice_step(5.8 + 47.3)
    assert lo / step == pytest.approx(round(lo / step)) and hi / step == pytest.approx(round(hi / step))
    assert fcd.energy_range(np.full((2, 3), np.nan)) == (-1.0, 1.0)


def test_reference_bounds():
    e = np.zeros((2, 3))
    with pytest.raises(ValueError):
        fcd.relative_energies(e, "own_frame", ref_frame=3)
    with pytest.raises(ValueError):
        fcd.relative_energies(e, "ref_method", ref_frame=0, ref=2)


def test_names_and_colors_survive_extxyz(tmp_path):
    frames = _frames(1)
    f = np.zeros((1, 3, 3))
    src = {"T": (np.array([1.0]), f), "1e5": (np.array([2.0]), f + 1)}
    p = tmp_path / "b.extxyz"
    fcd.write_bundle(p, frames, src, atoms=[1], colors=["#002233", "#B02F2C"])
    b = fcd.read_bundle(p)
    assert b["sources"] == ["T", "1e5"] and b["colors"] == ["#002233", "#B02F2C"] and b["atoms"] == [1]
    np.testing.assert_allclose(b["energies"][:, 0], [1.0, 2.0])
    with pytest.raises(ValueError):
        fcd.write_bundle(p, frames, {"a:b": src["T"]}, atoms=[0])
    with pytest.raises(ValueError):
        fcd.write_bundle(p, frames, {"a": src["T"]}, atoms=[0], colors=["002233"])
    with pytest.raises(ValueError):
        fcd.read_metadata(tmp_path / "plain.extxyz") if not (tmp_path / "plain.extxyz").write_text(
            "1\nProperties=species:S:1:pos:R:3\nH 0 0 0\n") else fcd.read_metadata(tmp_path / "plain.extxyz")


def test_old_comma_format_still_reads():
    assert fcd._decode("dft,mlp") == ["dft", "mlp"]
    assert fcd._decode(np.array([0, 1]), int) == [0, 1]
    assert fcd._decode(3, int) == [3]
    assert fcd._decode("s:0,2", int) == [0, 2]


def test_unwrap_bulk_and_many_steps():
    a = Atoms("H", positions=[[1, 1, 4.9]], cell=[5, 5, 5], pbc=True)
    b = Atoms("H", positions=[[1, 1, 0.1]], cell=[5, 5, 5], pbc=True)
    assert fcd.unwrap([a, b])[1].positions[0, 2] == pytest.approx(5.1)      # z unwrapped: frames are 3D periodic
    frames = [Atoms("H", positions=[[(1.5 * i) % 5.0, 1, 1]], cell=[5, 5, 10], pbc=[True, True, False])
              for i in range(10)]
    assert fcd.unwrap(frames)[-1].positions[0, 0] == pytest.approx(13.5)


def _rotate(q, v):
    w, x, y, z = q
    u = np.array([x, y, z])
    return v + 2 * np.cross(u, np.cross(u, v) + w * v)


def test_arrow_rotations():
    rng = np.random.default_rng(3)
    vecs = rng.normal(size=(50, 3))
    vecs[10] = [0, 0, -2.0]                     # exactly anti-parallel to +z
    vecs[11] = [1e-4, 0, -1.0]                  # nearly anti-parallel
    vecs[20] = 0.0                              # zero vector: keeps the previous orientation
    q = fcd.arrow_rotations(vecs)
    for i, v in enumerate(vecs):
        if np.linalg.norm(v) == 0:
            np.testing.assert_allclose(q[i], q[i - 1])
            continue
        np.testing.assert_allclose(_rotate(q[i], np.array([0, 0, 1.0])), v / np.linalg.norm(v), atol=1e-6)
    assert all(np.dot(q[i], q[i - 1]) >= 0 for i in range(1, len(q)))      # no sign flips


def test_evaluate_with_correction():
    from ase.calculators.emt import EMT
    frames = [Atoms("Cu2", positions=[[0, 0, 0], [0, 0, 2.5 + 0.1 * i]], cell=[10, 10, 10]) for i in range(3)]
    e, f = fcd.evaluate(frames, EMT())
    e2, f2 = fcd.evaluate(frames, EMT(), correction=lambda a: (1.0, np.ones((len(a), 3))))
    np.testing.assert_allclose(e2, e - 1.0)
    np.testing.assert_allclose(f2, f - 1.0)


def test_cli_labels_and_array(tmp_path):
    from ase.calculators.singlepoint import SinglePointCalculator
    from ase.io import write
    spec = importlib.util.spec_from_file_location(
        "force_bundle", Path(__file__).resolve().parents[1] / "tools" / "force_bundle.py")
    fb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fb)
    frames, src = _frames(4), _sources(4)
    write(tmp_path / "traj.extxyz", frames)
    lab = []
    for a, e, f in zip(frames, *src["dft"]):
        b = a.copy()
        b.calc = SinglePointCalculator(b, energy=float(e), forces=f)
        lab.append(b)
    write(tmp_path / "labels.extxyz", lab)
    np.savez(tmp_path / "mlp.npz", energies=src["mlp"][0], forces=src["mlp"][1])
    out = tmp_path / "b.extxyz"
    assert fb.main([str(out), "--traj", str(tmp_path / "traj.extxyz"), "--atoms", "0,2",
                    "--source", f"DFT=labels:{tmp_path / 'labels.extxyz'}",
                    "--source", f"MLP=array:{tmp_path / 'mlp.npz'}"]) == 0
    b = fcd.read_bundle(out)
    assert b["sources"] == ["DFT", "MLP"] and b["atoms"] == [0, 2]
    np.testing.assert_allclose(b["forces"][0], src["dft"][1])
    np.testing.assert_allclose(b["energies"][1], src["mlp"][0])


def test_rewrite_frames_read_from_a_bundle(tmp_path):
    frames, src = _frames(), _sources()
    p1, p2 = tmp_path / "a.extxyz", tmp_path / "b.extxyz"
    fcd.write_bundle(p1, frames, src, atoms=[0])
    b = fcd.read_bundle(p1)
    new = {"only": (b["energies"][1] * 2, b["forces"][1])}
    fcd.write_bundle(p2, b["frames"], new, atoms=[1, 2])
    c = fcd.read_bundle(p2)
    assert c["sources"] == ["only"] and "forces__dft" not in c["frames"][0].arrays
    np.testing.assert_allclose(c["energies"][0], src["mlp"][0] * 2)


def test_cli_index_applies_to_sources_and_checks_positions(tmp_path):
    from ase.calculators.singlepoint import SinglePointCalculator
    from ase.io import write
    spec = importlib.util.spec_from_file_location(
        "force_bundle", Path(__file__).resolve().parents[1] / "tools" / "force_bundle.py")
    fb = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fb)
    frames, src = _frames(6), _sources(6)
    write(tmp_path / "traj.extxyz", frames)
    lab = []
    for a, e, f in zip(frames, *src["dft"]):
        b = a.copy()
        b.calc = SinglePointCalculator(b, energy=float(e), forces=f)
        lab.append(b)
    write(tmp_path / "labels.extxyz", lab)
    out = tmp_path / "b.extxyz"
    args = [str(out), "--traj", str(tmp_path / "traj.extxyz"), "--index", "2:5", "--atoms", "0",
            "--source", f"DFT=labels:{tmp_path / 'labels.extxyz'}"]
    assert fb.main(args) == 0                                  # full-length labels, the index picks frames 2..4
    np.testing.assert_allclose(fcd.read_bundle(out)["energies"][0], src["dft"][0][2:5])
    shifted = [a.copy() for a in lab]
    for a in shifted:
        a.positions[0] += 0.1
    write(tmp_path / "bad.extxyz", shifted)
    with pytest.raises(SystemExit):
        fb.main(args[:-1] + [f"DFT=labels:{tmp_path / 'bad.extxyz'}"])
    with pytest.raises(SystemExit):
        fb.main(args + ["--source", f"DFT=labels:{tmp_path / 'labels.extxyz'}"])   # duplicate name


def test_gain_exponent_and_scale():
    f = np.zeros((2, 1, 1, 3))
    f[0, 0, 0] = [1.0, 0, 0]
    f[1, 0, 0] = [1.1, 0.2, 0]
    g = fcd.arrow_vectors(f, [0], "forces", ref=0, gain=5.0)
    np.testing.assert_allclose(g[0, 0, 0], [1.0, 0, 0])                 # reference unchanged
    np.testing.assert_allclose(g[1, 0, 0], [1.5, 1.0, 0])               # 1 + 5 x 0.1, 0 + 5 x 0.2
    v = np.array([[3.0, 4.0, 0.0], [0.0, 0.0, 0.0]])
    w = fcd.scale_vectors(v, scale=2.0, exponent=0.5)
    assert np.linalg.norm(w[0]) == pytest.approx(2.0 * 5.0 ** 0.5)
    np.testing.assert_allclose(w[0] / np.linalg.norm(w[0]), [0.6, 0.8, 0.0])
    np.testing.assert_allclose(w[1], 0.0)
    np.testing.assert_allclose(fcd.scale_vectors(v, 3.0), 3.0 * v)


def test_histograms():
    rel = np.array([[0.0, 1.0, 9.9, 99.0, np.nan], [5.0, 5.0, 5.0, 5.0, 5.0]])
    h = fcd.histograms(rel, 0.0, 10.0, bins=10)
    assert h[0].sum() == 4 and h[0, 0] == 1 and h[0, 1] == 1 and h[0, 9] == 2   # 99 clipped into the last bin
    assert h[1, 5] == 5
    c = fcd.histograms(rel, 0.0, 10.0, bins=10, cumulative=True)
    assert c.shape == (2, 5, 10)
    np.testing.assert_allclose(c[:, -1], h)
    assert c[0, 0].sum() == 1 and c[0, 2].sum() == 3


def test_render_range(tmp_path):
    assert fcd.parse_render_range("3-8:2", 10) == (3, 8, 2)
    assert fcd.parse_render_range("3:8", 10) == (3, 8, 1)
    assert fcd.parse_render_range("", 10) == (0, 9, 1)
    assert fcd.parse_render_range((1, 4), 10) == (1, 4, 1)
    with pytest.raises(ValueError):
        fcd.parse_render_range("5-12", 10)
    frames, src = _frames(), _sources()
    p = tmp_path / "b.extxyz"
    fcd.write_bundle(p, frames, src, atoms=[0], render_range="1-3")
    assert fcd.read_bundle(p)["render_range"] == (1, 3, 1)
    assert fcd.read_metadata(p)["render_range"] == (1, 3, 1)
