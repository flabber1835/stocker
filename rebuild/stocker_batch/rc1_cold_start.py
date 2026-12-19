"""Run an isolated, fresh, no-order RC1 formation or reproduce it offline."""

import argparse
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from fcntl import LOCK_EX, LOCK_NB, flock
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path

from . import alpaca_paper, figi, postgres, rc1_actions, rc1_online
from . import rc1_formation as formation, rc1_formation_inputs as inputs
from .planning import PlanningRefused, decimal_text, session_input


SEAL = "inputs.sha256"
REPORT = "formation.json"


@contextmanager
def _locked(root):
    inputs.private(root)
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        flock(fd, LOCK_EX | LOCK_NB)
        inputs.private(root)
        yield
    finally:
        os.close(fd)


def _capital(cash):
    if not cash.is_finite() or cash <= 0 or cash.adjusted() > 24 or cash.as_tuple().exponent < -12:
        raise inputs.invalid()
    return decimal_text(cash)


def _request(root, day, cash, online, *, resume=False):
    path = root / "request.json"
    record = dict(session=str(day), cash=_capital(cash), start=sha256((root / "start.gz").read_bytes()).hexdigest())
    if (resume or not online) and path.is_file() and path.read_bytes() == postgres.canonical_json(dict(record, version=1)):
        return 1
    inputs.freeze(path, postgres.canonical_json(dict(record, version=2)), online)
    return 2


def _reader(request, report, digest):
    """The old calculation may only reproduce a previously published report."""
    scope = rc1_actions.DELIVERY_SCOPE
    if report is not None:
        try:
            saved = json.loads(report.read_bytes(), object_pairs_hook=postgres.unique_keys)
        except (ValueError, RecursionError):
            raise inputs.invalid() from None
        if not isinstance(saved, dict) or saved.get("inputs") != digest:
            raise inputs.invalid()
        if "action_scope" not in saved:
            scope = None
        elif saved["action_scope"] == rc1_actions.PREVIOUS_SCOPE:
            scope = rc1_actions.PREVIOUS_SCOPE
        elif saved["action_scope"] != scope:
            raise inputs.invalid()
        if request == 1 and saved.get("version") == "rc1-formation-3" and scope is None:
            return formation.verify_legacy, scope
        if saved.get("version") == "rc1-formation-4":
            return formation.verify_v4, scope
        if saved.get("version") != formation.VERSION or scope is None:
            raise inputs.invalid()
    return formation.replay, scope


def _receipt(root, online=False):
    inputs.private(root)
    manifest = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path not in (root / REPORT, root / SEAL):
            with path.open("rb") as handle:
                manifest[path.relative_to(root).as_posix()] = file_digest(handle, "sha256").hexdigest()
    digest = sha256(postgres.canonical_json(manifest)).hexdigest()
    inputs.freeze(root / SEAL, digest.encode(), online)
    return digest


def acquire(root, day, cash, client, source, mapper, *, resume=False):
    _capital(cash)
    if client is None or source is None or mapper is None:
        raise inputs.invalid()
    universe = inputs.directory(root, day, client, resume=resume)
    with _locked(root):
        if (root / REPORT).exists() or (root / SEAL).exists():
            raise inputs.invalid()
        _request(root, day, cash, True, resume=resume)
        for name in ("classifications", "actions", "contracts", "reference", "event-links", "quotes"):
            (root / name).mkdir(mode=0o700, exist_ok=True)
        counts = inputs.classify(root, universe, mapper)
        panel = formation.panel(root, day, universe, source, client)
        if inputs.active(client) != universe:
            raise PlanningRefused("RC1_FORMATION_DIRECTORY_CHANGED", "Start again with stable identities")
        _receipt(root, online=True)
        return dict(listings=len(universe), verified=len(panel.stocks), **counts)


def _bind(root, extra, digest, online=False):
    inputs.private(extra)
    if (extra.is_relative_to(root) or root.is_relative_to(extra)
            or (root / "special-proof").exists() or (root / "leader-proof").exists()):
        raise inputs.invalid()
    inputs.freeze(extra / "origin.sha256", digest.encode(), online)


def supplement(root, day, cash, extra, client, source):
    """Add identity evidence and domestic special prices outside a frozen earlier acquisition."""
    with _locked(root):
        if (client is None or source is None or (root / REPORT).exists()
                or not extra.is_absolute() or extra.resolve() != extra or extra.exists()
                or extra.is_relative_to(root) or (root / "special-proof").exists()
                or (root / "leader-proof").exists()):
            raise inputs.invalid()
        universe = inputs.directory(root, day, None, resume=True)
        _request(root, day, cash, False)
        digest = _receipt(root)
        client.account()
        extra.mkdir(mode=0o700)
        with _locked(extra):
            _bind(root, extra, digest, True)
            for name in ("event-links", "quotes"):
                (extra / name).mkdir(mode=0o700)
            data = formation.panel(root, day, universe, evidence=(extra, source, client))
            if inputs.active(client) != universe or _receipt(root) != digest:
                raise inputs.invalid()
            return dict(status="supplemented", inputs=digest, evidence=_receipt(extra, online=True),
                        continuing=len(data.continuing), special=len(data.domestic_special))


def qualify(root, day, cash, *, verify=False, evidence=None):
    return _calculate(root, day, cash, verify=verify, evidence=evidence)[0]


def _calculate(root, day, cash, *, verify, evidence):
    """No provider objects or broker connections are constructed here."""
    with _locked(root):
        report = root / REPORT
        if report.exists() != verify:
            raise inputs.invalid()
        universe = inputs.directory(root, day, None, resume=True)
        request = _request(root, day, cash, False)
        digest = _receipt(root)
        replay, scope = _reader(request, report if verify else None, digest)
        counts = inputs.classify(root, universe, None)
        if evidence is not None:
            _bind(root, evidence, digest)
            companion = _receipt(evidence)
            panel = formation.panel(root, day, universe, evidence=(evidence, None, None), scope=scope)
        else:
            panel = formation.panel(root, day, universe, scope=scope)
        result = replay(panel, cash)
        if postgres.canonical_json(result) != postgres.canonical_json(replay(panel, cash)):
            raise PlanningRefused("RC1_FORMATION_DIVERGED", "Reproduce the entire formation")
        if not verify and result.get("version") != formation.VERSION:
            raise inputs.invalid()
        result.update(inputs=digest, session=str(day), listings=len(universe),
                      classifications=counts, verified=len(panel.stocks))
        if scope is not None:
            result["action_scope"] = scope
        if evidence is not None:
            if _receipt(evidence) != companion:
                raise inputs.invalid()
            result["evidence"] = companion
        raw = postgres.canonical_json(result)
        if _receipt(root) != digest:
            raise inputs.invalid()
        inputs.freeze(report, raw, not verify)
        last = result["trail"][-1]
        summary = dict(status="verified" if verify else "formed", inputs=digest,
                       sha256=sha256(raw).hexdigest(), closes=len(result["trail"]),
                       **{key: last[key] for key in ("session", "opening", "exposure", "holdings", "nav")})
        return summary, result, panel


def run(root, day, cash, *, resume=False, verify=False, evidence=None):
    _capital(cash)
    if evidence is not None and (not (resume or verify) or not (root / SEAL).is_file()):
        raise inputs.invalid()
    if verify and resume or resume and (root / REPORT).exists():
        raise inputs.invalid()
    if not verify and not (resume and (root / SEAL).exists()):
        client = alpaca_paper.client_from_environment()
        if isinstance(client, dict):
            raise inputs.invalid()
        acquire(root, day, cash, client, rc1_online.Source(), figi.Mapper(), resume=resume)
    return qualify(root, day, cash, verify=verify, evidence=evidence)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=session_input)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--cash", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--verify", action="store_true")
    mode.add_argument("--resume", action="store_true")
    mode.add_argument("--supplement", type=Path)
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.supplement:
            client = alpaca_paper.client_from_environment()
            if args.evidence is not None or isinstance(client, dict):
                raise inputs.invalid()
            summary = supplement(args.directory, args.session, Decimal(args.cash), args.supplement,
                                 client, rc1_online.Source())
        else:
            summary = run(args.directory, args.session, Decimal(args.cash),
                          resume=args.resume, verify=args.verify, evidence=args.evidence)
    except PlanningRefused as error:
        summary = dict(status="blocked", reason=error.reason)
    except (InvalidOperation, ValueError, OSError, KeyError, TypeError, alpaca_paper.PaperReadBlocked):
        summary = dict(status="blocked", reason="RC1_FORMATION_INVALID")
    print(json.dumps(summary, sort_keys=True))
    return int(summary["status"] == "blocked")


if __name__ == "__main__":
    raise SystemExit(main())
