"""Small current-cycle facts for status; never a financial CycleRecord."""
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict

from sentinel.automation.model import CycleState


class CycleStatus(BaseModel):
    model_config = ConfigDict(frozen=True, extra='forbid')

    cycle_id: str
    state: CycleState
    decision_session: date
    effective_session: date
    execution_close_at: datetime
    failure_code: str | None
    failure_detail: str | None


def latest(conn):
    names = tuple(CycleStatus.model_fields)
    with conn.cursor() as cursor:
        cursor.execute('SELECT '+','.join(names)+' FROM sentinel_automation_cycles '
                       'WHERE NOT historical_state_only '
                       'ORDER BY decision_session DESC,created_at DESC LIMIT 1')
        row = cursor.fetchone()
    return CycleStatus.model_validate(dict(zip(names, row, strict=True))) if row is not None else None
