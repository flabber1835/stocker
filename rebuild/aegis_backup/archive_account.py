"""Private invested evidence for one exact, independently verified market replay."""

from datetime import datetime
from hashlib import file_digest
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from aegis_backup import archive_store, capture, database, envelope, journal, recovery
from deploy import rc1_files
from stocker_batch import aegis_journal as log
from stocker_batch.aegis_books import require


FORMAT = "aegis-account/1"
_PIN = r"[a-f0-9]{64}"
_RELEASE = r"max-incident-evidence-[a-f0-9]{12}"
_REVIEW = rf"(?:capture-)?{capture.DAY}(?:-{_PIN})?\.json"
_RECORD = rf"(?:max-incident|max-consumed-{_PIN}|{_RELEASE}/released-[A-Za-z0-9_-]+)\.json"


def _evidence_pin(path, destination):
    info = envelope._regular(path, envelope._PAYLOAD)
    # The incident entry stops dispatch even if its first directory flush failed.
    require(info.st_size > 0 or path.name == capture.incident.NAME)
    if destination is not None:
        with envelope._create(destination) as output:
            return envelope._snapshot(path, info, output)
    with envelope._read(path, info) as stream:
        return file_digest(stream, "sha256").hexdigest()


def _evidence(folder, target=None):
    """Preserve the original review and incident inventory, including empty directories."""
    inventory = {}
    for category, pattern in (("reviews", _REVIEW), ("records", _RECORD)):
        if target is not None:
            (target / category).mkdir(mode=0o700)
        for name, (directory, *_) in sorted(envelope._tree(folder / category).items()):
            relative = f"{category}/{name}"
            if directory:
                require(category == "records" and re.fullmatch(_RELEASE, name))
                inventory[relative] = None
                if target is not None:
                    (target / relative).mkdir(mode=0o700)
            else:
                require(re.fullmatch(pattern, name))
                destination = target / relative if target is not None else None
                inventory[relative] = _evidence_pin(folder / relative, destination)
    return inventory


def _validate(folder, manifest, shared_sha256):
    require(manifest.keys() == {"format", "source_sha256", "shared_sha256", "backup", "paper", "evidence"}
            and manifest["format"] == FORMAT and manifest["shared_sha256"] == archive_store.pin(shared_sha256))
    archive_store.pin(manifest["source_sha256"])
    meta = manifest["backup"]
    require(meta.keys() == {"format", "observed", "close", "lineage", "market", "stops", "mandate"}
            and meta["format"] == capture.FORMAT)
    archive_store.pin(meta["lineage"])
    market = capture.service._Pin.model_validate(meta["market"])
    require(market.captured and market.close <= market.due and str(market.due) == meta["close"])
    stops = meta["stops"]
    require(stops.keys() == {"incident", "manual", "attention"} and all(type(v) is bool for v in stops.values())
            and stops["incident"] == (folder / "records/max-incident.json").is_file())
    require(manifest["evidence"] == _evidence(folder)
            and rc1_files.fingerprint(folder / "paper.dump").sha256 == manifest["paper"]["sha256"])
    return journal.mandate(folder, meta["mandate"])


def export_account(private: Path, folder: Path, source_sha256: str, shared_sha256: str) -> str:
    """Project only private evidence from an already verified Release 2 generation."""
    archive_store.role(private, "private")
    proof = capture.read_json(folder / "database" / database.HEADER)
    require(proof.keys() == {"version", "paper", "shadow"} and proof["version"] == 1)
    with TemporaryDirectory(dir="/var/tmp") as staging:
        target = Path(staging)
        capture._copy(folder / "mandate.json", target / "mandate.json")
        source = folder / "database/paper.dump"
        with envelope._create(target / "paper.dump") as output:
            digest = envelope._snapshot(source, envelope._regular(source, envelope._PAYLOAD), output)
        require(digest == proof["paper"]["sha256"])
        manifest = dict(format=FORMAT, source_sha256=source_sha256, shared_sha256=shared_sha256,
                        backup=capture.read_json(folder / "backup.json"), paper=proof["paper"],
                        evidence=_evidence(folder, target))
        _validate(target, manifest, shared_sha256)
        log.write(target / "account.json", log.encode(manifest))
        return archive_store.put(private, target)


def verify_account(root: Path, private: Path, digest: str, shared_sha256: str, tip: log.Verified,
                   binaries: Path, *, source_sha256: str | None = None) -> dict:
    """Require the exact shared manifest before opening a disposable PAPER database."""
    archive_store.role(private, "private")
    require(log.read(root / "HOLD") == b"OFFLINE RECOVERY ONLY\n")
    folder = root / "account"
    archive_store.open_into(private, digest, folder)
    require({p.name for p in folder.iterdir()} == {"account.json", "paper.dump", "mandate.json", "reviews", "records"})
    manifest = capture.read_json(folder / "account.json")
    binding = _validate(folder, manifest, shared_sha256)
    if source_sha256 is not None:
        require(manifest["source_sha256"] == archive_store.pin(source_sha256))
    meta = manifest["backup"]
    require(meta["close"] == str(tip.reading.session) and meta["lineage"] == tip.lineage)
    history = root / "replay/history"
    envelope._private(history)
    for path in history.iterdir():
        require(re.fullmatch(capture.DAY + r"\.json", path.name))
        envelope._regular(path, envelope._PAYLOAD)
    require(log.digest(log.read(history / f"{tip.reading.session}.json")) == tip.lineage)
    with database._cluster(root, binaries) as (socket, owner):
        database._install(socket, owner, "paper", folder / "paper.dump", binaries, manifest["paper"])
        with database._connect(socket, database.DATABASES["paper"], database.READER) as paper:
            account = journal.verify(paper, folder, binding, tip.reading, history=history)
    stale = recovery._stale(datetime.fromisoformat(meta["observed"]), tip.reading, account["opening"])
    require(log.read(root / "HOLD") == b"OFFLINE RECOVERY ONLY\n")
    return dict(status="verified", close=meta["close"], lineage=tip.lineage, shadow=meta["market"]["close"],
                **account, observed=meta["observed"], trading_enabled=False, held=any(meta["stops"].values()),
                stale=stale, newer_evidence=False, comparison="offline")
