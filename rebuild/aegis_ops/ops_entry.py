"""Mode handler loaded with the pinned 5.9 isolated launcher, before its main()."""
import json
import sys


def run(root, mode, pipe):
    from stocker_batch.json_fields import unique_keys
    # The parent inserts this module after the unchanged entry definitions.
    host = sys.modules["__main__"]
    require, read = host.require, host.read_exact
    require(mode in ("project", "session"))
    offline = mode == "project"
    header = json.loads(read(pipe, int.from_bytes(read(pipe, 2))), object_pairs_hook=unique_keys)
    require(header.keys() == (set() if offline else {"provider", "expected"}))
    names = ({"sizing.py", "guard.py", "guard_journal.py", "guard_recovery.py", "broker.py",
              "execution.py", "execution_recovery.py", "transition.py", "vault.py", "qualification.py"}
             if offline else {"observer.py", "session.py", "evidence.py"})
    folder = root / "aegis_ira"
    host.read_set(pipe, folder, names.__contains__, 1 << 20)
    require({item.name for item in folder.iterdir()} == names)
    size = int.from_bytes(read(pipe, 4))
    require(0 < size <= (512 << 10 if offline else 8192))
    model = json.loads(read(pipe, size), object_pairs_hook=unique_keys)
    require(not pipe.read(1))
    sys.path.insert(0, str(root))
    if offline:
        from aegis_ira.qualification import drill
        return drill(model, root, host.KIT / "runtime/pg16/bin")
    from aegis_ira import evidence, session
    provider, expected = header["provider"], header["expected"]
    verified = []
    report, _ = evidence.inspect(provider, expected, model, on_identity=verified.append)
    if report["issue"] == "identity":
        return {"conflict": True}
    if not verified:
        return {"evidence": report, "value": {"issue": "account"}, "detail": "account"}
    account, = verified
    value, detail = session.diagnose(provider, expected, {"deadline": model["deadline"]}, account=account)
    if value.get("issue") == "identity":
        return {"conflict": True}
    return {"evidence": report, "value": value, "detail": detail}
