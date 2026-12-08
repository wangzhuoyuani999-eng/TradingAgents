"""A-share balance sheet / income statement / cash flow from Eastmoney F10.

Until 2026-12-08 this vendor only served ``get_fundamentals``. The three
statement tools had **no Eastmoney implementation at all**, so the configured
chain ``eastmoney,sec_edgar,yfinance`` silently collapsed to SEC EDGAR + Yahoo
for every A-share — and Yahoo answers nothing for ``.SS``/``.SZ``. Every
diligence run therefore reported the same thing: "三张报表全部
NO_DATA_AVAILABLE / Eastmoney 连接中断", and the analysts downgraded to
Underweight/Sell on the strength of missing data.

Eastmoney publishes the full statements under three report families, one per
accounting template:

    RPT_F10_FINANCE_G{BALANCE,INCOME,CASHFLOW}   一般企业
    RPT_F10_FINANCE_B{...}                       银行
    RPT_F10_FINANCE_I{...}                       保险

They are tried in that order and the first non-empty family wins, so banks and
insurers no longer look like companies without filings.
"""

from __future__ import annotations

from typing import Annotated

from tradingagents.dataflows.errors import NoMarketDataError

from .client import F10_URL, _get, _json, is_cn_symbol, secucode

_PREFIXES = ("G", "B", "I")

# Metadata / placeholder columns that are never line items.
_SKIP_EXACT = {
    "SECUCODE", "SECURITY_CODE", "SECURITY_NAME_ABBR", "ORG_CODE", "ORG_TYPE",
    "REPORT_DATE", "REPORT_TYPE", "REPORT_DATE_NAME", "SECURITY_TYPE_CODE",
    "NOTICE_DATE", "UPDATE_DATE", "CURRENCY", "LISTING_STATE", "DATE_TYPE_CODE",
    "REPORT_TYPE_CODE", "DATA_STATE", "INDUSTRY_CODE", "INDUSTRY_NAME", "MARKET",
    "TRADE_MARKET_CODE",
}
_SKIP_SUFFIX = ("_YOY", "_RATIO", "_BALANCE")

# Curated line items, in reading order. Keys absent from a given template
# (bank/insurance differ) are skipped; anything non-null that is not curated is
# still listed afterwards, so no filed item is dropped on the floor.
_BALANCE_ITEMS = [
    ("TOTAL_ASSETS", "总资产"),
    ("TOTAL_CURRENT_ASSETS", "流动资产合计"),
    ("MONETARYFUNDS", "货币资金"),
    ("CASH_DEPOSIT_PBC", "存放央行款项"),
    ("NOTE_ACCOUNTS_RECE", "应收票据及应收账款"),
    ("ACCOUNTS_RECE", "应收账款"),
    ("PREPAYMENT", "预付款项"),
    ("INVENTORY", "存货"),
    ("TOTAL_NONCURRENT_ASSETS", "非流动资产合计"),
    ("LOAN_ADVANCE", "发放贷款及垫款"),
    ("LONG_EQUITY_INVEST", "长期股权投资"),
    ("FIXED_ASSET", "固定资产"),
    ("CIP", "在建工程"),
    ("USERIGHT_ASSET", "使用权资产"),
    ("INTANGIBLE_ASSET", "无形资产"),
    ("GOODWILL", "商誉"),
    ("TOTAL_LIABILITIES", "负债合计"),
    ("TOTAL_CURRENT_LIAB", "流动负债合计"),
    ("SHORT_LOAN", "短期借款"),
    ("NOTE_ACCOUNTS_PAYABLE", "应付票据及应付账款"),
    ("ADVANCE_RECEIVABLES", "预收款项"),
    ("CONTRACT_LIAB", "合同负债"),
    ("STAFF_SALARY_PAYABLE", "应付职工薪酬"),
    ("TAX_PAYABLE", "应交税费"),
    ("NONCURRENT_LIAB_1YEAR", "一年内到期的非流动负债"),
    ("TOTAL_NONCURRENT_LIAB", "非流动负债合计"),
    ("LONG_LOAN", "长期借款"),
    ("BOND_PAYABLE", "应付债券"),
    ("LEASE_LIAB", "租赁负债"),
    ("ACCEPT_DEPOSIT", "吸收存款"),
    ("TOTAL_PARENT_EQUITY", "归属于母公司股东权益"),
    ("MINORITY_EQUITY", "少数股东权益"),
    ("TOTAL_EQUITY", "股东权益合计"),
    ("SHARE_CAPITAL", "股本"),
    ("CAPITAL_RESERVE", "资本公积"),
    ("SURPLUS_RESERVE", "盈余公积"),
    ("UNASSIGN_RPOFIT", "未分配利润"),
]

_INCOME_ITEMS = [
    ("TOTAL_OPERATE_INCOME", "营业总收入"),
    ("OPERATE_INCOME", "营业收入"),
    ("TOTAL_OPERATE_COST", "营业总成本"),
    ("OPERATE_COST", "营业成本"),
    ("OPERATE_TAX_ADD", "税金及附加"),
    ("SALE_EXPENSE", "销售费用"),
    ("MANAGE_EXPENSE", "管理费用"),
    ("RESEARCH_EXPENSE", "研发费用"),
    ("FINANCE_EXPENSE", "财务费用"),
    ("INTEREST_NI", "利息净收入"),
    ("FEE_COMMISSION_NI", "手续费及佣金净收入"),
    ("EARNED_PREMIUM", "已赚保费"),
    ("INVEST_INCOME", "投资收益"),
    ("CREDIT_IMPAIRMENT_INCOME", "信用减值损失"),
    ("OPERATE_PROFIT", "营业利润"),
    ("NONBUSINESS_INCOME", "营业外收入"),
    ("NONBUSINESS_EXPENSE", "营业外支出"),
    ("TOTAL_PROFIT", "利润总额"),
    ("INCOME_TAX", "所得税费用"),
    ("NETPROFIT", "净利润"),
    ("PARENT_NETPROFIT", "归属于母公司股东的净利润"),
    ("DEDUCT_PARENT_NETPROFIT", "扣除非经常性损益后的归母净利润"),
    ("MINORITY_INTEREST", "少数股东损益"),
    ("BASIC_EPS", "基本每股收益(元/股)"),
    ("DILUTED_EPS", "稀释每股收益(元/股)"),
]

_CASHFLOW_ITEMS = [
    ("SALES_SERVICES", "销售商品、提供劳务收到的现金"),
    ("TOTAL_OPERATE_INFLOW", "经营活动现金流入小计"),
    ("BUY_SERVICES", "购买商品、接受劳务支付的现金"),
    ("PAY_STAFF_CASH", "支付给职工的现金"),
    ("PAY_ALL_TAX", "支付的各项税费"),
    ("TOTAL_OPERATE_OUTFLOW", "经营活动现金流出小计"),
    ("NETCASH_OPERATE", "经营活动产生的现金流量净额"),
    ("TOTAL_INVEST_INFLOW", "投资活动现金流入小计"),
    ("CONSTRUCT_LONG_ASSET", "购建固定资产等支付的现金"),
    ("TOTAL_INVEST_OUTFLOW", "投资活动现金流出小计"),
    ("NETCASH_INVEST", "投资活动产生的现金流量净额"),
    ("TOTAL_FINANCE_INFLOW", "筹资活动现金流入小计"),
    ("RECEIVE_LOAN_CASH", "取得借款收到的现金"),
    ("PAY_DEBT_CASH", "偿还债务支付的现金"),
    ("ASSIGN_DIVIDEND_PORFIT", "分配股利、利润支付的现金"),
    ("TOTAL_FINANCE_OUTFLOW", "筹资活动现金流出小计"),
    ("NETCASH_FINANCE", "筹资活动产生的现金流量净额"),
    ("CCE_ADD", "现金及现金等价物净增加额"),
    ("BEGIN_CCE", "期初现金及现金等价物余额"),
    ("END_CCE", "期末现金及现金等价物余额"),
]

_SPECS = {
    "balance": ("BALANCE", "资产负债表", _BALANCE_ITEMS),
    "income": ("INCOME", "利润表", _INCOME_ITEMS),
    "cashflow": ("CASHFLOW", "现金流量表", _CASHFLOW_ITEMS),
}

_PERIODS = {"quarterly": 6, "annual": 5}
_MAX_OTHER_ITEMS = 25


def _fetch(symbol: str, kind: str, freq: str, periods: int) -> tuple[str, list[dict]]:
    """Newest-first rows from the first template family that has this symbol."""
    report_kind = _SPECS[kind][0]
    filters = [f'(SECUCODE="{secucode(symbol)}")']
    if freq == "annual":
        filters.append('(REPORT_TYPE="年报")')
    params = {
        "columns": "ALL",
        "filter": "".join(filters),
        "pageNumber": 1,
        "pageSize": periods + 4,
        "sortColumns": "REPORT_DATE",
        "sortTypes": -1,
    }
    for prefix in _PREFIXES:
        report = f"RPT_F10_FINANCE_{prefix}{report_kind}"
        payload = _json(_get(F10_URL, {**params, "reportName": report}))
        rows = (payload.get("result") or {}).get("data") or []
        if rows:
            return report, rows
    raise NoMarketDataError(
        symbol, symbol,
        f"Eastmoney has no {kind} statement rows for {secucode(symbol)} "
        f"(tried templates {'/'.join(_PREFIXES)}, freq={freq})",
    )


def _is_item(key: str) -> bool:
    return key not in _SKIP_EXACT and not key.endswith(_SKIP_SUFFIX)


def _fmt(value) -> str:
    if value is None or value == "":
        return "—"
    if isinstance(value, (int, float)):
        if abs(value) >= 1e8:
            return f"{value / 1e8:,.2f}亿"
        if abs(value) < 10:
            return f"{value:,.4f}"
        return f"{value:,.2f}"
    return str(value)


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _statement(
    symbol: str,
    kind: str,
    freq: str,
    as_of_date: str | None,
) -> str:
    if not is_cn_symbol(symbol):
        raise NoMarketDataError(symbol, symbol, "Eastmoney statements cover A-shares only")

    freq = "annual" if str(freq).lower().startswith("ann") else "quarterly"
    periods = _PERIODS[freq]
    report, rows = _fetch(symbol, kind, freq, periods)

    # Point-in-time: a run dated in the past must not see filings announced later.
    if as_of_date:
        rows = [r for r in rows if (r.get("NOTICE_DATE") or "")[:10] <= as_of_date]
    rows = sorted(rows, key=lambda r: str(r.get("REPORT_DATE") or ""), reverse=True)[:periods]
    if not rows:
        raise NoMarketDataError(
            symbol, symbol,
            f"no {kind} statement announced on or before {as_of_date}",
        )

    _, title, items = _SPECS[kind]
    latest = rows[0]
    header = [f"| 科目 | " + " | ".join(
        f"{(r.get('REPORT_DATE_NAME') or r.get('REPORT_DATE') or '')[:10]}"
        f"（公告 {(r.get('NOTICE_DATE') or '')[:10]}）" for r in rows
    ) + " |"]
    header.append("|---" * (len(rows) + 1) + "|")

    body: list[str] = []
    seen: set[str] = set()
    for key, label in items:
        if key not in latest:
            continue
        seen.add(key)
        body.append(f"| {label} | " + " | ".join(_fmt(r.get(key)) for r in rows) + " |")

    # Ratios the analysts ask for first; computed here so they are never guessed.
    if kind == "balance":
        for label, num, den in (
            ("（计算）资产负债率 %", "TOTAL_LIABILITIES", "TOTAL_ASSETS"),
            ("（计算）流动比率", "TOTAL_CURRENT_ASSETS", "TOTAL_CURRENT_LIAB"),
            ("（计算）归母权益/总资产 %", "TOTAL_PARENT_EQUITY", "TOTAL_ASSETS"),
        ):
            cells = []
            for r in rows:
                a, b = _num(r.get(num)), _num(r.get(den))
                if a is None or not b:
                    cells.append("—")
                elif label.endswith("%"):
                    cells.append(f"{a / b * 100:,.2f}")
                else:
                    cells.append(f"{a / b:,.2f}")
            body.append(f"| {label} | " + " | ".join(cells) + " |")

    # Anything filed that the curated list does not name — keep it, capped.
    others = [k for k in latest if _is_item(k) and k not in seen and _num(latest.get(k)) is not None]
    others.sort(key=lambda k: abs(_num(latest[k]) or 0), reverse=True)
    for key in others[:_MAX_OTHER_ITEMS]:
        body.append(f"| {key} | " + " | ".join(_fmt(r.get(key)) for r in rows) + " |")

    lines = [
        f"# {title} for {symbol.upper()} ({freq})",
        f"Source: Eastmoney F10 · {report}",
        f"Name: {latest.get('SECURITY_NAME_ABBR')}　Currency: {latest.get('CURRENCY') or 'CNY'}"
        "　单位：元（每股指标为元/股；金额 ≥1 亿显示为「x.xx亿」）",
        f"Latest report: {(latest.get('REPORT_DATE_NAME') or '')[:10]}"
        f"，公告日 {(latest.get('NOTICE_DATE') or '')[:10]}",
        "",
        *header,
        *body,
    ]
    return "\n".join(lines)


def get_balance_sheet(
    ticker: Annotated[str, "ticker symbol of the company"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    as_of_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
):
    """Balance sheet (资产负债表) from Eastmoney F10, newest period first."""
    return _statement(ticker, "balance", freq, as_of_date)


def get_income_statement(
    ticker: Annotated[str, "ticker symbol of the company"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    as_of_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
):
    """Income statement (利润表) from Eastmoney F10, newest period first."""
    return _statement(ticker, "income", freq, as_of_date)


def get_cashflow(
    ticker: Annotated[str, "ticker symbol of the company"],
    freq: Annotated[str, "frequency of data: 'annual' or 'quarterly'"] = "quarterly",
    as_of_date: Annotated[str, "current date in YYYY-MM-DD format"] = None,
):
    """Cash flow statement (现金流量表) from Eastmoney F10, newest period first."""
    return _statement(ticker, "cashflow", freq, as_of_date)
