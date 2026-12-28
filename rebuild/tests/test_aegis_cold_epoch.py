"""Verify the input and portfolio fences without a private epoch or broker."""

import gzip
from hashlib import sha256
import io
import json
from types import SimpleNamespace
import zipfile

import numpy as np
import pytest

from tools import aegis_cold_epoch as epoch


@pytest.mark.parametrize("ratio", [1, 2, 4, 1 / 15, 1 / 9600])
def test_pre_adjusted_signal_crosses_boundary_once(ratio):
    row = dict(c=64.78, signal=64.78 * ratio)
    scale = epoch.forward_scale(row, row["signal"], np)
    assert scale == pytest.approx(ratio)
    assert scale * row["c"] == pytest.approx(row["signal"])


@pytest.mark.parametrize("price,signal,last", [(0, 1, 1), (1, np.nan, 1), (1, 1, 0), (1, 2, 4)])
def test_boundary_requires_consistent_price_units(price, signal, last):
    with pytest.raises(ValueError):
        epoch.forward_scale(dict(c=price, signal=signal), last, np)


@pytest.mark.parametrize("fault", ["archive", "source", "override", "missing"])
def test_relocated_sources_are_pinned_before_import(tmp_path, monkeypatch, fault):
    directory = tmp_path / "v5"
    directory.mkdir()
    data = directory / "source.py"
    data.write_bytes(b"raise RuntimeError")
    archive = tmp_path / epoch.ARCHIVE
    inputs = {"v5/source.py": dict(bytes=data.stat().st_size, sha256=epoch.digest(data))}
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("sources.json", epoch.encode(dict(files=inputs, must_remain_absent=["v5/extra.npy"])))
    monkeypatch.setattr(epoch, "FROZEN", sha256(archive.read_bytes()).hexdigest())
    roots = {"v5": directory}
    assert epoch.verify(roots, archive) == 1
    if fault == "source":
        data.write_bytes(b"X" * data.stat().st_size)
    elif fault == "override":
        (directory / "extra.npy").touch()
    elif fault == "missing":
        data.unlink()
    else:
        archive.write_bytes(archive.read_bytes() + b"mutated")
    with pytest.raises((ValueError, FileNotFoundError)):
        epoch.verify(roots, archive)


def arrays(values):
    buf = io.BytesIO()
    np.savez(buf, **values)
    return buf.getvalue()


def simulated():
    monthly = [f"book-{index:02}" for index in range(63)]
    starts = ["main", *monthly[1:]]
    day = "2026-12-24"
    record = dict(date=day, op=1., nav=1.)
    paths = {start: [record] * (60 if start not in monthly[-2:] else 1) for start in ["main", *monthly]}
    portfolio = SimpleNamespace(book=SimpleNamespace(holdings=(), entries=(), history=(), claims=()),
                                model_dump=lambda mode: dict(session=day))
    arms = {s: SimpleNamespace(portfolio=portfolio, data=[r.copy() for r in paths[s]], stop="", stops=[])
            for s in starts}
    ids = {s: np.zeros((len(paths[s]), 20), dtype="u2") for s in starts}
    qty = {s: np.zeros((len(paths[s]), 20), dtype="f8") for s in starts}

    def run(sessions, **kwargs):
        assert list(sessions) == starts and kwargs["raise_errors"] and kwargs["full_paths"] == starts
        return arms

    model = SimpleNamespace(run=run, positions=ids, quantities=qty, prev=([], []), index=[])
    history = SimpleNamespace(Scenario=lambda *args: model, limits={}, direct={"main": "main"}, cal=[day])
    records = {
        "books/paths.json.gz": gzip.compress(epoch.encode(paths)),
        "books/roster.csv": ("family,start\n" + "".join(f"monthly,{s}\n" for s in monthly)).encode(),
        "books/held.npz": arrays(ids),
        "books/qty.npz": arrays(qty),
    }
    return SimpleNamespace(read=records.__getitem__), history, model, arms


def test_rebuilds_only_last_sixty_plus_warming_and_main_book():
    snapshot, history, _, arms = simulated()
    _, state, count = epoch.books(snapshot, history, np)
    assert count == 61 * 60 + 2 and state["books"].keys() == arms.keys()
    assert "book-00" not in state["books"] and "book-62" in state["books"]


@pytest.mark.parametrize("fault", ["position", "quantity", "nav", "opening", "date", "stop", "short"])
def test_rejects_any_historical_divergence_before_publication(fault):
    snapshot, history, model, arms = simulated()
    start = "book-03"
    arm = arms[start]
    if fault == "position":
        model.positions[start][2, 3] = 5
    elif fault == "quantity":
        model.quantities[start][2, 3] = 1e-9
    elif fault == "stop":
        arm.stop = "incomplete"
    elif fault == "short":
        arm.data.pop()
    else:
        arm.data[2]["op" if fault == "opening" else fault] = 0
    with pytest.raises(ValueError):
        epoch.books(snapshot, history, np)
