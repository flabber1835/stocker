"""Narrow mode handler inserted before the pinned 5.9 main call."""

from decimal import Decimal
import json
import re
import sys


def run(root, mode, pipe):
    from stocker_batch.json_fields import unique_keys

    host = sys.modules["__main__"]
    read, require = host.read_exact, host.require
    require(mode in ("project", "session"))
    offline = mode == "project"
    header = json.loads(read(pipe, int.from_bytes(read(pipe, 2))), object_pairs_hook=unique_keys)
    require(type(header) is dict and header.keys() ==
            ({"cash"} if offline else {"provider", "expected", "owner"}))
    allowed = {"sizing.py"} if offline else {"observer.py", "session.py", "evidence.py", "funding.py"}
    folder = root / "aegis_ira"
    host.read_set(pipe, folder, allowed.__contains__, 1 << 20)
    require({p.name for p in folder.iterdir()} == allowed)
    size = int.from_bytes(read(pipe, 4))
    require(0 < size <= (512 << 10 if offline else 8192))
    model = json.loads(read(pipe, size), object_pairs_hook=unique_keys)
    require(type(model) is dict and not pipe.read(1))

    # No module containing provider or account data is written to scratch.
    sys.path.insert(0, str(root))
    if offline:
        from aegis_ira.sizing import rehearse

        cash = header["cash"]
        require(type(cash) is str and re.fullmatch(r"(?:0|[1-9][0-9]{0,15})\.[0-9]{2}", cash)
                and Decimal(cash) > 0)
        result = rehearse(model, Decimal(cash))
        require(result.keys() == {"funding", "equities", "sleeve"} and result["funding"] == "illustrated"
                and type(result["equities"]) is int and 0 <= result["equities"] <= 20
                and type(result["sleeve"]) is bool and (result["equities"] or result["sleeve"]))
    else:
        from aegis_ira.funding import compare

        result = compare(header["provider"], header["expected"], header["owner"], model)
        if result.keys() == {"conflict"} and result["conflict"] is True:
            return result
        require(result.keys() == {"matched", "missing", "window"} and result["matched"] is True
                and type(result["missing"]) is int and result["missing"] in (0, 2, 4, 6)
                and result["window"] in ("preopen", "opening"))
    return result
