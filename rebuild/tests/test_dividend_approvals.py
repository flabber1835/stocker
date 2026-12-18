from datetime import datetime, time, timezone
import json

import pytest

from deploy import rc1_files
from stocker_batch import rc1_dividend_approvals as approvals, rc1_rehearsal, v3_posting
from stocker_batch.planning import PlanningRefused
from test_adr_notices import CODE
from test_auto_pending import publish as publish, DAY
from test_dividend_resolution import complete, right, witness


STAMP = int(datetime.combine(DAY, time(22), timezone.utc).timestamp())


def _write(root, source):
    folder = root / "dividend-evidence"
    folder.mkdir(mode=0o700)
    index = folder / f"{DAY}.json"
    response = folder / f"{source.approval}.json"
    response.write_bytes(source.body.encode())
    index.write_text(json.dumps({CODE: source.model_dump(exclude={"body"})}))
    for path in (index, response):
        path.chmod(0o600)
    return index, response


def test_after_sale_use_only_dated_approved_input(publish, tmp_path):
    claim = right("1.00")
    document = witness(complete(1))
    _write(tmp_path, document)
    review = publish(pending=(claim,))
    assert review.pending and review.pending[0].security_id != claim.notice.security_id
    assert review.witnesses == {CODE: document}
    event, = review.releases
    assert event.origin == claim.notice.digest() and event.proof == document.approval
    assert claim.notice.security_id not in review.listings
    v3_posting.check_releases(review, type("Prior", (), {"pending": (claim,)})())


def test_backup_carries_reviewed_proof_and_never_opens_approval_inbox(publish, tmp_path, tmp_path_factory):
    document = witness(complete(1))
    index, _ = _write(tmp_path, document)
    (index.parent / "unused").symlink_to(tmp_path / "missing")
    review = publish(pending=(right("1.00"),))
    inventory = rc1_files.captures(tmp_path, sealed=False)
    assert not any(name.startswith("dividend-evidence/") for name in inventory)
    target = tmp_path_factory.mktemp("sealed")
    rc1_files.copy_inputs(tmp_path, target, inventory)
    assert rc1_files.captures(target, sealed=True) == inventory
    assert not (target / "dividend-evidence").exists()
    restored, _ = rc1_rehearsal.read_review(target / "reviews" / f"{DAY}.json")
    assert restored == review and restored.witnesses == {CODE: document}
    (target / "dividend-evidence").mkdir(mode=0o700)
    with pytest.raises(ValueError):
        rc1_files.captures(target, sealed=True)


@pytest.mark.parametrize("wrong", ["file", "link", "public"])
def test_live_capture_requires_private_real_approval_directory(tmp_path, wrong):
    path = tmp_path / "dividend-evidence"
    if wrong == "file":
        path.write_text("invalid")
    elif wrong == "link":
        path.symlink_to(tmp_path)
    else:
        path.mkdir()
        path.chmod(0o755)
    with pytest.raises(ValueError):
        rc1_files.captures(tmp_path, sealed=False)


def test_no_input_or_disputed_amount_keeps_trading_on_confirmed_assets(tmp_path):
    claim = right("1.00")
    assert approvals.releases(tmp_path, DAY, (claim,), STAMP) == ((), {})
    _write(tmp_path, witness(complete(2)))
    assert approvals.releases(tmp_path, DAY, (claim,), STAMP) == ((), {})


@pytest.mark.parametrize("change", ["index", "directory", "missing", "tamper", "duplicate", "alias", "other",
                                    "symlink", "public", "index-link", "empty"])
def test_changed_approval_or_source_cannot_resolve(tmp_path, change):
    index, response = _write(tmp_path, witness(complete(1)))
    if change == "index":
        index.chmod(0o644)
    elif change == "directory":
        index.parent.chmod(0o755)
    elif change == "missing":
        response.rename(tmp_path / "moved")
    elif change == "tamper":
        response.write_bytes(response.read_bytes()+b" ")
    elif change == "duplicate":
        index.write_text("{" + index.read_text()[1:-1] + "," + index.read_text()[1:])
    elif change == "alias":
        (tmp_path / "alias").hardlink_to(response)
    elif change == "other":
        index.write_text(index.read_text().replace(CODE, "other"))
    elif change in ("symlink", "index-link"):
        path = index if change == "index-link" else response
        path.symlink_to(path.rename(tmp_path / "original"))
    elif change == "public":
        response.chmod(0o644)
    else:
        index.write_text("{}")
    with pytest.raises(PlanningRefused):
        approvals.releases(tmp_path, DAY, (right("1.00"),), STAMP)
