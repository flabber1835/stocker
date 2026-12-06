"""Immutable-lineage validation for the automation control singleton."""
from __future__ import annotations

import json
from typing import Any, Mapping

from sentinel.automation.model import (
    AutomationControl,
    AutomationRefused,
    ControlBinding,
)


def _detail(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise AutomationRefused(
            "automation control event detail is not a JSON object")
    return dict(value)


def _replay(conn):
    """Derive control authority from immutable control events.

    Generation 1 is schema genesis: disabled, kill engaged, no binding. Every
    later generation must have exactly one event. Liveness verdict/check fields
    are intentionally excluded because they are same-generation observations,
    not authority transitions.
    """
    from sentinel.automation import history_material

    supported, history = history_material.read(conn, 'control', project=_derive)
    if supported:
        return history
    with conn.cursor() as cur:
        cur.execute(
            "SELECT seq,generation,action,detail"
            " FROM sentinel_automation_events ORDER BY generation,seq")
        rows = list(cur.fetchall())

    return _derive(rows)


def _derive(rows):
    enabled = False
    kill_engaged = True
    binding: ControlBinding | None = None
    generation = 1

    for _seq, raw_generation, raw_action, raw_detail in rows:
        event_generation = int(raw_generation)
        if event_generation != generation + 1:
            raise AutomationRefused(
                "automation control event generations are not contiguous "
                "from genesis")
        action = str(raw_action)
        detail = _detail(raw_detail)

        if action == "ACTIVATED":
            if enabled:
                raise AutomationRefused(
                    "automation control history activates an enabled service")
            try:
                binding = ControlBinding.model_validate(detail)
            except Exception as exc:
                raise AutomationRefused(
                    "automation activation event has malformed binding authority") \
                    from exc
            enabled = True
            kill_engaged = True
        elif action == "DEACTIVATED":
            if not enabled:
                raise AutomationRefused(
                    "automation control history deactivates a disabled service")
            enabled = False
            kill_engaged = True
        elif action == "KILL_RELEASED":
            if not enabled or not kill_engaged or binding is None:
                raise AutomationRefused(
                    "automation control history releases an unavailable kill switch")
            try:
                released = ControlBinding.model_validate(detail)
            except Exception as exc:
                raise AutomationRefused(
                    "kill-release event has malformed binding authority") from exc
            if released != binding:
                raise AutomationRefused(
                    "kill-release binding disagrees with activation authority")
            kill_engaged = False
        elif action == "KILL_ENGAGED":
            if detail.get('schema') == 'sentinel.unsent-recovery/1':
                from sentinel.automation.unsent_recovery import decode_authorization
                try:
                    authorization = decode_authorization(detail)
                except (ValueError, TypeError) as exc:
                    raise AutomationRefused('malformed unsent recovery control event') from exc
                if (not enabled or not kill_engaged or binding is None
                        or authorization.binding != binding):
                    raise AutomationRefused('unsent recovery lacks fenced activation authority')
            else:
                if not enabled or kill_engaged:
                    raise AutomationRefused(
                        "automation control history contains an invalid kill engagement")
                kill_engaged = True
        else:
            raise AutomationRefused(
                f"automation control history contains unknown action {action!r}")
        generation = event_generation

    return generation, enabled, kill_engaged, binding


def validate_control_lineage(conn, control: AutomationControl) -> AutomationControl:
    from sentinel import structural_verification

    history = structural_verification.material(
        conn, slot='automation-control-history', key=None, load=lambda: _replay(conn))
    return compare_control(control, history)


def compare_control(control: AutomationControl, history) -> AutomationControl:
    generation, enabled, kill_engaged, binding = history
    if generation != control.generation:
        raise AutomationRefused(
            "automation control generation disagrees with immutable history")
    if enabled != control.enabled:
        raise AutomationRefused(
            "automation control enabled state disagrees with immutable history")
    if kill_engaged != control.kill_switch_engaged:
        raise AutomationRefused(
            "automation control kill state disagrees with immutable history")
    try:
        actual_binding = control.binding
    except Exception as exc:
        raise AutomationRefused(
            "automation control singleton carries malformed binding authority") from exc
    if actual_binding != binding:
        raise AutomationRefused(
            "automation control binding disagrees with immutable history")
    return control


__all__ = ["validate_control_lineage"]
