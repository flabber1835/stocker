"""Select files from the owner's committed stores. No capture, publication or executable NAS input."""
import json
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aegis_backup import archive_commit as commit, envelope, portable, publish
from stocker_batch.aegis_books import require


def plan(shared, account, source, lineage):
    root = publish._home()
    market = commit.select(root / "shared", shared, lineage)
    result = commit.select(root / "paper", shared, lineage, source, account)
    require(all(result[k] == value for k, value in market.items()) and result["attention"] is False)
    frames, days = commit.references(root / "shared", shared, lineage)
    items = []
    for area, folder, files in (
        (publish.SHARED, "shared", publish._files("shared", shared, frames, days, market)),
        (publish.PAPER, "paper", publish._files("private", source, [account], {}, result)),
    ):
        for name, digest in files.items():
            path = root / folder / name
            size = envelope._regular(path, envelope._LIMIT if name.endswith(".aegis") else 1 << 20).st_size
            items.append(dict(area=area, name=name, sha256=digest, bytes=size))
    return dict(status="verified", trading_enabled=False, files=items, close=market["close"],
                shared_sha256=shared, account_sha256=account, source_sha256=source, lineage=lineage,
                attention=False, held_at_capture=False, stale_at_capture=False)


if __name__ == "__main__":
    os.umask(0o077)
    sys.addaudithook(portable._offline)
    print(json.dumps(plan(*sys.argv[1:]), separators=(",", ":")))
