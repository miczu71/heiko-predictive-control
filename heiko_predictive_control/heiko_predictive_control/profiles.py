"""Profile Komfort/Ekonomia pętli AC poddasza — parametry, nie kod sterujący."""
from __future__ import annotations

from dataclasses import dataclass

PROFILE_NAMES = ("komfort", "ekonomia")


@dataclass(frozen=True)
class AtticProfiles:
    komfort_target_c: float
    ekonomia_target_c: float

    def target(self, profile: str) -> float:
        return self.komfort_target_c if profile == "komfort" else self.ekonomia_target_c

    @classmethod
    def from_settings(cls, s: dict) -> "AtticProfiles":
        return cls(
            komfort_target_c=float(s.get("attic_comfort_target_c", 22.0)),
            ekonomia_target_c=float(s.get("attic_economy_target_c", 20.5)),
        )
