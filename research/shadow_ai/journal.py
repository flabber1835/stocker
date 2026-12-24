"""Windows entrypoint. All state is private to this research installation."""
from datetime import UTC, date, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
import forecast

GUARD = timedelta(minutes=2)


def now():
    return datetime.now(UTC)


def parse(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError("timezone required")
    return stamp.astimezone(UTC)


def published(settings):
    result = subprocess.run(
        [str(Path(os.environ["SYSTEMROOT"], "System32", "wsl.exe")),
         "--distribution", settings["distribution"], "--user", settings["reader_user"],
         "--cd", "/", "--exec", "/usr/bin/env", "-i", "PATH=/usr/bin:/bin",
         settings["reader_python"], "-IB", "-", settings["socket"]],
        input=(HERE / "reader.py").read_bytes(), capture_output=True, check=True, timeout=60)
    return json.loads(result.stdout)


def save(path, obj, *, replace=False, deadline=None, clock=now):
    """Publish a flushed file without overwriting an existing prediction."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(json.dumps(obj, indent=2, allow_nan=False).encode() + b"\n")
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            out.close()
            temp.unlink()
            raise
    try:
        if deadline is not None and clock() >= deadline:
            raise TimeoutError("missed opening")
        if replace:
            os.replace(temp, path)
        elif os.name == "nt":
            os.rename(temp, path)  # Windows fails if the destination exists.
        else:
            os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def read_chain(directory):
    head = None
    sessions = set()
    pointer = directory.parent / "head.json"
    expected = json.loads(pointer.read_bytes()) if pointer.exists() else None
    matched = expected is None
    for file in sorted(directory.glob("*.json")):
        record = json.loads(file.read_bytes())
        checksum = record.pop("sha256")
        if (file.stem != record["session"] or record["previous_sha256"] != head
                or checksum != forecast.digest(record)):
            raise ValueError("journal integrity")
        head = checksum
        sessions.add(file.stem)
        if expected == {"session": file.stem, "sha256": head}:
            matched = True
    if not matched:
        raise ValueError("journal head removed")
    if sessions:
        current = {"session": max(sessions), "sha256": head}
        if current != expected:  # Recover an interrupted pointer update.
            save(pointer, current, replace=True)
    return sessions, head


def record_misses(directory, sessions):
    missed = directory.parent / "missed"
    for session in sessions:
        if date.fromisoformat(session).isoformat() != session:
            raise ValueError("gap date")
        missed.mkdir(exist_ok=True)
        path = missed / (session + ".json")
        if not path.exists():
            save(path, {"session": session, "state": "no_valid_forecast"})


def evaluate(directory, payload, ask, clock=now):
    session = payload["session"]
    if date.fromisoformat(session).isoformat() != session:
        raise ValueError("session")
    close = parse(payload["close_utc"])
    opening = parse(payload["open_utc"])
    cutoff = clock()
    recent = payload["recent_sessions"]
    if (close.date().isoformat() != session or opening <= close or recent[-1] != session
            or sorted(set(recent)) != recent):
        raise ValueError("calendar")
    sessions, head = read_chain(directory)
    if sessions and max(sessions) > session:
        raise ValueError("calendar rollback")
    first = directory.parent / "first-session.json"
    if not first.exists() and cutoff < opening:
        save(first, {"session": session})
    since = json.loads(first.read_bytes())["session"] if first.exists() else session
    if session < since:
        raise ValueError("session predates journal")
    status = {"session": session, "next_open_utc": opening.isoformat(),
              "recent_gaps": [s for s in recent[:-1] if s >= since and s not in sessions]}
    record_misses(directory, status["recent_gaps"])
    if session in sessions:
        return dict(status, state="recorded")
    deadline = opening - GUARD
    if cutoff >= deadline or (directory.parent / "missed" / (session + ".json")).exists():
        if first.exists():
            record_misses(directory, [session])
        return dict(status, state="missed" if first.exists() else "outside_window")
    if cutoff < close + timedelta(minutes=15) or payload["snapshot"] is None:
        return dict(status, state="waiting_for_close")
    observation = {"session": session, "close_utc": close.isoformat(),
                   "open_utc": opening.isoformat(), "cutoff_utc": cutoff.isoformat(),
                   "book": payload["snapshot"]}
    answer = forecast.validate(ask(observation))
    completed = clock()
    if not cutoff <= completed < deadline:
        raise TimeoutError("forecast outside window")
    record = {"session": session, "recorded_utc": completed.isoformat(),
              "forecast": answer, "model": forecast.MODEL,
              "prompt_version": forecast.PROMPT_VERSION,
              "prompt_sha256": forecast.digest([forecast.PROMPT, forecast.SCHEMA]),
              "input_sha256": forecast.digest(observation), "input": observation,
              "client_sha256": hashlib.sha256((HERE / "forecast.py").read_bytes()).hexdigest(),
              "reader_sha256": hashlib.sha256((HERE / "reader.py").read_bytes()).hexdigest(),
              "previous_sha256": head}
    record["sha256"] = forecast.digest(record)
    save(directory / (session + ".json"), record, deadline=deadline, clock=clock)
    save(directory.parent / "head.json", {"session": session, "sha256": record["sha256"]}, replace=True)
    return dict(status, state="recorded")


def run(root):
    import msvcrt

    directory = root / "predictions"
    directory.mkdir(exist_ok=True)
    with (root / "run.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return 2
        phase = "read"
        try:
            settings = json.loads((root / "settings.json").read_text(encoding="utf-8-sig"))
            payload = published(settings)
            probe = root / "verified.json"
            if not probe.exists():
                phase = "public_test"
                # One infrastructure check under the scheduled identity, never journaled.
                forecast.predict(settings["cli"], {
                    "test": "Infrastructure check with fictitious holdings. Use public data only.",
                    "cutoff_utc": now().isoformat(), "book": {"holdings": [{"ticker": "SPY", "weight_pct": 100}]}
                })
                save(probe, {"reader_and_public_model_test_utc": now().isoformat(), "model": forecast.MODEL})
            phase = "journal"

            def ask(obs):
                nonlocal phase
                phase = "model"
                result = forecast.predict(settings["cli"], obs)
                phase = "publish"
                return result

            status = evaluate(directory, payload, ask)
        except Exception as error:
            status = {"state": "failed", "phase": phase, "error": type(error).__name__}
        status["checked_utc"] = now().isoformat()
        save(root / "status.json", status, replace=True)
        print(json.dumps(status))
        return int(status["state"] in {"failed", "missed"})


if __name__ == "__main__":
    sys.exit(run(HERE.parent))
