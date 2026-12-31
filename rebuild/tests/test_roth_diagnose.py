"""Exercise only a synthetic guest in an isolated Python process."""

from pathlib import Path
import re
import subprocess
import sys

import pytest

from aegis_capture import diagnose


def test_collection_code_excludes_unlisted_frames_and_exception_values():
    try:
        raise ValueError("private message")
    except ValueError as exc:
        assert diagnose._failure_code(exc) == "C532.10"


BASE = Path(__file__).resolve().parents[1]
WRAPPER = (BASE / "aegis_capture/diagnose.py").read_text(encoding="utf-8")
PREFIX = "__name__='aegis_diagnostic'\n"
CODE = rb"C532\.[0-9]{2}(?:\.[0-9]{2}-[0-9]{1,4}){0,4}"


def simulate(guest, *args, check=""):
    script = PREFIX + guest + "\n" + WRAPPER + "\n" + check
    result = subprocess.run([sys.executable, "-IB", "-c", script, *args], input=b"",
                            capture_output=True, timeout=10)
    assert result.returncode == 0 and not result.stderr
    assert re.fullmatch(CODE, result.stdout)
    return result.stdout


def test_appended_script_compiles_without_running_the_installed_guest():
    original = (BASE / "aegis_roth/guest.py").read_text(encoding="utf-8")
    assert len(WRAPPER.encode("utf-8")) < 10_000
    compile(PREFIX + original + "\n" + WRAPPER, "<string>", "exec")


GUEST = """events = []
def main():
    events.append("entered")
    try:
        sys.stdout.buffer.write(b"private frame")
        sys.stdout.flush()
        os.write(1, b"private direct output")
        os.write(2, b"private error")
        print("private delayed output")
        perform()
    finally:
        events.append("finished")
"""
ONCE = "assert events == ['entered', 'finished']"


def test_success_discards_all_output_and_completes_cleanup_once():
    assert simulate(GUEST + "def perform(): pass", "collect", check=ONCE) == b"C532.00"


@pytest.mark.parametrize("args", [(), ("advance",), ("restore",), ("seed",), ("collect", "extra")])
def test_only_one_collect_action_can_enter_guest(args):
    assert simulate(GUEST, *args, check="assert not events") == b"C532.01"


@pytest.mark.parametrize("kind, category", [
    ("ValueError", "10"), ("PermissionError", "02"), ("SystemExit", "19"),
    ("BaseException", "89"), ("KeyboardInterrupt", "18"),
])
def test_exact_original_guest_lines_without_text_or_payload(kind, category):
    code = simulate(GUEST + f"def perform(): raise {kind}('private data')", "collect", check=ONCE)
    assert code == f"C532.{category}.01-10.01-13".encode("ascii")


def test_cleanup_failure_cannot_report_success():
    guest = "def main():\n    try: pass\n    finally: raise OSError('private path')"
    assert simulate(guest, "collect") == b"C532.05.01-3"


def test_only_last_four_allowlisted_locations_survive():
    guest = """def main(): step()
def step(): nested()
def nested(): again()
def again(): collect()
namespace = {"__name__": "aegis_roth.collect"}
exec('def collect(): ignored()', namespace)
collect = namespace["collect"]
other = {"__name__": "private.package"}
exec('def ignored(): raise KeyError("private record")', other)
namespace["ignored"] = other["ignored"]
"""
    assert simulate(guest, "collect") == b"C532.07.01-2.01-3.01-4.02-1"


def test_out_of_range_source_lines_cannot_break_the_protocol():
    guest = r"""def main(): collect()
ns = {"__name__": "aegis_roth.collect"}
exec("\n" * 9999 + 'def collect(): raise ValueError("private record")', ns)
collect = ns["collect"]
"""
    assert simulate(guest, "collect") == b"C532.10.01-1"


@pytest.mark.parametrize("cause,category", [("TimeoutError", "21"), ("ValueError", "24")])
def test_provider_hidden_failure_reveals_category_and_location_only(cause, category):
    guest = r"""def main(): provider()
failure = type("SourceUnavailable", (ValueError,), {"__module__": "deploy.aegis_context"})
ns = {"__name__": "aegis_roth.provider", "failure": failure}
exec("def provider():\n    try: raise Fault('private body')\n    except Exception: raise failure('private key') from None", ns)
provider = ns["provider"]
""" + f'ns["Fault"] = {cause}'
    assert simulate(guest, "collect") == f"C532.{category}.01-1.03-3.03-2".encode("ascii")
