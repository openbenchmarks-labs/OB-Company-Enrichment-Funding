"""Requests to the funding data APIs. Each takes a company domain and returns the raw response."""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.parse import quote

import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool


ROOT = Path(__file__).resolve().parents[1]
TIMEOUT_SECONDS = 45

_transport = threading.local()


def connect_seconds() -> float:
    return getattr(_transport, "connect_seconds", 0.0)


class _TimeConnect:
    def connect(self) -> None:
        start = time.perf_counter()
        try:
            super().connect()
        finally:
            _transport.connect_seconds = connect_seconds() + (time.perf_counter() - start)


class _HTTPConnection(_TimeConnect, HTTPConnection):
    pass


class _HTTPSConnection(_TimeConnect, HTTPSConnection):
    pass


class _HTTPPool(HTTPConnectionPool):
    ConnectionCls = _HTTPConnection


class _HTTPSPool(HTTPSConnectionPool):
    ConnectionCls = _HTTPSConnection


class _TimedAdapter(HTTPAdapter):
    def init_poolmanager(self, *args: Any, **kwargs: Any) -> None:
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": _HTTPPool, "https": _HTTPSPool}

    def proxy_manager_for(self, proxy: str, **kwargs: Any) -> Any:
        manager = super().proxy_manager_for(proxy, **kwargs)
        manager.pool_classes_by_scheme = self.poolmanager.pool_classes_by_scheme
        return manager


def vendor_session() -> requests.Session:
    session = getattr(_transport, "session", None)
    if session is None:
        session = requests.Session()
        session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=()))
        adapter = _TimedAdapter(max_retries=0)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        _transport.session = session
    return session


# HTTP replies that are our failure, not the vendor's: key refused (401, 403), our account out of credit (402), our
# rate limit still hit after the retries (429).
OUR_HTTP = frozenset({401, 402, 403, 429})


def http_failure_class(status: int) -> str:
    return "ours" if status in OUR_HTTP else "vendor"


class OurFailure(RuntimeError):
    """A failure on our side that is not an HTTP refusal: a missing key, or our reader model failing or answering
    outside the schema."""


def our_network(error: BaseException) -> bool:
    """Our resolver or our network failed (no DNS answer, network unreachable): the request never reached the vendor."""
    reason = getattr(error, "reason", None)  # urllib's URLError keeps the socket error here
    text = f"{error} {reason}"
    return isinstance(reason, socket.gaierror) or "NameResolutionError" in text or "Network is unreachable" in text


def failure_class(error: BaseException) -> str:
    """Who caused a failed call: an HTTP reply by its status; a missing key, our code, our reader model, a reply our
    parser cannot read and our network are ours; timeouts and other connection failures are the vendor's. An error that
    wraps another (Nimble's) is classed by the error under it."""
    while error is not None:
        if isinstance(error, HTTPError):
            return http_failure_class(error.code)
        if isinstance(error, requests.HTTPError) and error.response is not None:
            return http_failure_class(error.response.status_code)
        if isinstance(error, (OurFailure, KeyError, TypeError, AttributeError, IndexError, json.JSONDecodeError)) \
                or our_network(error):
            return "ours"
        error = error.__cause__
    return "vendor"


def load_environment() -> None:
    load_dotenv(ROOT / ".env", override=False)


def response_body(response: requests.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return {"non_json_body": response.text[:2000]}


def request(method: str, url: str, **kwargs: Any) -> dict[str, Any]:
    before = connect_seconds()
    started = time.perf_counter()
    with vendor_session().request(
        method, url, timeout=TIMEOUT_SECONDS, stream=True, allow_redirects=method != "POST", **kwargs,
    ) as response:
        try:
            body = response_body(response)
        except requests.RequestException:
            if response.status_code < 300:
                raise
            body = None
        elapsed = time.perf_counter() - started - (connect_seconds() - before)
    return {
        "http_status": response.status_code,
        "latency_ms": round(elapsed * 1000),
        "connection_setup_excluded": True,
        "response": body,
        "rate_limit": {
            key.lower(): value
            for key, value in response.headers.items()
            if key.lower() in {"retry-after", "x-ratelimit-limit", "x-ratelimit-remaining", "ratelimit-limit", "ratelimit-remaining", "x-call-credits-spent"}
        },
    }


def fiber(domain: str) -> dict[str, Any]:
    return request(
        "POST", "https://api.fiber.ai/v1/company-search",
        json={
            "apiKey": os.environ["FIBER_API_KEY"],
            "searchParams": {
                "exactCompanyV2": {"anyOf": [{"identifier": "domain", "domain": domain}]}
            },
        },
    )


def predictleads(domain: str) -> dict[str, Any]:
    return request(
        "GET", f"https://predictleads.com/api/v3/companies/{domain}/financing_events",
        headers={"X-Api-Key": os.environ["PREDICT_LEADS_API_KEY"], "X-Api-Token": os.environ["PREDICT_LEADS_API_TOKEN"], "Accept": "application/json"},
    )


def apollo(domain: str) -> dict[str, Any]:
    return request(
        "GET", "https://api.apollo.io/api/v1/organizations/enrich",
        headers={"x-api-key": os.environ["APOLLO_API_KEY"], "Accept": "application/json"},
        params={"domain": domain},
    )


def people_data_labs(domain: str) -> dict[str, Any]:
    return request(
        "GET", "https://api.peopledatalabs.com/v5/company/enrich",
        headers={"X-Api-Key": os.environ["PEOPLE_DATA_LABS_API_KEY"], "Accept": "application/json"},
        params={"website": domain},
    )


def ocean(domain: str) -> dict[str, Any]:
    fields = ["domain", "name", "fundingRound", "fundingRound.date", "fundingRound.type", "fundingRound.moneyRaisedInUsd", "rootUrl"]
    return request(
        "POST", "https://api.ocean.io/v2/enrich/company",
        headers={"X-Api-Token": os.environ["OCEAN_API_KEY"], "Accept": "application/json", "Content-Type": "application/json"},
        json={"company": {"domain": domain}, "fields": fields},
    )


def explorium(domain: str) -> dict[str, Any]:
    headers = {"api_key": os.environ["EXPLORIUM_API_KEY"], "Content-Type": "application/json"}
    matched = request(
        "POST", "https://api.explorium.ai/v1/businesses/match", headers=headers,
        json={"businesses_to_match": [{"domain": domain}]},
    )
    if not 200 <= matched["http_status"] < 300:
        return {"match": matched}
    body = matched["response"]
    candidates = body.get("matched_businesses", []) if isinstance(body, dict) else []
    business_id = next((item.get("business_id") or item.get("businessId") for item in candidates if isinstance(item, dict)), None)
    if not business_id:
        return {"match": matched, "error": "match returned no business_id"}
    enriched = request(
        "POST", "https://api.explorium.ai/v1/businesses/funding_and_acquisition/bulk_enrich",
        headers=headers, json={"business_ids": [business_id]},
    )
    return {"match": matched, "funding_enrichment": enriched}


def company_enrich(domain: str) -> dict[str, Any]:
    return request(
        "GET", "https://api.companyenrich.com/companies/enrich",
        headers={"Authorization": f"Bearer {os.environ['COMPANY_ENRICH_API_KEY']}", "Accept": "application/json"},
        params={"domain": domain},
    )


def fundable(domain: str) -> dict[str, Any]:
    return request(
        "GET", "https://www.tryfundable.ai/api/v1/company",
        headers={"Authorization": f"Bearer {os.environ['FUNDABLE_API_KEY']}", "Accept": "application/json"},
        params={"domain": domain},
    )


def startupseeker(domain: str) -> dict[str, Any]:
    return request(
        "GET", f"https://startup-seeker.com/api/v4/startups/{quote(domain, safe='')}",
        headers={"Authorization": f"Bearer {os.environ['STARTUPSEEKER_API_KEY']}", "Accept": "application/json"},
        params={"fields": "total_funding_usd", "expand": "funding_rounds"},
    )


PROVIDERS: dict[str, tuple[tuple[str, ...], Callable[[str], dict[str, Any]]]] = {
    "fiber": (("FIBER_API_KEY",), fiber),
    "predictleads": (("PREDICT_LEADS_API_KEY", "PREDICT_LEADS_API_TOKEN"), predictleads),
    "apollo": (("APOLLO_API_KEY",), apollo),
    "people-data-labs": (("PEOPLE_DATA_LABS_API_KEY",), people_data_labs),
    "ocean": (("OCEAN_API_KEY",), ocean),
    "explorium": (("EXPLORIUM_API_KEY",), explorium),
    "company-enrich": (("COMPANY_ENRICH_API_KEY",), company_enrich),
    "fundable": (("FUNDABLE_API_KEY",), fundable),
    "startupseeker": (("STARTUPSEEKER_API_KEY",), startupseeker),
}


def funding_paths(value: Any, path: str = "$") -> list[str]:
    hits: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            child_path = f"{path}.{key}"
            if any(term in key.lower() for term in ("fund", "round", "investment", "amount", "raised", "valuation")):
                hits.append(child_path)
            hits.extend(funding_paths(child, child_path))
    elif isinstance(value, list):
        for index, child in enumerate(value[:5]):
            hits.extend(funding_paths(child, f"{path}[{index}]"))
    return hits
