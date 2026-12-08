"""Eastmoney kline: tell a throttled response apart from an uncovered symbol.

On 2026-11-30 a throttled Eastmoney call answered HTTP 200 with ``data: null``.
The client read that as "no bars in this range", raised ``NoMarketDataError``,
and the analyst concluded the *symbol* was uncovered or the ticker mapping was
wrong — a vendor outage misreported as a fact about the company.
"""

import pytest

from tradingagents.dataflows.errors import VendorUnavailableError
from tradingagents.dataflows.vendors.eastmoney import client


class _Resp:
    text = "{}"

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


@pytest.fixture
def patch_get(monkeypatch):
    def _patch(payload):
        monkeypatch.setattr(client, "_get", lambda *a, **k: _Resp(payload))

    return _patch


@pytest.fixture
def no_tencent(monkeypatch):
    """Keep the unit tests off the network: the Tencent fallback is an outage path."""

    def _boom(*a, **k):
        raise VendorUnavailableError("tencent disabled in tests")

    monkeypatch.setattr(client, "_kline_tencent", _boom)


@pytest.mark.unit
def test_throttled_payload_is_a_vendor_outage_not_a_missing_symbol(patch_get, no_tencent):
    patch_get({"rc": 0, "data": None})

    with pytest.raises(VendorUnavailableError, match="tencent disabled"):
        client.kline("600885.SS", "20261120", "20261130")


@pytest.mark.unit
def test_throttled_payload_is_retried_before_failing(patch_get, monkeypatch, no_tencent):
    calls = []

    def _counting_get(*a, **k):
        calls.append(1)
        return _Resp({"rc": 0, "data": None})

    monkeypatch.setattr(client, "_get", _counting_get)
    monkeypatch.setattr(client.time, "sleep", lambda *_: None)

    with pytest.raises(VendorUnavailableError):
        client.kline("600885.SS", "20261120", "20261130")
    assert len(calls) == 3


@pytest.mark.unit
def test_outage_falls_back_to_tencent_and_tags_the_source(patch_get, monkeypatch):
    """Eastmoney's history host going down must not erase the price series."""
    patch_get({"rc": 0, "data": None})
    monkeypatch.setattr(client.time, "sleep", lambda *_: None)
    monkeypatch.setattr(
        client, "_kline_tencent",
        lambda *a, **k: [{"date": "2026-11-27", "open": 1.0, "close": 2.0, "high": 2.1,
                          "low": 0.9, "volume": 100, "amount": 200.0, "source": "tencent"}],
    )

    rows = client.kline("600885.SS", "20261120", "20261130")
    assert rows[0]["source"] == "tencent"


@pytest.mark.unit
def test_genuine_empty_range_does_not_call_the_fallback(patch_get, monkeypatch):
    """A well-formed "no bars here" is a fact; another vendor must not overwrite it."""
    patch_get({"rc": 0, "data": {"klines": []}})

    def _never(*a, **k):
        raise AssertionError("fallback must not run for a well-formed empty range")

    monkeypatch.setattr(client, "_kline_tencent", _never)
    assert client.kline("600885.SS", "20990101", "20991231") == []


@pytest.mark.unit
def test_transient_empty_payload_recovers_on_retry(patch_get, monkeypatch):
    responses = [
        {"rc": 0, "data": None},
        {"rc": 0, "data": {"klines": ["2026-11-27,34.20,33.74,34.70,33.73,130507,440330618.0"]}},
    ]
    monkeypatch.setattr(client, "_get", lambda *a, **k: _Resp(responses.pop(0)))
    monkeypatch.setattr(client.time, "sleep", lambda *_: None)

    rows = client.kline("600885.SS", "20261120", "20261130")
    assert len(rows) == 1
    assert rows[0]["date"] == "2026-11-27"


@pytest.mark.unit
def test_wellformed_payload_with_no_bars_is_an_empty_range(patch_get):
    patch_get({"rc": 0, "data": {"klines": []}})

    assert client.kline("600885.SS", "20990101", "20991231") == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "symbol,secid,secucode",
    [
        ("600885", "1.600885", "600885.SH"),
        ("600885.SS", "1.600885", "600885.SH"),
        ("002415", "0.002415", "002415.SZ"),
        ("000823", "0.000823", "000823.SZ"),
        ("300750", "0.300750", "300750.SZ"),
    ],
)
def test_bare_a_share_codes_resolve_like_suffixed_ones(symbol, secid, secucode):
    """Bare codes are what the prompts, PORTFOLIO and --tickers actually carry."""
    assert client.is_cn_symbol(symbol)
    assert client.to_secid(symbol) == secid
    assert client.secucode(symbol) == secucode


@pytest.mark.unit
@pytest.mark.parametrize("symbol", ["AAPL", "600885.HK", "60088", "60088A", ""])
def test_non_a_share_symbols_stay_out(symbol):
    assert not client.is_cn_symbol(symbol)
