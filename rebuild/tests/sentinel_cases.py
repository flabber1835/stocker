"""Synthetic closes shared by in-memory and PostgreSQL replay tests."""

from datetime import date

from stocker_batch.sentinel_replay import Observation


def reading(day, **changes):
    values = dict(shadow_nav=100, shadow_drawdown=0, shadow_r5=0, shadow_r10=0, shadow_r20=0,
                  shadow_r40=0, damaged_breadth=10 / 13, green_breadth=1 / 13, stops20=0,
                  spy_r20=-.02, spy_vol_ratio=.05, recent_r20=-.01, recent_r40=0)
    return Observation(session=day, **(values | changes))


def january_case(day):
    # Only the observation inputs vary. The controller owns the timing of each change.
    if day <= date(2008, 1, 15):
        return reading(day)
    if day <= date(2008, 1, 31):
        return reading(day, damaged_breadth=12 / 13 if day.day < 22 else 1, green_breadth=0,
                       shadow_nav=88, shadow_drawdown=-.12, shadow_r5=-.06)
    if day < date(2008, 2, 13):
        return reading(day, shadow_nav=91, shadow_drawdown=-.09)
    return reading(day, shadow_r20=.02, damaged_breadth=.5, green_breadth=.3,
                   recent_r20=.01 if day >= date(2008, 5, 5) else -.01)
