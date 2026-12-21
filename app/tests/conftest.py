"""Fixtures for the engine tests: no Home Assistant, no network."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Generator
from datetime import datetime, timedelta
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import aiohttp
from aiohttp import web
import pytest
from yarl import URL

from flight_prices_engine.search import Search, SearchConfig
from flight_prices_engine.store import Store

FIXTURES = Path(__file__).parent / "fixtures"
# A Wednesday: the first week is Friday 6 to Sunday 8 November 2026, as in the fixture.
NOW = datetime.fromisoformat("2026-11-04T10:00:00+00:00")

OPTIONS: dict[str, Any] = {
    "origins": ["MXP", "BGY"],
    "destinations": [],
    "exclude_countries": [],
    "sources": ["ryanair"],
    "google_origins": [],
    "google_destinations": [],
    "weeks": 2,
    "outbound_day": 4,
    "outbound_from": 19,
    "outbound_to": 24,
    "return_day": 6,
    "return_from": 14,
    "return_to": 24,
    "direct_only": True,
}


def ryanair_payload() -> dict[str, Any]:
    """A real answer from BGY for 6 to 8 November 2026: Warsaw Modlin, Palermo, Edinburgh."""
    return json.loads((FIXTURES / "ryanair_bgy.json").read_text(encoding="utf-8"))


def config(**options: Any) -> SearchConfig:
    return SearchConfig(options={**OPTIONS, **options}, currency="EUR", language="it", time_zone="Europe/Rome")


def body(**options: Any) -> dict[str, Any]:
    """A search as the integration sends it."""
    return config(**options).as_dict()


class Clock:
    """The time the engine sees, moved by the tests."""

    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def tick(self, delta: timedelta) -> None:
        self.now += delta


class Ryanair:
    """Ryanair's fare finder on a local server, answering with what the test sets."""

    def __init__(self) -> None:
        self.payload: dict[str, Any] = {}
        self.status = 200
        self.calls: list[URL] = []

    def answer(self, payload: dict[str, Any] | None = None, status: int = 200) -> None:
        self.payload = payload if payload is not None else {}
        self.status = status

    @property
    def call_count(self) -> int:
        return len(self.calls)

    async def handle(self, request: web.Request) -> web.Response:
        self.calls.append(request.url)
        if self.status != 200:
            return web.Response(status=self.status)
        return web.json_response(self.payload)


def ej_fare(origin: str, destination: str, when: str, price: float, number: str = "1234", country: str = "ESP") -> dict:
    """A fare as easyJet's API writes it: when is the local departure, the flight takes two hours."""
    departure = datetime.fromisoformat(when)
    return {
        "flightNumber": number,
        "departureAirport": origin,
        "arrivalAirport": destination,
        "arrivalCountry": country,
        "outboundPrice": price,
        "returnPrice": price,
        "departureDateTime": departure.isoformat(),
        "arrivalDateTime": (departure + timedelta(hours=2)).isoformat(),
        "serviceError": None,
    }


EASYJET_AIRPORTS_PAGE = """<html><head></head><body>
<script type="application/json" id="__JSS_STATE__">{"sitecore": {"context": {"airports": [
{"name": "Bilbao", "code": "BIO", "country": "Spain", "countryCode": "ES", "cityName": "Bilbao"},
{"name": "Barcelona El Prat", "code": "BCN", "country": "Spain", "countryCode": "ES", "cityName": "Barcelona"},
{"name": "London Gatwick", "code": "LGW", "country": "United Kingdom", "countryCode": "GB", "cityName": "London"},
{"name": "Tirana", "code": "TIA", "country": "Albania", "countryCode": "AL"}
]}}}</script></body></html>"""


class Easyjet:
    """easyJet's API on a local server: routes, the cheapest flight of each day, and the flights of one day."""

    def __init__(self) -> None:
        # (origin, destination) -> fares; the cheapest of each day is worked out like easyJet does.
        self.fares: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.routes: list[dict[str, Any]] = []
        self.page = EASYJET_AIRPORTS_PAGE
        self.status = 200
        self.calls: list[URL] = []

    def route(
        self, origin: str, destination: str, *fares: dict[str, Any], back: tuple[dict[str, Any], ...] = ()
    ) -> None:
        for a, b in ((origin, destination), (destination, origin)):
            self.routes.append(
                {
                    "originIata": a,
                    "destinationIata": b,
                    "startDate": "2026-01-01T00:00:00",
                    "endDate": "2027-12-31T00:00:00",
                }
            )
        self.fares[(origin, destination)] = list(fares)
        self.fares[(destination, origin)] = list(back)

    def paths(self) -> list[str]:
        return [url.path.rsplit("/", 1)[-1] for url in self.calls]

    async def handle(self, request: web.Request) -> web.Response:
        self.calls.append(request.url)
        if self.status != 200:
            return web.Response(status=self.status)
        name = request.path.rsplit("/", 1)[-1]
        if name == "Routes":
            return web.json_response(self.routes)
        if name == "cdg":
            return web.Response(text=self.page, content_type="text/html")
        query = request.query
        fares = self.fares.get((query["departureAirport"], query["arrivalAirport"]), [])
        if name == "GetAllFaresByDate":
            if query["departureDateFrom"] != query["departureDateTo"]:
                return web.json_response([])
            return web.json_response(
                [f for f in fares if f["departureDateTime"].startswith(query["departureDateFrom"])]
            )
        cheapest: dict[str, dict[str, Any]] = {}
        for fare in fares:
            day = fare["departureDateTime"][:10]
            if day not in cheapest or fare["outboundPrice"] < cheapest[day]["outboundPrice"]:
                cheapest[day] = fare
        return web.json_response(list(cheapest.values()))


@pytest.fixture
async def easyjet(aiohttp_server: Any) -> AsyncGenerator[Easyjet]:
    fake = Easyjet()
    app = web.Application()
    app.router.add_get("/{tail:.*}", fake.handle)
    server = await aiohttp_server(app)
    with patch("flight_prices_engine.sources.easyjet.BASE_URL", str(server.make_url("")).rstrip("/")):
        yield fake


@pytest.fixture(autouse=True)
def no_delays() -> Generator[None]:
    """The pauses between requests are for the real services only."""
    with (
        patch("flight_prices_engine.const.RYANAIR_DELAY", 0),
        patch("flight_prices_engine.const.EASYJET_DELAY", 0),
        patch("flight_prices_engine.const.GOOGLE_DELAY", (0, 0)),
    ):
        yield


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path)


@pytest.fixture
async def ryanair(aiohttp_server: Any) -> AsyncGenerator[Ryanair]:
    fake = Ryanair()
    app = web.Application()
    app.router.add_get("/farfnd/v4/roundTripFares", fake.handle)
    server = await aiohttp_server(app)
    with patch("flight_prices_engine.sources.ryanair.URL", str(server.make_url("/farfnd/v4/roundTripFares"))):
        yield fake


@pytest.fixture
async def session() -> AsyncGenerator[aiohttp.ClientSession]:
    async with aiohttp.ClientSession() as client:
        yield client


@pytest.fixture
async def make_search(store: Store, session: aiohttp.ClientSession, clock: Clock) -> AsyncGenerator[Any]:
    """A search loaded and searched once, Google round included."""
    searches: list[Search] = []

    async def make(search_id: str = "entry1", **options: Any) -> Search:
        search = Search(search_id, config(**options), store, session, clock)
        searches.append(search)
        await search.load()
        await search.tick()
        await search.wait_google()
        return search

    yield make
    for search in searches:
        await search.close()
