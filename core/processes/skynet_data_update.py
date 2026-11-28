"""Periodically publish complete SkyNet apartment internet tariff snapshots."""

from __future__ import annotations

import argparse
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


# Column order also defines the insert order of parent and child relations.
COLUMNS = {
    "tariff_fact": "tariff_code region fact_key value unit valid_from valid_until",
    "catalog_offer": "region tariff_code",
    "equipment": "equipment_code model_name",
    "tv_package": "package_code package_name",
    "address_availability": "region tariff_code house_key display_address available",
    "equipment_offer": "region tariff_code equipment_code acquisition price_rub",
    "tariff_tv_package": "region tariff_code package_code monthly_price_rub",
    "tv_package_channel": "package_code channel_code channel_name",
}
EQUIPMENT_PATH = "/internet/oborudovanie/"
PACKAGE_PATH = "/tv/pakety/"


def read_detail(html, url, rows, packages):
    facts = parse_tariff(html, url)
    offers = {f.tariff_code for f in facts}
    for f in facts:
        rows["tariff_fact"].add((f.tariff_code, f.region, f.fact_key, f.value, f.unit,
                                f.valid_from, f.valid_until, url))
    for code in offers:
        rows["catalog_offer"].add((REGION, code, url))

    soup = BeautifulSoup(html, "html.parser")
    current = []
    for article in soup.select("article.sk-block"):
        section = article.find("section", recursive=False)
        if section:
            names = re.findall(r"Тариф\s*«([^»]+)»", text(section))
            if names:
                current = [f.tariff_code for f in facts if f.fact_key == "name" and f.value in names]
        if not text(article).startswith("Цифровое ТВ"):
            continue
        channels = [text(el) for el in article.select("div.text-xs.font-rubik.tracking-normal")]
        if not channels or not current:
            raise ValueError(f"Incomplete TV channel list on {url}")
        for code in current:
            package = f"internet-{code}"
            rows["tv_package"].add((package, "Цифровое ТВ", url))
            rows["tariff_tv_package"].add((REGION, code, package, None, url))
            for name in channels:
                rows["tv_package_channel"].add((package, name.casefold(), name, url))

    for card in soup.select("li.carousel__slide div.sk-block"):
        link = next((a for a in card.select("a[href]") if text(a) and text(a) != "подробнее"), None)
        if not link:
            continue
        path = link["href"]
        if not path.startswith((EQUIPMENT_PATH, PACKAGE_PATH)):
            continue
        target = urljoin(CATALOG_URL, path)
        slug = path.strip("/").split("/")[-1]
        heading = text(link.parent.parent)
        if path.startswith(PACKAGE_PATH):
            price = PRICE.search(heading)
            if not price:
                raise ValueError(f"Missing package price on {url}: {slug}")
            packages[target] = slug
            for code in offers:
                rows["tariff_tv_package"].add((REGION, code, slug, amount(price[1]), url))
        else:
            if slug == "old-router":  # Link to an archive rather than a model.
                continue
            rows["equipment"].add((slug, text(link), target))
            price = re.fullmatch(rf"({NUMBER})\s*руб(?:\s*(мес))?", heading.removeprefix(text(link)).strip())
            if price:
                mode = "monthly_rental" if price[2] else "purchase"
                for code in offers:
                    rows["equipment_offer"].add((REGION, code, slug, mode, amount(price[1]), url))


def scrape(client):
    rows = {table: set() for table in COLUMNS}
    packages = {}
    for url in discover_tariffs(fetch_page(client, CATALOG_URL)):
        if STOP.is_set():
            raise InterruptedError("Scrape interrupted")
        read_detail(fetch_page(client, url), url, rows, packages)
    for url, slug in packages.items():
        soup = BeautifulSoup(fetch_page(client, url), "html.parser")
        title = soup.select_one("h1")
        article = title.find_parent("article") if title else None
        channels = article.select("span.inline-block.rounded-md") if article else []
        if not channels and (article is None or not re.search(r"\b0 каналов\b", text(article))):
            raise ValueError(f"Missing TV package channels on {url}")
        rows["tv_package"].add((slug, text(title), url))
        for channel in channels:
            name = text(channel)
            rows["tv_package_channel"].add((slug, name.casefold(), name, url))
    return rows


def owns(table, row):
    url = row[-2]
    if table == "equipment":
        return url.startswith(urljoin(CATALOG_URL, EQUIPMENT_PATH))
    if table in ("tv_package", "tv_package_channel"):
        return url.startswith(SOURCE_PREFIX) or url.startswith(urljoin(CATALOG_URL, PACKAGE_PATH))
    if table == "address_availability":
        return False  # No public house-level results in the scraped cards.
    region = row[1] if table == "tariff_fact" else row[0]
    return region == REGION and url.startswith(SOURCE_PREFIX)


def publish(connection, catalogue):
    if not catalogue["catalog_offer"] or not catalogue["tariff_fact"]:
        raise ValueError("Cannot publish an empty catalogue")
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(728194602)")
        latest = connection.execute("SELECT max(id) FROM call_qa.knowledge_snapshot").fetchone()[0]
        observed = datetime.now(timezone.utc)
        pending = {}
        changed = False
        for table, fields in COLUMNS.items():
            columns = ", ".join(fields.split()) + ", source_url, observed_at"
            previous = connection.execute(
                f"SELECT {columns} FROM call_qa.{table} WHERE snapshot_id = %s", (latest,)
            ).fetchall() if latest is not None else []
            retained = [row for row in previous if not owns(table, row)]
            combined = retained + [(*row, observed) for row in catalogue[table]]
            changed |= {row[:-1] for row in previous} != {row[:-1] for row in combined}
            pending[table] = columns, combined
        if not changed:
            LOGGER.info("Catalogue unchanged, snapshot %s retained", latest)
            return None
        snapshot = connection.execute(
            "INSERT INTO call_qa.knowledge_snapshot DEFAULT VALUES RETURNING id"
        ).fetchone()[0]
        with connection.cursor() as cursor:
            for table, (columns, rows) in pending.items():
                values = []
                for row in rows:
                    if table == "tariff_fact":
                        row = (*row[:3], Jsonb(row[3]), *row[4:])
                    values.append((snapshot, *row))
                if values:
                    placeholders = ", ".join(["%s"] * len(values[0]))
                    cursor.executemany(
                        f"INSERT INTO call_qa.{table} (snapshot_id, {columns}) VALUES ({placeholders})",
                        values,
                    )
        LOGGER.info("Published snapshot %s: %s", snapshot, {table: len(rows) for table, (_, rows) in pending.items()})
        return snapshot


def update_once() -> int | None:
    with httpx.Client(
        timeout=30,
        follow_redirects=False,
        headers={"User-Agent": "SkyNetQA-TariffUpdater/1.0"},
    ) as client:
        catalogue = scrape(client)
    with psycopg.connect(connect_timeout=10, autocommit=True) as connection:
        return publish(connection, catalogue)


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
