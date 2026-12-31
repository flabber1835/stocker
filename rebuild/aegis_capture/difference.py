"""Appended to the held guest. Disclose only bounded, scoped public action terms."""


_ACTION_FIELDS = frozenset((
    "rate", "special", "foreign", "process_date", "ex_date", "payable_date", "record_date",
    "effective_date", "currency", "symbol", "cusip", "old_rate", "new_rate",
))


def _action_scope(error):
    from stocker_batch import aegis_panel, testudo_collection
    from stocker_batch.planning import PlanningRefused

    if type(error) is not PlanningRefused or error.reason != "TESTUDO_PRIOR_ACTION_CONFLICT":
        raise ValueError("Unexpected refusal")
    parent, trace = None, error.__traceback__
    while trace and trace.tb_next:
        parent, trace = trace, trace.tb_next
    if (parent is None or parent.tb_frame.f_code is not aegis_panel._actions.__code__
            or trace.tb_frame.f_code is not testudo_collection.check_earlier.__code__):
        raise ValueError("Unexpected action comparison")
    scope = trace.tb_frame.f_locals
    if (not callable(scope.get("records")) or not scope.get("names")
            or scope.get("previous") is None or scope.get("actions") is None):
        raise ValueError("Missing action scope")
    return scope


def _action_rows(capture, wanted):
    from stocker_batch import rc1_actions

    result = {}
    for kind, rows in capture.groups.items():
        if kind not in rc1_actions.ACTION_FAMILIES:
            raise ValueError("Unexpected action family")
        for row in rows:
            if rc1_actions.fingerprint(kind, row) not in wanted:
                continue
            event = row.get("id")
            if not isinstance(event, str) or not event or (kind, event) in result:
                raise ValueError("Ambiguous action")
            result[kind, event] = row
    # A second row sharing an ID could be outside the overlap or unchanged.
    if len(result) != len(wanted) or sum(
        (kind, row.get("id")) in result for kind, rows in capture.groups.items() for row in rows
    ) != len(result):
        raise ValueError("Missing or ambiguous action")
    return result


def _action_fields(kind, old, new):
    from stocker_batch.rc1_actions import fingerprint

    # Presence and serialized type matter, including Decimal scale and bool vs int.
    changed = old.keys() ^ new.keys()
    for key in old.keys() & new.keys():
        if fingerprint(kind, {key: old[key]}) != fingerprint(kind, {key: new[key]}):
            changed.add(key)
    return ",".join(sorted({key if key in _ACTION_FIELDS else "other" for key in changed}))


def _action_label(kind, row, names):
    import re
    from stocker_batch import rc1_actions
    from stocker_batch.planning import session_input

    symbols = rc1_actions._symbols(row)
    symbols.update(name for name, _ in rc1_actions.deliveries(kind, row) if name)
    matches = symbols & names
    symbol = next(iter(matches)) if len(matches) == 1 else "UNK"
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,14}", symbol):
        symbol = "UNK"
    day = session_input(row.get("ex_date") or row.get("effective_date") or row["process_date"])
    return f"|{symbol}:{kind}:{day}"


def action_detail(error):
    scope = _action_scope(error)
    # Use the actual check's closure. This preserves its exact window, adjusted
    # captures, historical aliases, CUSIP and delivery tests without reimplementing them.
    records = scope["records"]
    previous, current = scope["previous"], scope["actions"]
    before, now = records(previous), records(current)
    if before == now:
        raise ValueError("Missing action difference")
    old = _action_rows(previous, before - now)
    new = _action_rows(current, now - before)
    detail = ""
    for i, key in enumerate(sorted(old.keys() | new.keys())):
        if i == 8:
            return detail + "|MORE"
        kind, _ = key
        event = _action_label(kind, new.get(key) or old[key], scope["names"])
        if key in old and key in new:
            event += ":changed:" + _action_fields(kind, old[key], new[key])
        else:
            event += ":added:none" if key in new else ":removed:none"
        if len(detail) + len(event) > 1200 - len("|MORE"):
            return detail + "|MORE"
        detail += event
    return detail
