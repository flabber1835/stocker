"""Single held timing handler inserted immediately before the verified guest's main call."""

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
    from aegis_ira.timing import measure

    result = measure(header["provider"], header["expected"], model)
    require(type(result) is dict)
    if result.keys() == {"conflict"} and result["conflict"] is True:
        return result
    parts = ("first_ms", "second_ms", "clock_ms")
    times = ("setup_ms", *parts, "read_ms", "total_ms")
    require(tuple(result) == ("calls", "assets", "rows1", "rows2", *times, "passed")
            and all(type(v) is int for k, v in result.items() if k != "passed")
            and result["calls"] == 13 and result["assets"] == assets
            and assets <= result["rows1"] == result["rows2"] <= 100000
            and all(1 <= result[k] <= 65000 for k in times)
            and 0 <= sum(result[k] for k in parts) - result["read_ms"] <= 2
            and 0 <= result["setup_ms"] + result["read_ms"] - result["total_ms"] <= 1
            and result["passed"] is (result["read_ms"] <= 2000))
    return result
