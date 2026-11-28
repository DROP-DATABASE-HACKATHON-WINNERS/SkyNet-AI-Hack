from datetime import date

import pytest

from core.processes.skynet_data_update import discover_tariffs, parse_tariff

URL = "https://skynet.ru/internet/tarify/test/"


def card(primary, details=""):
    return f'<article class="sk-block"><section>{primary}</section><section>{details}</section></article>'


def test_discovery_uses_only_tariff_headings():
    html = """
    <h2><a href="/internet/tarify/test/">Тариф</a></h2>
    <h2><a href="https://elsewhere.test/internet/tarify/x/">Другой сайт</a></h2>
    <a href="/equipment/router/">Роутер</a>
    """
    assert discover_tariffs(html) == [URL]


def test_detail_price_and_conditions_are_not_mixed_with_other_prices():
    html = card(
        'Тариф «Хочу СкайНэт 100» 100 Мбит сек 325 руб мес',
        'Условия акции Условие активации тарифа — внесение на счет 1300 руб. '
        'Тариф доступен для подключения по 30.11.2026 г. '
        'Акция доступна только для новых абонентов и действует по ограниченному списку адресов.',
    ) + card("Оборудование 16000 руб")
    facts = {f.fact_key: f for f in parse_tariff(html, URL)}
    assert facts["monthly_price"].value == 325
    assert facts["speed_mbps"].value == 100
    assert facts["activation_deposit"].value == 1300
    assert facts["connection_deadline"].value == "2026-11-30"
    assert facts["monthly_price"].valid_from is None
    assert facts["monthly_price"].valid_until is None
    assert facts["new_subscribers_only"].value is True


def test_separate_tariff_speeds_and_subscription_prices():
    html = card(
        'Тариф «T-100» 100 Мбит сек Тариф «T-250» 250 Мбит сек 850 руб мес',
        'Абонементы 90 дней 800 руб мес разовый платеж — 2400 руб. '
        '365 дней 700 руб мес разовый платеж — 8400 руб.',
    )
    facts = {(f.tariff_code, f.fact_key): f.value for f in parse_tariff(html, URL)}
    assert facts["t-100", "speed_mbps"] == 100
    assert facts["t-250", "speed_mbps"] == 250
    assert facts["t-250", "monthly_price"] == 850
    assert facts["t-100", "subscription_365_total_price"] == 8400


def test_no_false_eligibility_from_missing_conditions():
    facts = {f.fact_key for f in parse_tariff(card('Тариф «X» 500 руб мес'), URL)}
    assert "new_subscribers_only" not in facts
    assert "address_check_required" not in facts


@pytest.mark.parametrize("html", ["<h1>Captcha</h1>", card('Тариф «X» цена по запросу')])
def test_changed_layout_fails_instead_of_publishing_empty_data(html):
    with pytest.raises(ValueError):
        parse_tariff(html, URL)


def test_tv_channels_follow_the_preceding_tariff_card():
    from core.processes.skynet_data_update import COLUMNS, REGION, read_detail

    rows = {name: set() for name in COLUMNS}
    def channel_block(name):
        return (f'<article class="sk-block"><header>Цифровое ТВ</header>'
                f'<div class="text-xs font-rubik tracking-normal">{name}</div></article>')

    html = (card("Тариф «T-100» 850 руб мес") + channel_block("Первый")
            + card("Тариф «T-100 Pro» 950 руб мес") + channel_block("Второй HD"))
    read_detail(html, URL, rows, {})
    assert rows["tv_package_channel"] == {
        ("internet-t-100", "первый", "Первый", URL),
        ("internet-t-100-pro", "второй hd", "Второй HD", URL),
    }
    assert ("t-100", REGION, "name", "T-100", None, None, None, URL) in rows["tariff_fact"]
