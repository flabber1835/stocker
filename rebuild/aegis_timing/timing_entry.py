"""One held directory comparison inserted before the verified guest's main call."""

import json
import sys


def run(root, mode, pipe):
    from stocker_batch.json_fields import unique_keys

    host = sys.modules["__main__"]
    read, require = host.read_exact, host.require
    require(mode == "session")
    header = json.loads(read(pipe, int.from_bytes(read(pipe, 2))), object_pairs_hook=unique_keys)
    require(type(header) is dict and header.keys() == {"provider", "expected"})
    allowed = {"observer.py", "session.py", "evidence.py", "timing.py"}
    folder = root / "aegis_ira"
    host.read_set(pipe, folder, allowed.__contains__, 1 << 20)
    require({p.name for p in folder.iterdir()} == allowed)
    size = int.from_bytes(read(pipe, 4))
    require(0 < size <= 8192)
    model = json.loads(read(pipe, size), object_pairs_hook=unique_keys)
    require(type(model) is dict and type(model.get("assets")) is list and 1 <= len(model["assets"]) <= 21
            and not pipe.read(1))
    assets = len(model["assets"])
    sys.path.insert(0, str(root))
    from aegis_ira.timing import directory_probe

    result = directory_probe(header["provider"], header["expected"], model)
    require(type(result) is dict)
    if result.keys() == {"conflict"} and result["conflict"] is True:
        return result
    parts = ("setup_ms", "account_ms", "headers1_ms", "body1_ms", "validate1_ms",
             "headers2_ms", "body2_ms", "validate2_ms")
    sizes = ("bytes1", "bytes2", "decoded2")
    require(tuple(result) == ("calls", "assets", "rows1", "rows2", "gzip", *parts, *sizes, "total_ms")
            and all(type(v) is int for k, v in result.items() if k != "gzip")
            and result["calls"] == 3 and result["assets"] == assets
            and assets <= result["rows1"] == result["rows2"] <= 100000
            and type(result["gzip"]) is bool and (result["gzip"] or result["bytes2"] == result["decoded2"])
            and all(1 <= result[k] <= 9_999_999 for k in sizes)
            and all(1 <= result[k] <= 60_000 for k in (*parts, "total_ms"))
            and 0 <= sum(result[k] for k in parts) - result["total_ms"] <= 7)
    return result
