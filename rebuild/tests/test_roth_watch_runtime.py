"""The daily guest and portable recovery both trust the same seven sources."""
from hashlib import sha256
from io import BytesIO
import gzip
from pathlib import Path
import subprocess
import sys

import pytest

from aegis_backup import watch_runtime as runtime
from aegis_roth import guest
from tests.test_aegis_roth_runtime import _base, _tar


def test_same_reader_in_guest_and_portable_kit(tmp_path, monkeypatch):
    files = runtime.sources()
    blob = runtime.package(files)
    assert len(files) == 7 and sha256(blob).hexdigest() == runtime.BUNDLE
    frame = len(blob).to_bytes(4) + blob + b"next"
    # Import the mounted modules in a fresh interpreter, with no in-memory
    # fixture or previous journal import to mask a mixed version.
    script = """
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from aegis_roth import guest
guest.install_reader(sys.stdin.buffer)
assert sys.stdin.buffer.read() == b'next'
print(sys.path[0])
"""
    result = subprocess.run([sys.executable, "-IB", "-c", script, str(Path(guest.__file__).resolve().parents[1])],
                            input=frame, capture_output=True, timeout=60, check=True)
    assert result.stdout.strip() and not Path(result.stdout.decode().strip()).exists()
    originals = ["deploy/aegis_cold_journal.py", "deploy/aegis_daily.py", "stocker_batch/aegis_journal.py"]
    before = [("rebuild/" + name, 0o600, b"old") for name in originals]
    base = _base(tmp_path, monkeypatch, before)
    note = (f"Aegis Max held market recovery 5.68\nBase SHA256 {runtime.image.KIT}\n"
            f"Reader SHA256 {runtime.BUNDLE}\n")
    expected = _tar([("rebuild/" + name, 0o600, files[name].encode()) for name in originals] +
                    [("rebuild/aegis_capture", 0o755, None)] +
                    [("rebuild/" + name, 0o644, code.encode()) for name, code in files.items()
                     if name not in originals] + [("ROTH-RECOVERY.txt", 0o644, note.encode())])
    monkeypatch.setattr(runtime, "TAR", sha256(expected).hexdigest())
    output = tmp_path / "watch.tar.gz"
    assert runtime.build(base, output)["trading_enabled"] is False
    assert gzip.decompress(output.read_bytes()) == expected
    with pytest.raises(ValueError):
        runtime.build(base, output)


@pytest.mark.parametrize("case", ("pin", "length", "truncated", "extra", "empty"))
def test_bad_reader_refused_before_import(case):
    files = runtime.sources()
    blob = runtime.package(files)
    if case == "pin":
        blob = blob.replace(b"def ", b"DeF ", 1)
    elif case == "extra":
        files["unexpected.py"] = "pass"
        with pytest.raises(ValueError):
            runtime.package(files)
        return
    count = len(blob) if case != "length" else 1048577
    wire = count.to_bytes(4) + blob
    with pytest.raises(ValueError, match="reader"):
        guest.install_reader(BytesIO(b"" if case == "empty" else wire[:-1] if case == "truncated" else wire))
