"""Plan evidence shared by offline preview and PAPER opening."""

from dataclasses import dataclass

from .execution import OpeningPlan


@dataclass(frozen=True)
class QualificationPlan:
    saved: dict
    plan: OpeningPlan
    bind_account: bool
    admission_candidate: str | None

    @property
    def rc1(self):
        return self.saved.get("status") in ("preview", "rc1_supervised")
