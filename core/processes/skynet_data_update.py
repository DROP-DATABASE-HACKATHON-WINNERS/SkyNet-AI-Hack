"""Periodically publish complete SkyNet apartment internet tariff snapshots."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import signal
import threading
from dataclasses import dataclass
from datetime import date, datetime, timezone
from urllib.parse import urljoin, urlsplit

import httpx
import psycopg
from bs4 import BeautifulSoup, Tag
from psycopg.types.json import Jsonb

CATALOG_URL = "https://skynet.ru/internet/tarify/"
SOURCE_PREFIX = CATALOG_URL
REGION = "Санкт-Петербург"
LOGGER = logging.getLogger(__name__)
STOP = threading.Event()
NUMBER = r"\d+(?:[ \u00a0]\d{3})*(?:[,.]\d+)?"
PRICE = re.compile(rf"(?<![\d.])({NUMBER})\s*руб\s*мес", re.I)
SPEED = re.compile(r"(\d+)\s*Мбит\s*(?:/\s*с|сек)", re.I)


@dataclass(frozen=True)
class Fact:
    tariff_code: str
    region: str
    fact_key: str
    value: str | int | float | bool
    unit: str | None
    valid_from: date | None
    valid_until: date | None
    source_url: str


def text(element: Tag) -> str:
    return " ".join(element.get_text(" ", strip=True).split())


def amount(value: str) -> int | float:
    number = float(value.replace(" ", "").replace("\u00a0", "").replace(",", "."))
    return int(number) if number.is_integer() else number


def discover_tariffs(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    urls = set()
    for link in soup.select("h2 a[href]"):
        url = urljoin(CATALOG_URL, link["href"])
        parts = urlsplit(url)
        if parts.netloc == "skynet.ru" and parts.path.startswith("/internet/tarify/"):
            if parts.path != "/internet/tarify/" and not parts.query and not parts.fragment:
                urls.add(url)
    if not urls:
        raise ValueError("No tariff detail links found in the catalogue")
    return sorted(urls)


def parse_tariff(html: str, url: str) -> list[Fact]:
    soup = BeautifulSoup(html, "html.parser")
    facts = []
    for article in soup.select("article.sk-block"):
        sections = article.find_all("section", recursive=False)
        if not sections:
            continue
        primary = text(sections[0])
        names = list(dict.fromkeys(re.findall(r"Тариф\s*«([^»]+)»", primary)))
        if not names:
            continue

        # Shared pricing is attached to each explicitly named tariff.
        conditions = " ".join(text(section) for section in sections[1:])
        price = PRICE.findall(primary)
        if len(price) > 1:
            raise ValueError(f"Ambiguous monthly prices on {url}")
        subscription = next(
            (text(section) for section in sections[1:] if "Абонементы" in text(section)),
            "",
        )
        if not price and not subscription:
            raise ValueError(f"No pricing found on {url}")

        activation = re.search(rf"внесение на счет\s*({NUMBER})\s*руб", conditions, re.I)
        deadline = re.search(r"для подключения по\s*(\d{2}\.\d{2}\.\d{4})", conditions)
        start = re.search(r"(?:акция|тариф)\s+действует\s+с\s*(\d{2}\.\d{2}\.\d{4})", conditions, re.I)
        valid_from = datetime.strptime(start[1], "%d.%m.%Y").date() if start else None

        for name in names:
            if re.fullmatch(r"T-\d+(?: Pro)?", name):
                code = re.sub(r"\s+", "-", name.casefold())
            else:
                code = urlsplit(url).path.rstrip("/").split("/")[-1]
            values: dict[str, tuple[object, str | None]] = {
                "name": (name, None),
                "offer_conditions": (primary + " " + conditions, None),

            }
            if "ограниченному списку адресов" in primary + conditions:
                values["address_check_required"] = (True, None)
            if "только для новых абонентов" in conditions:
                values["new_subscribers_only"] = (True, None)
            if price:
                values["monthly_price"] = (amount(price[0]), "RUB/month")
            # A multi-tariff card lists speeds separately by name.
            speed_source = primary
            if len(names) > 1:
                speed_source = primary.split(f"Тариф «{name}»", 1)[1].split("Тариф «", 1)[0]
            speeds = SPEED.findall(speed_source)
            if speeds:
                values["speed_mbps"] = (int(speeds[0]), "Mbit/s")
            if activation:
                values["activation_deposit"] = (amount(activation[1]), "RUB")
            if deadline:
                # Connection deadline is distinct from when a price ceases to apply.
                end = datetime.strptime(deadline[1], "%d.%m.%Y").date()
                values["connection_deadline"] = (end.isoformat(), None)
            for match in re.finditer(
                rf"(\d+)\s*дней\s*({NUMBER})\s*руб\s*мес\s*"
                rf"разовый платеж\s*[—–-]\s*({NUMBER})\s*руб", subscription, re.I
            ):
                days, monthly, total = match.groups()
                values[f"subscription_{days}_monthly_price"] = (amount(monthly), "RUB/month")
                values[f"subscription_{days}_total_price"] = (amount(total), "RUB")
            if subscription and not any(key.startswith("subscription_") for key in values):
                raise ValueError(f"Subscription layout changed on {url}")
            for key, (value, unit) in values.items():
                facts.append(Fact(code, REGION, key, value, unit, valid_from, None, url))
    if not facts:
        raise ValueError(f"No supported tariff cards found on {url}")
    keys = [(f.tariff_code, f.region, f.fact_key, f.valid_from) for f in facts]
    if len(keys) != len(set(keys)):
        raise ValueError(f"Duplicate tariff facts on {url}")
    return facts


def fetch_page(client: httpx.Client, url: str) -> str:
    response = client.get(url)
    response.raise_for_status()
    if response.status_code != 200 or "html" not in response.headers.get("content-type", ""):
        raise ValueError(f"Expected an HTML page on {url}")
    return response.text


def scrape(client: httpx.Client) -> list[Fact]:
    urls = discover_tariffs(fetch_page(client, CATALOG_URL))
    facts = []
    for url in urls:
        if STOP.is_set():
            raise InterruptedError("Scrape interrupted before publication")
        facts.extend(parse_tariff(fetch_page(client, url), url))
    LOGGER.info("Fetched %d detail pages, extracted %d facts", len(urls), len(facts))
    return facts


def fingerprint(rows: list[tuple]) -> str:
    serialized = sorted(json.dumps(row, ensure_ascii=False, default=str) for row in rows)
    return hashlib.sha256("\n".join(serialized).encode()).hexdigest()


def publish(connection: psycopg.Connection, facts: list[Fact]) -> int | None:
    if not facts:
        raise ValueError("Cannot publish an empty catalogue")
    with connection.transaction():
        # Two service replicas may fetch together; only one publishes at a time.
        connection.execute("SELECT pg_advisory_xact_lock(728194602)")
        latest = connection.execute(
            "SELECT id FROM call_qa.knowledge_snapshot ORDER BY id DESC LIMIT 1"
        ).fetchone()
        previous = []
        if latest:
            previous = connection.execute(
                """SELECT tariff_code, region, fact_key, value, unit,
                          valid_from, valid_until, source_url, observed_at
                   FROM call_qa.tariff_fact WHERE snapshot_id = %s""",
                (latest[0],),
            ).fetchall()
        observed_at = datetime.now(timezone.utc)
        imported = [
            (f.tariff_code, f.region, f.fact_key, f.value, f.unit,
             f.valid_from, f.valid_until, f.source_url, observed_at)
            for f in facts
        ]
        # Keep facts maintained by other importers in the complete snapshot.
        retained = [row for row in previous if not (
            row[7].startswith(SOURCE_PREFIX) and row[1] == REGION
        )]
        combined = retained + imported
        if latest and fingerprint([row[:8] for row in previous]) == fingerprint([row[:8] for row in combined]):
            LOGGER.info("Catalogue unchanged, snapshot %s retained", latest[0])
            return None
        snapshot_id = connection.execute(
            "INSERT INTO call_qa.knowledge_snapshot DEFAULT VALUES RETURNING id"
        ).fetchone()[0]
        with connection.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO call_qa.tariff_fact
                   (snapshot_id, tariff_code, region, fact_key, value, unit,
                    valid_from, valid_until, source_url, observed_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                [(snapshot_id, *row[:3], Jsonb(row[3]), *row[4:])
                 for row in combined],
            )
        LOGGER.info("Published snapshot %s with %d facts", snapshot_id, len(combined))
        return snapshot_id


def update_once() -> int | None:
    with httpx.Client(
        timeout=30,
        follow_redirects=False,
        headers={"User-Agent": "SkyNetQA-TariffUpdater/1.0"},
    ) as client:
        facts = scrape(client)
    with psycopg.connect(connect_timeout=10, autocommit=True) as connection:
        return publish(connection, facts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="Update once and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    interval = int(os.getenv("SKYNET_UPDATE_INTERVAL_SECONDS", "21600"))
    retry = int(os.getenv("SKYNET_UPDATE_RETRY_SECONDS", "300"))
    if interval < 1 or retry < 1:
        raise ValueError("Update and retry intervals must be positive")
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: STOP.set())
    if args.once:
        update_once()
        return
    while not STOP.is_set():
        delay = interval
        try:
            update_once()
        except InterruptedError:
            break
        except Exception:
            LOGGER.exception("Catalogue update failed, previous snapshot retained")
            delay = retry
        STOP.wait(delay)


if __name__ == "__main__":
    main()
