"""
ingestion/cbr.py

Fetches monthly macroeconomic data (Inflation YoY and Key Rate)
from the CBR SOAP Web Service and writes it to the raw schema in PostgreSQL.

Public function:
    fetch_cbr_macro(from_date, to_date) - monthly macro indicators

The result is a snapshot: raw.cbr_macro is replaced in a single transaction,
so re-runs never create duplicates and CBR revisions are picked up.

Environment variables: DATABASE_URL
"""

import logging
import time
import xml.etree.ElementTree as ET
from datetime import date
from typing import List, Optional, Tuple

import requests

import db

logger = logging.getLogger(__name__)

SOAP_URL = "https://www.cbr.ru/secinfo/secinfo.asmx"
SOAP_ACTION = "http://web.cbr.ru/InflationXML"

MAX_RETRIES = 3
RETRY_DELAY = 5

CBR_COLUMNS = ("period", "key_rate", "inflation_yoy", "target_inflation")

SOAP_BODY_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <InflationXML xmlns="http://web.cbr.ru/">
      <DateFrom>{from_date}T00:00:00</DateFrom>
      <DateTo>{to_date}T00:00:00</DateTo>
    </InflationXML>
  </soap:Body>
</soap:Envelope>"""


def _post_soap(from_date: str, to_date: str) -> str:
    """Sends a POST request to the CBR SOAP API with retries. Returns raw XML text."""
    body = SOAP_BODY_TEMPLATE.format(from_date=from_date, to_date=to_date)
    headers = {
        "Content-Type": "text/xml; charset=utf-8",
        "SOAPAction": SOAP_ACTION,
    }

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.post(
                SOAP_URL, data=body.encode("utf-8"), headers=headers, timeout=30
            )
            response.raise_for_status()
            response.encoding = "utf-8"
            return response.text
        except requests.RequestException as e:
            logger.warning("Attempt %d/%d failed: %s", attempt, MAX_RETRIES, e)
            if attempt == MAX_RETRIES:
                raise
            time.sleep(RETRY_DELAY * attempt)
    raise RuntimeError("unreachable")  # pragma: no cover


def _normalize_period(dts_str: str) -> str:
    """Converts 'MM.YYYY' (e.g. '01.2024') to ISO date 'YYYY-MM-01'."""
    month, year = dts_str.strip().split(".")
    return f"{year}-{int(month):02d}-01"


def _local(tag: str) -> str:
    """Tag name without the XML namespace: '{ns}RI' -> 'RI'."""
    return tag.rsplit("}", 1)[-1]


def _child_text(node: ET.Element, name: str) -> Optional[str]:
    for child in node:
        if _local(child.tag) == name and child.text and child.text.strip():
            return child.text.strip()
    return None


def parse_macro_xml(raw_xml: str) -> List[Tuple[str, Optional[str], Optional[str], Optional[str]]]:
    """
    Extracts (period, key_rate, inflation_yoy, target_inflation) tuples from a
    SOAP response. Namespace-agnostic: works whether the payload elements
    carry the CBR namespace or not.
    """
    root = ET.fromstring(raw_xml)

    result_node = next(
        (el for el in root.iter() if _local(el.tag) == "InflationXMLResult"), None
    )
    if result_node is None:
        logger.warning("InflationXMLResult node not found in response")
        return []

    records = []
    for ri in result_node.iter():
        if _local(ri.tag) != "RI":
            continue
        period = _child_text(ri, "DTS")
        if period is None:
            continue
        records.append((
            _normalize_period(period),
            _child_text(ri, "KeyRate"),
            _child_text(ri, "infVal"),
            _child_text(ri, "AimVal"),
        ))
    return records


def fetch_cbr_macro(from_date: str = "2018-01-01", to_date: Optional[str] = None) -> int:
    """
    Fetches monthly Key Rate, Inflation (YoY) and Target Inflation from CBR.

    infVal is year-over-year inflation (%), e.g. 7.44 = +7.44% vs the same
    month last year. CBR returns the whole range in one response (no paging).

    Returns the number of rows written.
    """
    to_date = to_date or str(date.today())

    logger.info("Fetching CBR macro indicators from %s to %s", from_date, to_date)
    raw_xml = _post_soap(from_date, to_date)

    try:
        records = parse_macro_xml(raw_xml)
    except ET.ParseError as e:
        logger.error("Failed to parse SOAP XML response: %s", e)
        raise

    if not records:
        logger.warning("cbr_macro: no records extracted from response")
        return 0

    written = db.replace_rows("raw.cbr_macro", CBR_COLUMNS, records)
    logger.info("cbr_macro: wrote %d rows", written)
    return written


def main() -> None:
    import argparse

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    parser = argparse.ArgumentParser(description="CBR SOAP ingestion")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p = subparsers.add_parser("macro", help="Load monthly macro indicators (Inflation & Key Rate)")
    p.add_argument("--from-date", default="2018-01-01")
    p.add_argument("--to-date", default=None)

    args = parser.parse_args()
    db.ensure_schema()

    if args.command == "macro":
        print(f"Done: {fetch_cbr_macro(args.from_date, args.to_date)} rows")


if __name__ == "__main__":
    main()
