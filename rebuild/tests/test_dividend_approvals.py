from datetime import datetime, time, timezone
import json

import pytest

from stocker_batch import rc1_dividend_approvals as approvals, v3_posting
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
