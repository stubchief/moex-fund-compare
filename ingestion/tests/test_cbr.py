"""Unit tests for ingestion/cbr.py parsing."""

import cbr

WITH_NAMESPACE = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <InflationXMLResponse xmlns="http://web.cbr.ru/">
      <InflationXMLResult>
        <Inflation>
          <RI><DTS>01.2024</DTS><KeyRate>16.00</KeyRate><infVal>7.44</infVal><AimVal>4.00</AimVal></RI>
          <RI><DTS>2.2024</DTS><KeyRate>16.00</KeyRate><infVal>7.69</infVal></RI>
        </Inflation>
      </InflationXMLResult>
    </InflationXMLResponse>
  </soap:Body>
</soap:Envelope>"""

WITHOUT_NAMESPACE = """<?xml version="1.0" encoding="utf-8"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <InflationXMLResponse xmlns="http://web.cbr.ru/">
      <InflationXMLResult>
        <Inflation xmlns="">
          <RI><DTS>03.2024</DTS><KeyRate>16.00</KeyRate><infVal>7.72</infVal><AimVal>4.00</AimVal></RI>
        </Inflation>
      </InflationXMLResult>
    </InflationXMLResponse>
  </soap:Body>
</soap:Envelope>"""


def test_parses_namespaced_payload_and_pads_month():
    rows = cbr.parse_macro_xml(WITH_NAMESPACE)
    assert rows == [
        ("2024-01-01", "16.00", "7.44", "4.00"),
        ("2024-02-01", "16.00", "7.69", None),
    ]


def test_parses_payload_without_namespace():
    assert cbr.parse_macro_xml(WITHOUT_NAMESPACE) == [("2024-03-01", "16.00", "7.72", "4.00")]


def test_missing_result_node_returns_empty():
    xml = '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body/></soap:Envelope>'
    assert cbr.parse_macro_xml(xml) == []


def test_normalize_period():
    assert cbr._normalize_period("1.2024") == "2024-01-01"
    assert cbr._normalize_period(" 12.2023 ") == "2023-12-01"
