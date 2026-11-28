"""The requests a round makes, in order: the search runs them and count_requests() adds them up.

Apart from the sources, so the count needs neither their packages nor a connection.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import ClassVar

from .const import SOURCE_GOOGLE, SOURCE_RYANAIR
from .models import SearchParams, Week


@dataclass(frozen=True)
class RyanairRequest:
    """One request: the cheapest return fare to every destination, from one airport, for one week."""

    week: Week
    origin: str

    @property
    def key(self) -> tuple[str, str]:
        """What the request replaces among the trips of the previous round."""
        return (self.week.outbound.isoformat(), self.origin)


def ryanair_plan(params: SearchParams, weeks: Iterable[Week]) -> list[RyanairRequest]:
    """The requests of a round, in the order they are made: the search runs and the forms count the same list."""
    return [RyanairRequest(week, origin) for week in weeks for origin in params.origins_for(SOURCE_RYANAIR)]


@dataclass(frozen=True)
class GoogleRequest:
    """The search of one trip: the outbound flights, then the return ones if the outbound found any."""

    week: Week
    origin: str
    destination: str
    # The most requests it makes: one way out, one way back.
    max_requests: ClassVar[int] = 2


def google_plan(params: SearchParams, weeks: Iterable[Week]) -> list[GoogleRequest]:
    """The requests of a round, in the order they are made: the search runs and the forms count the same list."""
    return [
        GoogleRequest(week, origin, destination)
        for week in weeks
        for destination in params.destinations_for(SOURCE_GOOGLE)
        for origin in params.origins_for(SOURCE_GOOGLE)
    ]
