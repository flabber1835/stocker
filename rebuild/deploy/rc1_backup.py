"""Local-only backups and isolated restore for the RC1 planning and PAPER journals."""

from contextlib import contextmanager
from datetime import date
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import re
import shutil
import tempfile
from uuid import UUID

import psycopg

from deploy import rc1_database as database, rc1_files as files, rc1_retention, shadow_host, staged_work
from deploy.rc1_capacity import RESERVE, check as _space
from deploy.rc1_files import require
from stocker_batch import figi_cache, postgres, rc1_daily, rc1_rehearsal, rc1_report, rc1_restart


KEEP = 7
GENERATION = re.compile(rf"({files.DAY})-([0-9a-f]{{64}})")


class ReviewConflict(ValueError):
    """The latest automatic review conflicts with its permanent opening record."""


def _review_issue(db, root, session, inventory):
    """An intact snapshot may still require human help for tomorrow's review."""
    row = db.execute("""
        SELECT r.account, r.plan_digest, r.leader_marks, r.leader_confirmation, a.evidence
        FROM stocker_rebuild.rc1_rehearsal r JOIN stocker_sim.opening_actions a
          ON (a.session, a.plan_request_id) = (r.session, r.request_id)
        WHERE r.session=%s
    """, (session,)).fetchone()
    if not row:  # The seed has no opening.
        return None
    account, digest, leaders, confirmation, evidence = row
    seal = rc1_daily.automatic_digest(evidence.get("distributions", {}).get("reference"))
    present = f"reviews/{session}.json" in inventory
    if seal is None:  # Manual rehearsals can use reviews outside the daily collection.
        if present:
            dated, _ = rc1_rehearsal.read_review(root / "reviews" / f"{session}.json")
            if rc1_daily.automatic_digest(dated.reference) is not None:
                raise ReviewConflict()
        return None
    receipt = inventory.get(f"daily/{session}.json")
    if receipt is None or receipt.sha256 != seal.hex():
        raise ReviewConflict()
    if not present:
        return "RC1_PUBLISHED_REVIEW_MISSING"
    review, settlement = rc1_restart._review(root, session)
    if not rc1_restart.matches_ordinary_review(review, settlement, account, digest, evidence):
        raise ReviewConflict()
    if leaders != {} or confirmation is not None:
        return "RC1_RELOCATION_REVIEW_REQUIRED"
    return None


def _report(manifest, issue, *, restored=False):
    report = manifest.result()
    if restored:
        report["status"] = "restored-stopped"
    if issue:
        report.update(status="attention", reason=issue, backup_verified=True, review_session=report["published"])
        if restored:
            report["restored_stopped"] = True
    return report


def _observed(dsn, session):
    report = rc1_report.report(dsn, session)
    require(report["status"] == "observed" and report["session"] == str(session))
    return sha256(postgres.canonical_json(report)).hexdigest()


@contextmanager
def _exclusive(state):
    folder = state / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    shadow_host.private(folder, files.DIRECTORY)
    files.sync(state)
    descriptor = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield folder
    finally:
        os.close(descriptor)


def _recheck(state, manifest):
    shadow = shadow_host.settings(state / "shadow.env")
    require(shadow["STOCKER_RC1_SHADOW_ACCOUNT"] == manifest.database.account)
    dsn = shadow["STOCKER_PLANNING_DSN"]
    require(dsn == f"postgresql://rc1_shadow@/planning?host={state}/socket")
    root = state / "captures"
    session = date.fromisoformat(manifest.database.session)
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
        db.read_only = True
        rc1_rehearsal.lock_rehearsal(db)
        # The locked scheduled replay also verifies the report. Never
        # reuse a source connection's results in this isolated journal.
        require(manifest.publication)
        rc1_restart.verify_backup(db, UUID(manifest.database.account), session, manifest.due,
                                  expected_publication=manifest.publication)
        if manifest.formation is not None:
            require(rc1_daily.formation_seed(db, manifest.due) == manifest.formation)
        published = rc1_restart.verify_published_receipts(db, root)
        for path in sorted((root / "daily").glob("*.json")):
            day = date.fromisoformat(path.stem)
            if day not in published:
                rc1_daily.verify_day(db, root, day)
        return _review_issue(db, root, session, manifest.captures)


def _restore(binaries, source, revision, expected, destination):
    require(not os.path.lexists(destination) and destination.resolve() == destination
            and not destination.is_relative_to(source))
    manifest = files.verify(source, revision, expected)
    issue = None

    def finalize():
        nonlocal issue
        files.copy_inputs(source / "captures", destination / "captures", manifest.captures)
        with database._temporary(binaries, destination):
            issue = _recheck(destination, manifest)
        require(files.verify(source, revision, expected) == manifest)
        files.sync(destination)

    database.restore(binaries, source / "database", manifest.database.model_dump(mode="json"),
                     destination, finalize=finalize)
    require(not (destination / "data/postmaster.pid").exists())
    files.sync(destination)
    files.sync(destination.parent)
    return manifest, issue


def _drill_space(parent, source, manifest):
    _space(parent, 3 * sum(f.stat().st_size for f in source.rglob("*") if f.is_file()), len(manifest.captures))


def restore(binaries: Path, source: Path, revision: str, expected: str, destination: Path):
    """The caller supplies a digest retained separately from the trusted local backup."""
    require(source.is_absolute() and destination.is_absolute()
            and not destination.is_relative_to(source.parent))
    shadow_host.private(destination.parent, files.DIRECTORY)
    manifest = files.verify(source, revision, expected)
    require(source.name == f"{manifest.due}-{expected}")
    _drill_space(destination.parent, source, manifest)
    return _report(*_restore(binaries, source, revision, expected, destination), restored=True)


def _drill(binaries, source, revision, expected, parent):
    # A unique private parent prevents accidentally using an existing installation.
    work = Path(tempfile.mkdtemp(dir=parent, prefix=".rc1-"))
    dest = work / "d"
    try:
        if source.parent.name == "backups" and source.parent.parent.parent == parent:
            staged_work.register(source.parent.parent, work, "drill")
        return _restore(binaries, source, revision, expected, dest)
    finally:
        if not os.path.lexists(dest / "data/postmaster.pid") and work.resolve() == work:
            shutil.rmtree(work)


def drill(binaries, source, revision, expected, parent):
    shadow_host.private(parent, files.DIRECTORY)
    manifest = files.verify(source, revision, expected)
    require(source.name == f"{manifest.due}-{expected}")
    _drill_space(parent, source, manifest)
    return _report(*_drill(binaries, source, revision, expected, parent))


def _headers(folder):
    for path in folder.iterdir():
        match = GENERATION.fullmatch(path.name)
        if match:
            shadow_host.private(path, files.DIRECTORY)
            require(files.fingerprint(path / "manifest.json").sha256 == match[2])
            header = files.Manifest.model_validate_json((path / "manifest.json").read_bytes())
            require(header.database.session and str(header.due) == match[1]
                    and header.result()["sha256"] == match[2])
            yield path, header


def retained_receipts(state, account, session, due, days):
    """Read only agreed receipt bytes. Never wait for a backup holding the rehearsal lock."""
    shadow_host.private(state, files.DIRECTORY)
    receipts = {}
    with _exclusive(state) as folder:
        for path, saved in _headers(folder):
            require(session is not None)
            database.validate_header(saved.database)
            require(date.fromisoformat(saved.database.session) <= saved.due)
            require(saved.database.account == str(account) and saved.due <= due
                    and saved.database.session <= str(session))
            # Only receipt evidence is consumed here. Rotation and restore
            # independently validate the full export, including unrelated tables.
            root = path / "captures"
            shadow_host.private(root, files.DIRECTORY)
            shadow_host.private(root / "daily", files.DIRECTORY)
            for day in days:
                name = f"daily/{day}.json"
                original = saved.captures.get(name)
                receipt = root / name
                if original is None:
                    require(not os.path.lexists(receipt))
                    continue
                shadow_host.private(receipt, files.REGULAR)
                info = receipt.lstat()
                require(info.st_nlink == 1 and info.st_size == original.size <= 1024)
                data = receipt.read_bytes()
                require(len(data) == original.size and sha256(data).hexdigest() == original.sha256
                        and receipts.setdefault(day, data) == data)
    return receipts


def _retained_name(saved, name, original, inventory):
    if inventory.get(name) == original:
        return name
    # Only the active, unpublished dated review may move. Sealed inventory
    # validation requires that the moved bytes prove an unresolved review.
    match = re.fullmatch(rf"reviews/({files.DAY})\.json", name)
    require(match and match[1] > saved.database.session and name in inventory)
    return f"reviews/{match[1]}.{original.sha256}.unresolved.json"


def _preserve_reviews(db, root, work, account, session, inventory):
    """Carry prior unresolved bytes only into staging. Recheck all generations at promotion."""
    target = work / "captures"
    for path, saved in _headers(work.parent):
        require(saved.database.account == account)
        for name, original in saved.captures.items():
            if not name.startswith("reviews/") or inventory.get(name) == original:
                continue
            if files.REVIEW_HISTORY.fullmatch(name.removeprefix("reviews/")):
                retained = name
            else:
                retained = _retained_name(saved, name, original, inventory)
                review, settlement = rc1_rehearsal.read_review(target / name)
                pin = db.execute("SELECT review FROM stocker_rebuild.rc1_rehearsal WHERE session=%s",
                                 (review.session,)).fetchone()
                if pin is not None:
                    require(pin == (rc1_rehearsal.review_pin(root, review, settlement),))
                else:
                    require(review.session > session)
            if retained not in inventory:
                source = path / "captures" / name
                require(files.fingerprint(source) == original)
                _space(work, original.size)
                files.copy_file(source, target / retained, original)
                inventory[retained] = original
            require(inventory[retained] == original)
            if retained != name:
                require(rc1_rehearsal.read_review(target / retained)[0].unresolved)
    files.sync(target / "reviews")


def _prune(folder, current, *, staged=None):
    # Check the entire set before removing anything. Distrust calendar and identity changes.
    newest = folder / f"{current.due}-{current.result()['sha256']}"
    candidate = staged or newest
    inventory = []
    for path, header in _headers(folder):
        saved = files.verify(path, header.revision, header.result()["sha256"])
        require(saved.database.account == current.database.account
                and saved.due <= current.due and saved.database.session <= current.database.session)
        for name, original in saved.captures.items():
            retained = _retained_name(saved, name, original, current.captures)
            require(current.captures.get(retained) == original)
        require(saved.database.session != current.database.session or saved.publication == current.publication)
        rc1_retention.verify_history(path / "database", saved.database, candidate / "database", current.database)
        inventory.append((saved.due, path))
    if staged is not None:
        require(not os.path.lexists(newest))
        staged.rename(newest)
        files.sync(folder)
        inventory.append((current.due, newest))
    require((current.due, newest) in inventory)
    keep = set(sorted({day for day, _ in inventory}, reverse=True)[:KEEP])
    for day, path in inventory:
        if day not in keep or (day == current.due and path != newest):
            require(path.parent == folder and path.resolve() == path and path != newest)
            retired = folder / (".retired-" + path.name)
            require(not os.path.lexists(retired))
            path.rename(retired)
            files.sync(folder)
            shutil.rmtree(retired)
    files.sync(folder)


def _unchanged(folder, state, revision, due, session, publication, inventory, formation):
    """A candidate still needs full sealed verification before retention or reuse."""
    snapshot = None
    for _, saved in _headers(folder):
        if (saved.formation != formation or saved.due != due or saved.revision != revision
                or saved.database.session != str(session)
                or saved.publication != publication or any(saved.captures.get(k) != v for k, v in inventory.items())):
            continue
        # Corrected reviews carry archived copies absent from the installation.
        extras = saved.captures.keys() - inventory.keys()
        if any(not k.startswith("reviews/") or not files.REVIEW_HISTORY.fullmatch(Path(k).name) for k in extras):
            continue
        if snapshot is None:
            snapshot = database.fingerprint(state, include_paper=True)
        if snapshot == saved.database:
            return saved
    return None


def _prepare(binaries, state, revision, due, work, dsn):
    root = state / "captures"
    _space(work, 0)
    _space(state, 0)
    with psycopg.connect(dsn, autocommit=True, connect_timeout=5) as db:
        rc1_rehearsal.lock_rehearsal(db)
        if not db.execute("SELECT pg_try_advisory_lock(%s)", (figi_cache.LOCK,)).fetchone()[0]:
            raise database.SnapshotBusy("RC1 inventory busy")
        session, = db.execute("SELECT max(session) FROM stocker_rebuild.rc1_publication").fetchone()
        require(session and session <= due)
        inventory = files.captures(root, sealed=False)
        issue = _review_issue(db, root, session, inventory)
        account = shadow_host.settings(state / "shadow.env")["STOCKER_RC1_SHADOW_ACCOUNT"]
        # Verify first so the report's blocked response cannot mask a journal conflict.
        pins = rc1_restart.verify_backup(db, UUID(account), session, due, source_root=root)
        publication = _observed(dsn, session)
        missing = [str(day) for day in pins if f"daily/{day}.json" not in inventory]
        formation = (rc1_daily.formation_seed(db, due)
                     if session == due and f"daily/{due}.json" not in inventory else None)
        same = _unchanged(work.parent, state, revision, due, session, publication, inventory, formation)
        if same is not None:
            require(files.captures(root, sealed=False) == inventory and _observed(dsn, session) == publication)
            return same, missing, issue
        size, = db.execute("SELECT pg_database_size(current_database())").fetchone()
        # Each private role has CONNECT only for its own database.
        with database._local(state, "paper", reading=True) as paper:
            size += paper.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        evidence = sum(row.size for row in inventory.values())
        _space(work, 3 * size + 2 * evidence, 2 * len(inventory))
        _space(state.parent, 2 * size + evidence, len(inventory))
        snapshot = database.export(binaries, state, work / "database", include_paper=True,
                                   check_space=lambda needed: _space(work, needed + evidence))
        require(snapshot["session"] == str(session))
        files.copy_inputs(root, work / "captures", inventory)
        require(files.captures(root, sealed=False) == inventory and _observed(dsn, session) == publication)
        _preserve_reviews(db, root, work, account, session, inventory)
    manifest = files.Manifest(revision=revision, due=due, database=database.Snapshot.model_validate(snapshot),
                              publication=publication, captures=inventory, formation=formation)
    return manifest, missing, issue


def backup(binaries: Path, state: Path, revision: str, due: date):
    """A failed copy or drill never replaces a completed generation."""
    shadow_host.private(state, files.DIRECTORY)
    # Match provision's home policy. The scratch directory itself is private.
    parent = state.parent.stat()
    require(parent.st_uid == os.getuid() and not parent.st_mode & 0o022)
    dsn = f"postgresql://rc1_shadow@/planning?host={state}/socket"
    with _exclusive(state) as folder:
        work = Path(tempfile.mkdtemp(dir=folder, prefix=".pending-"))
        try:
            registered = staged_work.register(state, work, "backup")
            manifest, missing, issue = _prepare(binaries, state, revision, due, work, dsn)
            if registered:
                os.removexattr(work, staged_work.TAG, follow_symlinks=False)
            digest = manifest.result()["sha256"]
            complete = folder / f"{due}-{digest}"
            if os.path.lexists(complete):
                require(files.verify(complete, revision, digest) == manifest)
                _prune(folder, manifest)
            else:
                require(files.seal(work, manifest) == digest)
                _drill_space(state.parent, work, manifest)
                require(_drill(binaries, work, revision, digest, state.parent) == (manifest, issue))
                _prune(folder, manifest, staged=work)
            report = _report(manifest, issue)
            if missing:
                report["missing_receipts"] = missing
            return report
        finally:
            if work.exists() and work.resolve() == work:
                shutil.rmtree(work)
