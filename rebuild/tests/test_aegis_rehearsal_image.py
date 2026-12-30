"""Offline image construction, authentication and split selection guards."""

import hashlib
from io import BytesIO
import json
import tarfile

import pytest

from aegis_backup import rehearsal_image as image, rehearsal_selection as selection


def digest(value):
    return hashlib.sha256(value).hexdigest()


def ubuntu():
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as base:
        for name in ("etc/wsl-distribution.conf", "etc/wsl.conf", "usr/bin/env"):
            image._add(base, name, b"sample")
    return buf.getvalue()


def test_replaces_only_the_verified_image_defaults(tmp_path, monkeypatch):
    data = ubuntu()
    inp = BytesIO(data)
    output = BytesIO()
    with tarfile.open(fileobj=output, mode="w") as target:
        with pytest.raises(ValueError):
            image.base(inp, target)
        monkeypatch.setattr(image, "UBUNTU", digest(data))
        image.base(inp, target)
    output.seek(0)
    with tarfile.open(fileobj=output) as rebuilt:
        assert rebuilt.getnames() == ["usr/bin/env", "etc/wsl.conf"]
        assert rebuilt.extractfile("usr/bin/env").read() == b"sample"
        assert rebuilt.extractfile("etc/wsl.conf").read() == image.CONFIG
        assert b"systemd=false" in image.CONFIG and image.CONFIG.count(b"enabled=false") == 2


def test_payload_allowlist_and_pins(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    for area in ("shared", "private"):
        (root / area).mkdir()
    pins = dict(source_sha256=digest(b"snapshot"), shared_sha256=digest(b"market"),
                account_sha256=digest(b"private"), lineage="d"*64, close="2026-12-29", opening="2026-12-30")
    (root / "pins.json").write_text(json.dumps(pins))
    (root / "kit.tar.gz").write_bytes(b"software")
    (root / "full.aegis").write_bytes(b"snapshot")
    leaf = "aegis-archive.role"
    (root / "shared" / leaf).write_bytes(b"market")
    item = dict(area="Shared", name=leaf, sha256=digest(b"market"), bytes=6)
    plan = dict(pins, status="verified", trading_enabled=False, attention=False, files=[item])

    def package(spec):
        target = BytesIO()
        with tarfile.open(fileobj=target, mode="w") as output:
            image.payload(root, spec, output)
        target.seek(0)
        with tarfile.open(fileobj=target) as parts:
            return parts.getnames()

    with pytest.raises(ValueError):
        package(plan)
    monkeypatch.setattr(image, "KIT", digest(b"software"))
    assert image.ROOT + "/inputs/shared/" + leaf in package(plan)
    for corrupt in (dict(plan, attention=True), dict(plan, trading_enabled=True),
                    dict(plan, files=[item, item]), dict(plan, files=[dict(item, name="../kit.tar.gz")]),
                    dict(plan, files=[dict(item, sha256="e"*64)])):
        with pytest.raises(ValueError):
            package(corrupt)
    (root / "private" / "extra").write_bytes(b"unauthorized")
    with pytest.raises(ValueError):
        package(plan)


def test_select_committed_references_only(tmp_path, monkeypatch):
    shared, account, source, lineage = (n * 64 for n in "abcd")
    monkeypatch.setattr(selection.publish, "_home", lambda: tmp_path)
    market = dict(close="2026-12-29", shared_sha256=shared)
    result = dict(market, attention=False)
    monkeypatch.setattr(selection.commit, "select", lambda folder, *args: market if folder.name == "shared" else result)
    monkeypatch.setattr(selection.commit, "references", lambda *args: ({shared, "e"*64}, {}))
    for label, key, frames, receipt in (("shared", shared, [shared, "e"*64], market), ("private", source, [account], result)):
        folder = tmp_path / ("shared" if label == "shared" else "paper")
        folder.mkdir(mode=0o700)
        for name in (*selection.publish._files(label, key, frames, {}, receipt), "ignored"):
            file = folder / name
            file.write_bytes(b"x" * 30)
            file.chmod(0o600)
    plan = selection.plan(shared, account, source, lineage)
    assert len(plan["files"]) == 7 and all(part["name"] != "ignored" for part in plan["files"])
    assert plan["files"][-1]["name"] == source + ".verified.json"
    result["attention"] = True
    with pytest.raises(ValueError):
        selection.plan(shared, account, source, lineage)
