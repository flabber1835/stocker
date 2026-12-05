"""Append-only revision accounting for qualified Alpaca cash activities."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from uuid import UUID

from sentinel.execution import broker_cash
from sentinel.execution.numeric import exact_decimal


PREFIX = "broker-cash-revision:v1:"
FULL_REPLACEMENT = "ALPACA_CASH_FULL_REPLACEMENT_V1"
_PUBLICATION_ID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}\Z")
_CASH_TYPES = frozenset({"CSD", "CSW", "ACATC", "JNLC", "DIV", "FEE", "INT"})
_CASH_TYPES_V2 = _CASH_TYPES | broker_cash.EXTERNAL_ACTIVITY_TYPES | frozenset({
    "WH", "CGD", "CIL", "DIVNRA", "DIVWH", "DIVCGL", "DIVCGS", "DIVFEE",
    "DIVFT", "DIVROC", "DIVTW", "DIVTXEX", "CFEE", "INTNRA", "INTTW", "PTC", "PTR"})
_CASH_DIVIDENDS = frozenset({"CDIV", "SPD", "ROC"})
V2_SCHEMA = "broker-cash-revision/v2"
_RELATION_FIELDS = frozenset({
    "asset_id", "ca_id", "group_id", "cusip", "external_id", "journal_id",
    "order_id", "parent_id", "request_id", "symbol",
})


class CashRevisionRefused(broker_cash.BrokerCashAuthorityRefused):
    pass


@dataclass(frozen=True)
class NativePosting:
    reference: str
    event_id: str
    predecessor: str | None
    activity_type: str
    subtype: str | None
    settlement_day: date
    amount: Decimal
    relationship: str
    wire: str


@dataclass(frozen=True)
class CashRevision:
    before: NativePosting
    after: NativePosting
    version: int = 1


@dataclass(frozen=True)
class LedgerDifference:
    reference: str
    flow_id: str
    session: date
    amount: Decimal
    detail: str

    @property
    def member_commitment(self) -> str:
        return broker_cash._member_commitment(self.flow_id, self.session, self.amount, self.detail)


@dataclass(frozen=True)
class StageResult:
    differences: tuple[LedgerDifference, ...]
    accepted: int
    commitment: str | None


def _uuid(value):
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError("cash revision requires a canonical native reference")
    return value


def _native_amount(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("native cash amount must be a bounded decimal string")
    number = Decimal(value)
    if (not number.is_finite() or abs(number.adjusted()) > 30
            or abs(number.as_tuple().exponent) > 30):
        raise ValueError("native cash amount exceeds the exact decimal domain")
    return number


def _date(raw):
    if isinstance(raw, str):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
            return date.fromisoformat(raw)
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.utcoffset() == timezone.utc.utcoffset(parsed) and parsed.time().isoformat() == "00:00:00":
            return parsed.date()
    raise ValueError("cash revision has no exact settlement day")


def _wire(value) -> str:
    return json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _posting(event, native_account_uuid, *, version=1):
    try:
        account_uuid = _uuid(native_account_uuid)
        if "account_id" in event and event["account_id"] != account_uuid:
            raise ValueError("cash revision changed the authenticated account")
        kind = event["activity_type"]
        subtype = event.get("activity_subtype")
        kinds = _CASH_TYPES if version == 1 else _CASH_TYPES_V2
        dividends = {"CDIV"} if version == 1 else _CASH_DIVIDENDS
        if (version not in {1, 2} or kind not in kinds or event["currency"] != "USD" or event["status"] != "executed"
                or subtype is not None and (not isinstance(subtype, str) or not subtype.strip())
                or kind == "DIV" and subtype not in dividends):
            raise ValueError("activity is outside the supported cash-only contract")
        raw_quantity = event.get("qty")
        if raw_quantity is not None and (version == 1 and kind != "DIV" and _native_amount(raw_quantity) != 0
                or version == 2 and _native_amount(raw_quantity) < 0):
            raise ValueError("ordinary cash-only revision cannot modify share quantity")
        amount = _native_amount(event["net_amount"])
        if (kind == "CSD" and amount < 0) or (kind == "CSW" and amount > 0):
            raise ValueError("cash deposit/withdrawal sign contradicts the native type")
        reference = _uuid(event["ref_id"])
        predecessor = event.get("previous_id")
        if predecessor is not None and _uuid(predecessor) == reference:
            raise ValueError("cash revision references itself")
        event_id = event["event_id"]
        if not isinstance(event_id, str) or not _PUBLICATION_ID.fullmatch(event_id):
            raise ValueError("cash revision requires a publication ULID")
        details = event["details"]
        if not isinstance(details, dict) or details.get("execution_type") is not None:
            raise ValueError("cash revision has no native relationship object")
        related = {k: details[k] for k in _RELATION_FIELDS if k in details}
        if any(not isinstance(value, str) or not value for value in related.values()):
            raise ValueError("cash revision has malformed native relationship fields")
        if event.get("asset") is not None:
            related["asset_id_envelope"] = _uuid(event["asset"]["id"])
            if "asset_id" in related and related["asset_id"] != related["asset_id_envelope"]:
                raise ValueError("cash revision has contradictory native asset identity")
        return NativePosting(reference, event_id, predecessor, kind, subtype,
                             _date(event["settle_date"]), amount, _wire(related), _wire(event))
    except (AttributeError, KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise CashRevisionRefused(f"invalid Alpaca cash revision evidence: {exc}") from exc


def decode(before, after, *, native_account_uuid: str, version: int = 1) -> CashRevision:
    """Bind full replacement economics; wider corrections require two dated legs."""
    prior, revision = (_posting(event, native_account_uuid, version=version) for event in (before, after))
    same_economics = ((revision.activity_type, revision.subtype, revision.settlement_day, revision.relationship)
                      == (prior.activity_type, prior.subtype, prior.settlement_day, prior.relationship))
    if (revision.predecessor != prior.reference or revision.event_id <= prior.event_id
            or revision.relationship != prior.relationship
            or version == 1 and not same_economics
            or version == 2 and _native_amount(before.get("qty") or "0") != _native_amount(after.get("qty") or "0")):
        raise CashRevisionRefused("cash revision changed lineage, kind, settlement day or native relation")
    # Preserve the existing compact representation for its original accepted domain.
    narrow = (same_economics and prior.activity_type in _CASH_TYPES
              and (prior.activity_type != "DIV" or prior.subtype == "CDIV")
              and (prior.activity_type == "DIV" or _native_amount(before.get("qty") or "0") == 0))
    return CashRevision(prior, revision, 1 if narrow else 2)


def is_revision_candidate(event, *, version=1):
    kinds = _CASH_TYPES if version == 1 else _CASH_TYPES_V2
    dividends = {"CDIV"} if version == 1 else _CASH_DIVIDENDS
    return (bool(event.get("previous_id")) and event.get("activity_type") in kinds
            and (event["activity_type"] != "DIV" or event.get("activity_subtype") in dividends))


def _namespace(broker, account_id):
    return PREFIX + broker_cash._digest([broker, account_id]) + ":"


def _record(revision, *, native_account_uuid):
    return {"schema": PREFIX.removesuffix(":") if revision.version == 1 else V2_SCHEMA, "account_uuid": native_account_uuid,
            "before": json.loads(revision.before.wire), "after": json.loads(revision.after.wire)}


def _row(conn, name):
    return conn.execute(
        "SELECT state FROM sentinel_processed_sessions WHERE cursor_name=%s", (name,)).fetchone()


def _rows(conn, namespace):
    return conn.execute(
        "SELECT cursor_name,state FROM sentinel_processed_sessions WHERE cursor_name LIKE %s ORDER BY cursor_name",
        (namespace + "%",)).fetchall()


def _commitment(rows):
    return broker_cash._digest(rows) if rows else None


def _flow(conn, flow_id):
    return conn.execute(
        "SELECT session,amount,detail FROM sentinel_cash_flows WHERE flow_id=%s", (flow_id,)).fetchone()


def _zero(conn, *, broker, account_id, ref):
    return conn.execute("SELECT session,state FROM sentinel_processed_sessions WHERE cursor_name=%s",
                        (f"broker-cash-zero:v1:{broker}:{account_id}:{ref}",)).fetchone()


def _difference(revision, *, broker, account_id):
    prior, replacement = revision.before, revision.after
    kind = "EXTERNAL" if prior.activity_type in broker_cash.EXTERNAL_ACTIVITY_TYPES else "INTERNAL"
    detail = f"{broker_cash.DETAIL_PREFIX}class={kind};type=CORR;id={replacement.reference}"
    return LedgerDifference(replacement.reference,
        broker_cash.broker_flow_id(broker=broker, account_id=account_id, activity_id=replacement.reference),
        prior.settlement_day, exact_decimal(Fraction(replacement.amount) - Fraction(prior.amount)), detail)


def _effects(revision, *, broker, account_id):
    if revision.version == 1:
        return (_difference(revision, broker=broker, account_id=account_id),)
    effects = []
    for suffix, posting, sign in (("R", revision.before, -1), ("N", revision.after, 1)):
        reference = revision.after.reference + "~" + suffix
        kind = "EXTERNAL" if posting.activity_type in broker_cash.EXTERNAL_ACTIVITY_TYPES else "INTERNAL"
        effects.append(LedgerDifference(reference,
            broker_cash.broker_flow_id(broker=broker, account_id=account_id, activity_id=reference),
            posting.settlement_day, exact_decimal(sign * Fraction(posting.amount)),
            f"{broker_cash.DETAIL_PREFIX}class={kind};type=CORR;id={reference}"))
    return tuple(effects)


def _receipt_revision(receipt, *, broker):
    if not isinstance(receipt, dict) or set(receipt) != {"schema", "account_uuid", "before", "after"}:
        raise CashRevisionRefused("cash revision receipt is malformed")
    version = {PREFIX.removesuffix(":"): 1, V2_SCHEMA: 2}.get(receipt["schema"])
    if version is None:
        raise CashRevisionRefused("cash revision receipt version is unsupported")
    if version == 2 and broker != "alpaca":
        raise CashRevisionRefused("extended cash replacement legs are qualified for PAPER only")
    revision = decode(receipt["before"], receipt["after"], native_account_uuid=receipt["account_uuid"], version=version)
    if _record(revision, native_account_uuid=receipt["account_uuid"]) != receipt:
        raise CashRevisionRefused("cash revision receipt changed its representation")
    return revision


def replayed_flow_ids(revisions, *, broker, account_id):
    return {effect.flow_id for revision in revisions
            for effect in _effects(revision, broker=broker, account_id=account_id) if effect.amount}


def commitment(conn, *, broker, account_id):
    return _commitment(_rows(conn, _namespace(broker, account_id)))


def retained_differences(conn, references, *, broker, account_id):
    """Validate both correction legs with one bounded native receipt lookup."""
    namespace = _namespace(broker, account_id) + "native:"
    expected = {namespace + ref.split("~", 1)[0] for ref in references}
    rows = conn.execute("SELECT cursor_name,state FROM sentinel_processed_sessions WHERE cursor_name=ANY(%s)",
                        (sorted(expected),)).fetchall()
    if {key for key, _ in rows} != expected:
        raise CashRevisionRefused("cash ledger contains an unproved revision difference")
    differences = {}
    all_effects = []
    for key, receipt in rows:
        revision = _receipt_revision(receipt, broker=broker)
        if key != namespace + revision.after.reference:
            raise CashRevisionRefused("cash ledger revision difference has inconsistent identity")
        for effect in _effects(revision, broker=broker, account_id=account_id):
            all_effects.append(effect)
            if effect.reference in references and effect.amount:
                differences[effect.flow_id] = effect
    _verify_effect_set(conn, all_effects, broker=broker, account_id=account_id)
    if len(differences) != len(references):
        raise CashRevisionRefused("cash ledger revision difference has inconsistent identity")
    return differences


def _prove_predecessor(conn, namespace, prior, *, broker, account_id):
    if prior.predecessor is not None:
        stored = _row(conn, namespace + "native:" + prior.reference)
        if stored is None or stored[0].get("after") != json.loads(prior.wire):
            raise CashRevisionRefused("cash revision lacks its retained full predecessor contribution")
        revision = _receipt_revision(stored[0], broker=broker)
        for effect in _effects(revision, broker=broker, account_id=account_id):
            _verify_difference(conn, effect, broker=broker, account_id=account_id)
        return
    native = broker_cash.BrokerCashActivity(prior.reference, prior.activity_type,
                                            prior.settlement_day, prior.amount, json.loads(prior.wire))
    flow_id = broker_cash.broker_flow_id(broker=broker, account_id=account_id, activity_id=prior.reference)
    retained = _flow(conn, flow_id)
    zero = _zero(conn, broker=broker, account_id=account_id, ref=prior.reference)
    detail = broker_cash._detail(native)
    if prior.amount == 0:
        valid = retained is None and zero == (prior.settlement_day, {"kind": "broker-cash-zero/v1", "detail": detail})
    else:
        valid = zero is None and retained == (prior.settlement_day, prior.amount, detail)
    if not valid:
        raise CashRevisionRefused("cash revision predecessor differs from the retained ordinary cash posting")


def _verify_difference(conn, difference, *, broker, account_id):
    expected = ((difference.session, difference.amount, difference.detail) if difference.amount else None)
    if (_flow(conn, difference.flow_id) != expected
            or _zero(conn, broker=broker, account_id=account_id, ref=difference.reference) is not None):
        raise CashRevisionRefused("retained cash revision has a missing or conflicting cash difference")


def _verify_effect_set(conn, effects, *, broker, account_id):
    """Two bounded reads verify all legs; a growing account history adds no SQL round trips."""
    flows = dict((row[0], row[1:]) for row in conn.execute(
        "SELECT flow_id,session,amount,detail FROM sentinel_cash_flows WHERE flow_id=ANY(%s)",
        (sorted({item.flow_id for item in effects}),)).fetchall())
    zero_names = [f"broker-cash-zero:v1:{broker}:{account_id}:{item.reference}" for item in effects]
    zeros = conn.execute("SELECT cursor_name FROM sentinel_processed_sessions WHERE cursor_name=ANY(%s)",
                         (zero_names,)).fetchall()
    if zeros or any(flows.get(item.flow_id) != (
            (item.session, item.amount, item.detail) if item.amount else None) for item in effects):
        raise CashRevisionRefused("retained cash revision has a missing or conflicting cash difference")


def stage(conn, revisions, *, broker, account_id, native_account_uuid,
          replacement_contract=None) -> StageResult:
    """Stage in the activity cursor owner's transaction, without committing."""
    from sentinel import binding

    if not revisions:
        return StageResult((), 0, None)
    if replacement_contract != FULL_REPLACEMENT or broker not in {"alpaca", "alpaca-live"}:
        raise CashRevisionRefused("cash amount replacement semantics are not qualified for this stream")
    if broker != "alpaca" and any(revision.version == 2 for revision in revisions):
        raise CashRevisionRefused("extended cash replacement legs are qualified for PAPER only")
    if broker == "alpaca-live" and account_id != native_account_uuid:
        raise CashRevisionRefused("LIVE cash revision native account differs from its bound account")
    owner = binding.require(conn)
    if (owner.broker, owner.broker_account_id) != (broker, account_id) or not owner.is_owned:
        raise CashRevisionRefused("cash revision has no matching owned account")
    namespace = _namespace(broker, account_id)
    differences, accepted = [], 0
    last_event_id = ""
    receipts = [record for key, record in _rows(conn, namespace)
                if key.startswith(namespace + "native:")]
    if any(record["account_uuid"] != native_account_uuid for record in receipts):
        raise CashRevisionRefused("cash revision stream changed its retained native account")
    retained_head = max((record["after"]["event_id"] for record in receipts), default="")
    for revision in revisions:
        prior, replacement = revision.before, revision.after
        if (replacement.event_id <= last_event_id
                or revision != decode(json.loads(prior.wire), json.loads(replacement.wire),
                                      native_account_uuid=native_account_uuid, version=revision.version)):
            raise CashRevisionRefused("cash revision batch contains reordered or changed evidence")
        last_event_id = replacement.event_id
        native_name = namespace + "native:" + replacement.reference
        consumed_name = namespace + "consumed:" + prior.reference
        record = _record(revision, native_account_uuid=native_account_uuid)
        consumed = {"successor": replacement.reference}
        stored, old = _row(conn, native_name), _row(conn, consumed_name)
        effects = _effects(revision, broker=broker, account_id=account_id)
        _prove_predecessor(conn, namespace, prior, broker=broker, account_id=account_id)
        if stored is not None:
            if stored != (record,) or old != (consumed,):
                raise CashRevisionRefused("native cash revision replay changed or lost its lineage")
            for effect in effects:
                _verify_difference(conn, effect, broker=broker, account_id=account_id)
            continue
        if old is not None:
            raise CashRevisionRefused("native cash predecessor was already consumed")
        if replacement.event_id <= retained_head:
            raise CashRevisionRefused("new cash revision regressed the retained publication order")
        if any(_flow(conn, effect.flow_id) is not None
                or _zero(conn, broker=broker, account_id=account_id, ref=effect.reference) is not None
                for effect in effects):
            raise CashRevisionRefused("native cash revision reused an existing posting reference")
        for key, payload in ((native_name, record), (consumed_name, consumed)):
            conn.execute("INSERT INTO sentinel_processed_sessions (cursor_name,session,state)"
                         " VALUES (%s,%s,%s::jsonb)", (key, replacement.settlement_day, _wire(payload)))
        for effect in effects:
            if effect.amount:
                conn.execute("INSERT INTO sentinel_cash_flows (flow_id,session,amount,detail) VALUES (%s,%s,%s,%s)",
                             (effect.flow_id, effect.session, effect.amount, effect.detail))
                differences.append(effect)
        accepted += 1
        retained_head = replacement.event_id
    return StageResult(tuple(differences), accepted, _commitment(_rows(conn, namespace)))


def verify_restored(conn, *, broker, account_id, expected_commitment):
    namespace = _namespace(broker, account_id)
    rows = _rows(conn, namespace)
    if _commitment(rows) != expected_commitment:
        raise CashRevisionRefused("cash revision receipts disagree with the restored activity cursor")
    records = dict(rows)
    expected = set()
    seen_events = set()
    accounts = set()
    for key, receipt in rows:
        if not key.startswith(namespace + "native:"):
            continue
        accounts.add(receipt["account_uuid"])
        revision = _receipt_revision(receipt, broker=broker)
        prior, replacement = revision.before, revision.after
        consumed = namespace + "consumed:" + prior.reference
        if (key != namespace + "native:" + replacement.reference
                or receipt != _record(revision, native_account_uuid=receipt["account_uuid"])
                or records.get(consumed) != {"successor": replacement.reference}
                or replacement.event_id in seen_events):
            raise CashRevisionRefused("restored cash revision lineage is inconsistent")
        expected.update((key, consumed))
        seen_events.add(replacement.event_id)
        _prove_predecessor(conn, namespace, prior, broker=broker, account_id=account_id)
        for effect in _effects(revision, broker=broker, account_id=account_id):
            _verify_difference(conn, effect, broker=broker, account_id=account_id)
    if set(records) != expected or len(accounts) > 1:
        raise CashRevisionRefused("restored cash revision references span divergent lineages")
    if broker == "alpaca-live" and accounts and accounts != {account_id}:
        raise CashRevisionRefused("restored LIVE revisions changed their bound native account")
