"""Products visible in the latest published SkyNet apartment catalogue."""
from sqlalchemy import text


def list_offers(session):
    rows = session.execute(text("""
        SELECT tariff_code, jsonb_object_agg(fact_key, value) AS facts, min(source_url) AS source
        FROM tariff_tool.tariff_fact
        WHERE snapshot_id = (SELECT max(snapshot_id) FROM tariff_tool.tariff_fact)
          AND region = 'Санкт-Петербург'
        GROUP BY tariff_code ORDER BY tariff_code
    """))
    return [dict(code=code, name=facts.get("name", code), speed=f"{facts['speed_mbps']} Мбит/с"
                 if "speed_mbps" in facts else "", price_from=facts.get("monthly_price"),
                 promo=bool(facts.get("connection_deadline")), promo_terms=facts.get("offer_conditions", ""),
                 regular_price=None, source_note=source, availability="проверяется по адресу")
            for code, facts, source in rows]


def coverage(session, address):
    rows = session.execute(text("""
        SELECT o.tariff_code, a.available
        FROM tariff_tool.catalog_offer o
        LEFT JOIN tariff_tool.address_availability a
          ON a.snapshot_id=o.snapshot_id AND a.region=o.region AND a.tariff_code=o.tariff_code
          AND lower(a.display_address)=lower(:address)
        WHERE o.snapshot_id=(SELECT max(snapshot_id) FROM tariff_tool.tariff_fact)
          AND o.region='Санкт-Петербург'
    """), {"address": " ".join(address.split())}).all()
    offers = [code for code, available in rows if available]
    status = "unknown"
    if offers:
        status = "available"
    elif rows and all(available is False for _, available in rows):
        status = "unavailable"
    return {"address": address, "status": status, "offers": offers}
