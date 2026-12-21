"""The requests a round makes, in order: the search runs them and count_requests() adds them up.

Apart from the sources, so the count needs neither their packages nor a connection.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import ClassVar, Protocol

from .const import SOURCE_EASYJET, SOURCE_GOOGLE, SOURCE_RYANAIR
from .models import SearchParams, Week, city_code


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


class FlownRoute(Protocol):
    """A route as easyJet lists it."""

    origin: str
    destination: str

    def flies_between(self, first: date, last: date) -> bool: ...


@dataclass(frozen=True)
class EasyjetRequest:
    """The searches of one route: the cheapest flight of each day out, then back if a week found one out.

    Two requests, plus one for each day whose cheapest flight leaves outside the hours.
    """

    origin: str
    # The airport, and the code its trips are grouped by: the one in the list, or the city.
    airport: str
    destination: str


def easyjet_plan(params: SearchParams, routes: Iterable[FlownRoute], weeks: list[Week]) -> list[EasyjetRequest]:
    """The routes of a round from the departure airports, flown in the weeks searched, in the list if there is one.

    The routes come from easyJet, so only the search can count them: the forms do not.
    """
    if not weeks:
        return []
    first, last = weeks[0].outbound, weeks[-1].inbound
    origins = params.origins_for(SOURCE_EASYJET)
    wanted = params.destinations_for(SOURCE_EASYJET)
    requests = []
    for route in routes:
        if route.origin not in origins or not route.flies_between(first, last):
            continue
        if wanted:
            # A destination in the list can be the airport (LGW) or its city (LON).
            destination = next(
                (code for code in (route.destination, city_code(route.destination)) if code in wanted), None
            )
            if destination is None:
                continue
        else:
            destination = city_code(route.destination)
        requests.append(EasyjetRequest(route.origin, route.destination, destination))
    return sorted(set(requests), key=lambda request: (origins.index(request.origin), request.airport))
