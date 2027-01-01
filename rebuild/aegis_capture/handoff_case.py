"""Linux-only synthetic input for handoff.test.mjs, outside Python test discovery."""

from inspect import unwrap
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest


os.umask(0o077)
source = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(source), str(source / "tests")]
from aegis_backup import portable

sys.addaudithook(portable._offline)


def install_watch_wire(sample, trial, patch):
    """Simulate the comparison only. The loader, witness entry and encoder are real."""
    from aegis_capture import spin, watch

    def comparison(*args, proof, evidence, expected):
        assert args == trial.args and evidence is True and expected == spin.HELD
        _, pins, frame, root, digest = args
        assert Path(watch.__file__) == root / "reviewed/aegis_capture/watch.py"
        day = json.loads((frame / "day.json").read_bytes())
        event = dict(receipt=day["receipt_sha256"], observation=day["digest"], action_reviews=[],
                     supplement=sample.log.digest((frame / "context.json").read_bytes()))
        trial.stages.append("wire")
        proof.completed = 2
        return sample.probe._evidence("R567|WATCH|63|60", pins, digest, sample.log.encode(event), "e" * 64, [])

    patch.setattr(sample.probe, "_run", comparison)


def exercise(run, actual):
    """Use the trial's simulated market and independent store through the real guest pipe."""
    receive = run.__globals__["receive"]
    duplicate = actual in ("duplicate", "duplicate_other")
    spin = duplicate or actual in ("spin", "spin-witness", "spin-mismatch")
    with TemporaryDirectory() as temp, pytest.MonkeyPatch.context() as patch:
        root = Path(temp)
        cases = []

        def load(*args):
            folder = receive(*args)
            if folder == root / "day":
                # Import the fixture only after the verified helpers are in place.
                import test_roth_rate_replay as sample

                assert Path(sample.probe.__file__) == root / "reviewed/aegis_capture/replay.py"
                original = Path.cwd() / "original"
                pins = json.loads(Path("guest/inputs/pins.json").read_bytes())
                guest = SimpleNamespace(shared=root / "shared", pins=pins, original=original)
                # Use exactly what the guest received instead of generating another day.
                patch.setattr(sample, "_frame", lambda path, day: path)
                trial = unwrap(sample.trial)(guest, patch, Path.cwd())
                trial.dual = actual == "R548.TWO.63.60"
                if actual in ("watch", "watch-wrong"):
                    install_watch_wire(sample, trial, patch)
                elif actual == "notices":
                    from test_roth_announcements import install_notice
                    install_notice(trial, patch)
                elif actual == "inventory":
                    from test_roth_spin import install_inventory
                    install_inventory(trial, patch)
                elif duplicate:
                    from test_roth_spin import install_duplicate
                    install_duplicate(trial, patch, old_cusip="Y2573F102" if actual == "duplicate" else "594918104")
                elif spin:
                    from test_roth_spin import install_spin
                    install_spin(trial, patch)
                cases.append(trial)
            return folder

        patch.setitem(run.__globals__, "receive", load)
        try:
            run(root, "restore", sys.stdin.buffer, sys.stdout.buffer)
        except ValueError:
            if not (root / "reviewed").exists():
                # A bad header must stop before receiving any code or market data.
                assert not cases and not (root / "shared").exists()
                raise SystemExit(4) from None
            # A mismatched helper is refused before importing or receiving market data.
            assert (root / "reviewed/aegis_capture/replay.py").is_file()
            assert "aegis_capture" not in sys.modules and not (root / "shared").exists()
            raise SystemExit(3) from None
        case, = cases
        if actual in ("watch", "watch-wrong"):
            assert case.stages == (["wire"] if actual == "watch" else [])
            return
        if actual in ("spin-mismatch", "duplicate_other", "inventory"):
            assert case.stages == ["strict", "build"] and not case.audits
            assert not case.advances
            assert all(not path.exists() for path in case.scratch)
            return
        if actual == "notices" or spin:
            assert case.stages == (["strict", "build", "strict", "build", "restore"]
                                   if spin else ["strict", "build"])
            assert Path(sys.modules["aegis_capture.notices"].__file__) == root / "reviewed/aegis_capture/notices.py"
        else:
            assert case.stages == ["strict", "build", "dual", "restore", "dual"]
            assert "aegis_capture.notices" not in sys.modules
        if spin:
            assert Path(sys.modules["aegis_capture.spin"].__file__) == root / "reviewed/aegis_capture/spin.py"
            assert len(case.audits) == 2 and case.audits[0] == case.audits[1]
            assert [row["rule"] for row in case.audits[0]] == ["unowned-rate", "spin-identity"]
        else:
            assert "aegis_capture.spin" not in sys.modules
        assert all(not path.exists() for path in case.scratch)


if __name__ == "__main__":
    from test_aegis_roth_guest import guest_home

    assert not any(Path.cwd().iterdir())
    with pytest.MonkeyPatch.context() as patch:
        unwrap(guest_home)(Path.cwd(), patch)
