"""easyJet's low fare finder, the API behind the fare calendars on easyjet.com.

No key is needed. The routes come in one request; then, for each route, one request gives the cheapest
flight of every day for the whole season, and one more the flights of a single day, needed when the
cheapest of the day leaves outside the chosen hours. Fares are one way, for one adult: a trip is the
outbound fare plus the return fare, as the site adds them up.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
import json
import logging
import re
from typing import Any
from urllib.parse import urlencode

import aiohttp

from ..models import Hours, Leg
from . import SourceBlocked, SourceError

_LOGGER = logging.getLogger(__name__)

BASE_URL = "https://www.easyjet.com"
ROUTES_PATH = "/api/routepricing/v3/Routes"
DAILY_PATH = "/api/routepricing/v3/searchfares/GetLowestDailyFares"
DAY_PATH = "/api/routepricing/v3/searchfares/GetAllFaresByDate"
# A page of the site that carries every airport with its city and country: the API has no list of them.
AIRPORTS_PATH = "/en/cheap-flights/lgw/cdg"
TIMEOUT = aiohttp.ClientTimeout(total=30)
HEADERS = {"Accept": "application/json"}

# The countries of the fares, which come as ISO 3166 alpha-3 codes: the trips use alpha-2. These are the
# countries easyJet flies to; a code missing here is matched through the list of airports.
COUNTRIES: Mapping[str, str] = {
    "ALB": "AL",
    "AUT": "AT",
    "BEL": "BE",
    "BGR": "BG",
    "BIH": "BA",
    "CHE": "CH",
    "CPV": "CV",
    "CYP": "CY",
    "CZE": "CZ",
    "DEU": "DE",
    "DNK": "DK",
    "EGY": "EG",
    "ESP": "ES",
    "EST": "EE",
    "FIN": "FI",
    "FRA": "FR",
    "GBR": "GB",
    "GEO": "GE",
    "GIB": "GI",
    "GRC": "GR",
    "HRV": "HR",
    "HUN": "HU",
    "IRL": "IE",
    "ISL": "IS",
    "ISR": "IL",
    "ITA": "IT",
    "JOR": "JO",
    "LTU": "LT",
    "LUX": "LU",
    "LVA": "LV",
    "MAR": "MA",
    "MLT": "MT",
    "MNE": "ME",
    "NLD": "NL",
    "NOR": "NO",
    "POL": "PL",
    "PRT": "PT",
    "ROU": "RO",
    "SRB": "RS",
    "SVK": "SK",
    "SVN": "SI",
    "SWE": "SE",
    "TUN": "TN",
    "TUR": "TR",
}

STATE_RE = re.compile(r'<script[^>]*id="__JSS_STATE__"[^>]*>(.*?)</script>', re.S)


@dataclass(frozen=True)
class Route:
    """A route easyJet flies, between these dates."""

    origin: str
    destination: str
    start: date
    end: date

    def flies_between(self, first: date, last: date) -> bool:
        return self.start <= last and self.end >= first


@dataclass(frozen=True)
class Airport:
    """An airport as easyJet names it, in English."""

    city: str
    country: str | None
    country_code: str | None


@dataclass(frozen=True)
class Fare:
    """One flight and its one-way price."""

    leg: Leg
    # The price as the outbound flight of a trip, and as its return: the site adds the first of the
    # outbound to the second of the return.
    outbound_price: float
    return_price: float
    country_code: str | None


class EasyjetSource:
    """Reads routes and fares; a trip is put together by the search, which knows the weeks and hours."""

    def __init__(self, session: aiohttp.ClientSession, currency: str, language: str) -> None:
        self._session = session
        self._currency = currency
        self._language = language.split("-")[0].lower() or "en"

    async def _get(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        try:
            async with self._session.get(BASE_URL + path, params=params, headers=HEADERS, timeout=TIMEOUT) as response:
                if response.status in (403, 429):
                    raise SourceBlocked(f"easyJet answered HTTP {response.status}")
                if response.status != 200:
                    raise SourceError(f"easyJet answered HTTP {response.status}")
                return await response.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise SourceError(f"easyJet did not answer: {err}") from err

    async def routes(self) -> list[Route]:
        """Every route, with the dates it is flown."""
        routes = []
        for item in await self._get(ROUTES_PATH) or ():
            try:
                routes.append(
                    Route(
                        origin=item["originIata"],
                        destination=item["destinationIata"],
                        start=datetime.fromisoformat(item["startDate"]).date(),
                        end=datetime.fromisoformat(item["endDate"]).date(),
                    )
                )
            except (KeyError, TypeError, ValueError) as err:
                _LOGGER.debug("Skipping an easyJet route that could not be read: %s", err)
        return routes

    async def airports(self) -> dict[str, Airport]:
        """City and country of each airport, read from a page of the site; empty if it cannot be read.

        Only names depend on it: trips are found without, and named after the other sources or the airport.
        """
        try:
            async with self._session.get(BASE_URL + AIRPORTS_PATH, timeout=TIMEOUT) as response:
                if response.status != 200:
                    _LOGGER.debug("easyJet's airports page answered HTTP %s", response.status)
                    return {}
                page = await response.text()
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            _LOGGER.debug("easyJet's airports page did not answer: %s", err)
            return {}
        return parse_airports(page)

    async def daily_fares(self, origin: str, destination: str) -> dict[date, Fare]:
        """The cheapest flight of each day the route is flown, for the whole season."""
        payload = await self._get(
            DAILY_PATH, {"departureAirport": origin, "arrivalAirport": destination, "currency": self._currency}
        )
        fares: dict[date, Fare] = {}
        for fare in self._fares(payload):
            day = fare.leg.departure.date()
            if day not in fares or fare.outbound_price < fares[day].outbound_price:
                fares[day] = fare
        return fares

    async def day_fares(self, origin: str, destination: str, day: date) -> list[Fare]:
        """Every flight of one day: the API answers nothing for more than one day."""
        payload = await self._get(
            DAY_PATH,
            {
                "departureAirport": origin,
                "arrivalAirport": destination,
                "currency": self._currency,
                "departureDateFrom": day.isoformat(),
                "departureDateTo": day.isoformat(),
            },
        )
        return self._fares(payload)

    def _fares(self, payload: Any) -> list[Fare]:
        fares = []
        for item in payload or ():
            try:
                departure = datetime.fromisoformat(item["departureDateTime"])
                fares.append(
                    Fare(
                        leg=Leg(
                            origin=item["departureAirport"],
                            destination=item["arrivalAirport"],
                            departure=departure,
                            arrival=datetime.fromisoformat(item["arrivalDateTime"]),
                            flight_numbers=(f"U2{item['flightNumber']}",),
                            airline="easyJet",
                        ),
                        outbound_price=float(item["outboundPrice"]),
                        return_price=float(item.get("returnPrice") or item["outboundPrice"]),
                        country_code=COUNTRIES.get(item.get("arrivalCountry") or ""),
                    )
                )
            except (KeyError, TypeError, ValueError) as err:
                _LOGGER.debug("Skipping an easyJet fare that could not be read: %s", err)
        # A sold out flight comes with no price.
        return [fare for fare in fares if fare.outbound_price > 0]

    def link(self, outbound: Leg, inbound: Leg) -> str:
        """The booking page of the trip, with both flights' dates."""
        query = urlencode(
            {
                "lang": self._language.upper(),
                "dep": outbound.origin,
                "dest": outbound.destination,
                "dd": outbound.departure.date().isoformat(),
                "rd": inbound.departure.date().isoformat(),
                "apax": 1,
                "cpax": 0,
                "ipax": 0,
            }
        )
        return f"{BASE_URL}/deeplink?{query}"


def cheapest_within(fares: list[Fare], hours: Hours, *, inbound: bool = False) -> Fare | None:
    """The cheapest flight leaving within the hours, as an outbound or as a return."""
    within = [fare for fare in fares if hours.contains(fare.leg.departure)]
    if not within:
        return None
    return min(within, key=lambda fare: fare.return_price if inbound else fare.outbound_price)


def parse_airports(page: str) -> dict[str, Airport]:
    """The airports in the state of a page of easyjet.com."""
    match = STATE_RE.search(page)
    if not match:
        _LOGGER.debug("easyJet's airports page has no state")
        return {}
    try:
        items = json.loads(match.group(1))["sitecore"]["context"]["airports"]
    except (KeyError, TypeError, ValueError) as err:
        _LOGGER.debug("easyJet's airports page could not be read: %s", err)
        return {}
    airports = {}
    for item in items or ():
        if not isinstance(item, Mapping) or not item.get("code"):
            continue
        airports[item["code"]] = Airport(
            city=item.get("cityName") or item.get("name") or item["code"],
            country=item.get("country") or None,
            country_code=(item.get("countryCode") or "").upper() or None,
        )
    return airports
