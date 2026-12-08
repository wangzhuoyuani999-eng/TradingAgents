"""Eastmoney statements: the three filings A-share diligence used to be missing.

Until 2026-12-08 the Eastmoney vendor had no ``get_balance_sheet`` /
``get_income_statement`` / ``get_cashflow`` at all, so the configured chain
``eastmoney,sec_edgar,yfinance`` collapsed to SEC EDGAR + Yahoo for every A-share
and every run reported the statements as NO_DATA_AVAILABLE. These tests pin the
behaviour that fixes that: the right template family is picked, point-in-time
filtering holds, and the router actually exposes the vendor.
"""

import pytest

from tradingagents.dataflows.errors import NoMarketDataError
from tradingagents.dataflows.router import VENDOR_METHODS
from tradingagents.dataflows.vendors.eastmoney import statements


class _Resp:
    def __init__(self, payload):
        self._payload = payload
        self.text = "{}"

    def json(self):
        return self._payload


def _row(**over):
    row = {
        "SECUCODE": "600428.SH",
        "SECURITY_NAME_ABBR": "中远海特",
        "CURRENCY": "CNY",
        "REPORT_DATE": "2026-09-30 00:00:00",
        "REPORT_TYPE": "三季报",
        "REPORT_DATE_NAME": "2026三季报",
        "NOTICE_DATE": "2026-10-29 00:00:00",
        "TOTAL_ASSETS": 45998189019.7,
        "TOTAL_LIABILITIES": 25235962046.73,
        "TOTAL_CURRENT_ASSETS": 14988001482.4,
        "TOTAL_CURRENT_LIAB": 12012564443.15,
        "TOTAL_PARENT_EQUITY": 18135932055.77,
        "MONETARYFUNDS": 7973763192.51,
    }
    row.update(over)
    return row


@pytest.fixture
def fake_get(monkeypatch):
    """Return queued payloads; records the params of every call."""
    calls: list[dict] = []

    def _install(payloads):
        queue = list(payloads)

        def _get(url, params, timeout=15):
            calls.append(params)
            return _Resp(queue.pop(0) if queue else {"result": {"data": []}})

        monkeypatch.setattr(statements, "_get", _get)
        return calls

    return _install


@pytest.mark.unit
def test_balance_sheet_renders_filed_items_and_computed_ratios(fake_get):
    fake_get([{"result": {"data": [_row()]}}])

    out = statements.get_balance_sheet("600428", "quarterly", "2026-12-08")

    assert "资产负债表 for 600428" in out
    assert "RPT_F10_FINANCE_GBALANCE" in out
    assert "总资产" in out and "负债合计" in out
    # 资产负债率 is computed, not guessed by the analyst
    assert "（计算）资产负债率 %" in out
    assert "54.86" in out  # 25,235,962,046.73 / 45,998,189,019.7


@pytest.mark.unit
def test_annual_frequency_asks_for_annual_reports_only(fake_get):
    calls = fake_get([{"result": {"data": [_row(REPORT_TYPE="年报", REPORT_DATE_NAME="2025年报")]}}])

    statements.get_balance_sheet("600428", "annual", "2026-12-08")

    assert '(REPORT_TYPE="年报")' in calls[0]["filter"]


@pytest.mark.unit
def test_bank_template_is_used_when_the_general_one_is_empty(fake_get):
    calls = fake_get([
        {"result": {"data": []}},                       # G: 一般企业 empty
        {"result": {"data": [_row(SECURITY_NAME_ABBR="工商银行")]}},  # B: 银行
    ])

    out = statements.get_balance_sheet("601398", "quarterly", "2026-12-08")

    assert "RPT_F10_FINANCE_BBALANCE" in out
    assert [c["reportName"] for c in calls] == [
        "RPT_F10_FINANCE_GBALANCE", "RPT_F10_FINANCE_BBALANCE",
    ]


@pytest.mark.unit
def test_point_in_time_never_shows_a_filing_announced_later(fake_get):
    fake_get([{"result": {"data": [
        _row(REPORT_DATE="2026-09-30 00:00:00", NOTICE_DATE="2026-10-29 00:00:00",
             REPORT_DATE_NAME="2026三季报"),
        _row(REPORT_DATE="2026-12-31 00:00:00", NOTICE_DATE="2027-03-30 00:00:00",
             REPORT_DATE_NAME="2026年报"),
    ]}}])

    out = statements.get_balance_sheet("600428", "quarterly", "2026-12-08")

    assert "2026三季报" in out
    assert "2026年报" not in out


@pytest.mark.unit
def test_no_rows_from_any_template_is_no_data_not_an_outage(fake_get):
    fake_get([{"result": {"data": []}}] * 3)

    with pytest.raises(NoMarketDataError):
        statements.get_balance_sheet("600428", "quarterly", "2026-12-08")


@pytest.mark.unit
def test_non_a_share_symbol_is_rejected():
    with pytest.raises(NoMarketDataError):
        statements.get_income_statement("AAPL", "quarterly", "2026-12-08")


@pytest.mark.unit
@pytest.mark.parametrize(
    "method,impl",
    [
        ("get_balance_sheet", statements.get_balance_sheet),
        ("get_income_statement", statements.get_income_statement),
        ("get_cashflow", statements.get_cashflow),
    ],
)
def test_router_exposes_eastmoney_for_every_statement(method, impl):
    """The configured chain starts with eastmoney; it must actually be in it."""
    assert VENDOR_METHODS[method]["eastmoney"] is impl
