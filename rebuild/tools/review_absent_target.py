"""One retrospective cash-buyer query. No target claim, payment or date inference."""

from datetime import datetime, timezone
from decimal import Decimal
from hashlib import sha256

from stocker_batch import alpaca_paper, postgres, rc1_action_index as actions
from stocker_batch import rc1_actions, rc1_evidence, rc1_formation_inputs as inputs, rc1_history
from stocker_batch.planning import closing_calendar, session_input
from tools import qualify_cash_buyer as buyer
from tools.reviewed_scope import reviewed_index


def _require(ok):
    if not ok:
        raise buyer._invalid()


def _absent(root, panel, lookup, seal, day, symbol, code):
    _require(lookup["schema"] == "asset-link-1" and lookup["study"] == seal
             and lookup["origin"] == alpaca_paper.PAPER_ORIGIN and lookup["path"] == "/v2/assets/" + code)
    received = datetime.fromisoformat(lookup["received"])
    _require(received.utcoffset() == timezone.utc.utcoffset(None)
             and closing_calendar(day).session_close(day).to_pydatetime() <= received <= inputs.now())
    target = lookup["response"]
    identifier = alpaca_paper.parse_nonzero_uuid(target["id"])
    _require(identifier and not {"error", "errors"} & target.keys() and target["status"] == "inactive"
             and target["class"] == "us_equity" and target["symbol"] == symbol
             and target.get("cusip", code) == code and target["exchange"] in rc1_evidence.VENUES)
    for directory in ("event-links", "reference"):
        reader = buyer.rc1_reference.Reader(root / directory, panel.days[-1], None, None)
        request = (lookup["origin"], lookup["path"], None)
        if reader.location(*request)[1].exists():
            saved = reader.read(*request)
            _require(isinstance(saved, dict) and not {"error", "errors"} & saved.keys()
                     and saved.get("cusip", code) == code and all(
                         saved.get(k) == target[k] for k in ("id", "symbol", "class", "exchange", "status")))
    active = inputs.directory(root, panel.days[-1], None, resume=True)
    _require(all(a.asset_id != identifier and a.ticker != symbol for a in active))
    _require(symbol not in {"SPY", "BIL"} and str(identifier) not in panel.stocks
             and all(s.asset.asset_id != identifier and s.asset.ticker != symbol for s in panel.stocks.values()))


def _target_only(index, row, removal):
    symbol, code = row["acquiree_symbol"], row["acquiree_cusip"]
    _require(set(removal) == {"symbol", "cusip", "id", "process_date"}
             and removal["symbol"] == symbol and removal["cusip"] == code)
    # Any alias path needs a first edge at this symbol or identifier.
    hits = [event for event in index.events if any(
        p.symbol == symbol or p.cusip == code or (p.isin or "").startswith("US" + code)
        for p in event.participants)]
    _require(len(hits) == 2 and {str(e.identifier) for e in hits} == {row["id"], removal["id"]})
    return actions.Index(tuple(e for e in index.events if str(e.identifier) != removal["id"]))


def _review(root, panel, capture, index, seal, sidecar, proof, review, approval, study):
    _require(sha256(postgres.canonical_json(review)).hexdigest() == approval and review["study"] == seal
             and review["decision"] == "completed-cash-merger-absent-target-v1")
    links = review["closing_sources"]
    _require(isinstance(links, list) and len(set(links)) >= 2 and all(
        isinstance(link, str) and link.startswith("https://") for link in links))
    _require((capture.start, capture.end) == buyer.action_window(panel.days[0], panel.days[-1]))
    index = reviewed_index(capture, index)

    def single(kind, field):
        record, = [r for r in capture.groups[kind] if rc1_actions.fingerprint(kind, r) == review[field]]
        return record

    row = single("cash_mergers", "merger")
    _require(set(row) == {"id", "acquiree_symbol", "acquiree_cusip", "acquirer_symbol", "acquirer_cusip",
                          "rate", "process_date", "effective_date", "payable_date"})
    removal = single("worthless_removals", "removal")
    day = session_input(row["effective_date"])
    key, = [k for k, stock in panel.stocks.items() if stock.asset.ticker == row["acquirer_symbol"]]
    asset = panel.stocks[key].asset
    fp = buyer.rc1_buyer_evidence.verify(sidecar, seal, row, asset, proof)
    buyer._original(root, panel.days[-1], asset, row["acquirer_cusip"])
    prior = buyer._interval(panel, key, day, study=study)
    _require(review["last_trade"] == str(prior) and review["closed"] == str(day)
             and isinstance(row["rate"], Decimal) and row["rate"].is_finite() and row["rate"] > 0
             and str(row["rate"]) == review["cash"] and session_input(row["payable_date"]) >= day)
    _absent(root, panel, review["target"], seal, day, row["acquiree_symbol"], row["acquiree_cusip"])
    view = _target_only(index, row, removal)
    buyer._scope(view, row, day, prior, fp, panel.events.get((prior, key), ()))
    boundaries = [b for b in panel.boundaries.get(asset.ticker, ()) if b.session == day]
    _require(boundaries == [rc1_history.Boundary(day, identity=fp)])
    return {(day, key): fp}


def prepare(root, panel, capture, index, *, seal, sidecar, proof, review, approval, study=buyer.STUDY):
    """Caller supplies a verified empty-origin panel, reviewed roles and independent pins."""
    try:
        return _review(root, panel, capture, index, seal, sidecar, proof, review, approval, study)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise buyer._invalid() from None
