"""Reject ambiguous JSON before interpreting provider or stored data."""


def unique_keys(pairs: list) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj
