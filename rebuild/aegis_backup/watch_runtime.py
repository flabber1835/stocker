"""One immutable source bundle for the guest and unencrypted cold recovery."""
from hashlib import sha256
import json
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import rehearsal_image as image, roth_runtime as kit


FILES = ("aegis_capture/daily.py", "aegis_capture/rate_rule.py", "aegis_capture/watch.py",
         "deploy/aegis_cold_journal.py", "deploy/aegis_daily.py",
         "stocker_batch/aegis_journal.py", "stocker_batch/aegis_reviewed.py")
BUNDLE = "9c87d2b7508ed93ff19a8c2f22df9bb92e639579c90e092decc00d3506d6a863"
TAR = "48032f63bed7090e7ae486e7471f5a8b4a154dc6ea52899f1bf2fcd4f454fa12"


def sources():
    root = Path(__file__).resolve().parents[1]
    result = {name: image._read(root / name, 1 << 20).decode("utf-8") for name in FILES}
    image.check(all("\r" not in text for text in result.values()))
    return result


def package(code):
    payload = json.dumps(code, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    image.check(tuple(sorted(code)) == FILES and len(payload) <= 1 << 20 and sha256(payload).hexdigest() == BUNDLE)
    return payload


def compose(base, output, code):
    package(code)
    current = {"rebuild/" + name: code[name].encode("utf-8") for name in FILES}
    prior = {name: current.pop(name) for name in (
        "rebuild/deploy/aegis_cold_journal.py", "rebuild/deploy/aegis_daily.py", kit.JOURNAL)}
    note = f"Aegis Max held market recovery 5.68\nBase SHA256 {image.KIT}\nReader SHA256 {BUNDLE}\n"
    kit._repack(base, output, prior, {"rebuild/aegis_capture": None, **current,
                                       "ROTH-RECOVERY.txt": note.encode("ascii")})


def build(base, target):
    return kit._write(base, target, sources, compose, BUNDLE, TAR)


if __name__ == "__main__":
    os.umask(0o077)
    print(json.dumps(build(*(Path(arg).absolute() for arg in sys.argv[1:]))))
