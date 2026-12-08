"""Eastmoney HTTP client for A-share prices, fundamentals, flows and news.

Yahoo Finance is the pipeline's default vendor, but it is unreachable or
rate-limited from this network and carries thin coverage for mainland listings
(news returns zero articles, ``.info`` 404s). Eastmoney's public quote/F10/news
endpoints answer reliably for ``.SS`` / ``.SZ`` symbols, so this vendor supplies
the same tool surface for A-shares and lets the router fall back to Yahoo for
everything else.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

import requests

from tradingagents.dataflows.errors import NoMarketDataError, VendorUnavailableError

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Referer": "https://quote.eastmoney.com/",
}

_MARKET = {"SS": "1", "SH": "1", "SZ": "0", "BJ": "0"}

QUOTE_URL = "https://push2.eastmoney.com/api/qt/stock/get"
KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
FLOW_URL = "https://push2his.eastmoney.com/api/qt/stock/fflow/daykline/get"
F10_URL = "https://datacenter.eastmoney.com/securities/api/data/v1/get"
SEARCH_URL = "https://search-api-web.eastmoney.com/search/jsonp"
NOTICE_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"
FAST_NEWS_URL = "https://np-weblist.eastmoney.com/comm/web/getFastNewsList"


def _infer_market(code: str) -> str:
    """Exchange key for a bare 6-digit A-share code (no ``.SS``/``.SZ`` suffix)."""
    if code.startswith("6"):
        return "SS"
    if code.startswith(("0", "3")):
        return "SZ"
    if code.startswith(("4", "8")):
        return "BJ"
    raise ValueError(f"cannot infer exchange for A-share code {code!r}")


def is_cn_symbol(symbol: str) -> bool:
    """Whether ``symbol`` is a Shanghai/Shenzhen/Beijing listing.

    A bare 6-digit code counts. The desk's prompts, PORTFOLIO tables and
    ``diligence.py --tickers`` all speak that form, and demanding the suffix made
    every Eastmoney call fall through to Yahoo (2026-11-30: five diligence runs
    reported "no usable rows" for 600885 purely because it had no ``.SS``).
    """
    code, _, market = symbol.strip().upper().partition(".")
    if len(code) != 6 or not code.isdigit():
        return False
    if not market:  # bare code — infer the exchange from the prefix
        return code[0] in {"6", "0", "3", "4", "8"}
    return market in _MARKET


def to_secid(symbol: str) -> str:
    code, _, market = symbol.strip().upper().partition(".")
    return f"{_MARKET[market]}.{code}" if market else f"{_MARKET[_infer_market(code)]}.{code}"


def bare_code(symbol: str) -> str:
    return symbol.strip().upper().partition(".")[0]


def secucode(symbol: str) -> str:
    """Eastmoney's datacenter id, e.g. 600036.SH (Yahoo writes .SS)."""
    code, _, market = symbol.strip().upper().partition(".")
    market = market or _infer_market(code)
    return f"{code}.{'SH' if market in ('SS', 'SH') else 'SZ'}"


# Eastmoney serves the same paths from several hosts. The alternates are used
# only after the primary host has been retried and failed, so a throttled or
# unreachable edge node no longer turns into "this symbol has no data" for the
# analysts (2026-12-08: every statement call for 600428/002003/601918 came back
# NO_DATA_AVAILABLE purely because one host refused the connection).
_HOST_ALTERNATES = {
    "push2.eastmoney.com": ("push2.eastmoney.com", "82.push2.eastmoney.com"),
    "push2his.eastmoney.com": ("push2his.eastmoney.com", "82.push2his.eastmoney.com"),
    "datacenter.eastmoney.com": ("datacenter.eastmoney.com", "datacenter-web.eastmoney.com"),
    "np-anotice-stock.eastmoney.com": ("np-anotice-stock.eastmoney.com",),
    "np-weblist.eastmoney.com": ("np-weblist.eastmoney.com",),
    "search-api-web.eastmoney.com": ("search-api-web.eastmoney.com",),
}

_RETRIES = 3
_MIN_INTERVAL = 0.35  # seconds between Eastmoney calls; bursts get the connection dropped

_session = requests.Session()
_session.headers.update(_HEADERS)
_last_call = 0.0


def _hosts(url: str) -> tuple[str, ...]:
    host = url.split("://", 1)[-1].split("/", 1)[0]
    return _HOST_ALTERNATES.get(host, (host,))


def _throttle() -> None:
    global _last_call
    wait = _MIN_INTERVAL - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.monotonic()


def _get(url: str, params: dict, timeout: int = 15) -> requests.Response:
    """GET with throttling, retries and host fallback; every failure is an outage.

    A single refused connection or 5xx used to end the call, which the router
    then reported to the analyst as missing data for the symbol. Retrying (and
    trying the alternate host) keeps a transient network fault from being read
    as "this company has no filings". Calls are spaced out because Eastmoney
    drops the connection outright (``RemoteDisconnected``) when a burst arrives.
    """
    last: Exception | None = None
    for host in _hosts(url):
        target = url.replace(url.split("://", 1)[-1].split("/", 1)[0], host, 1)
        for attempt in range(_RETRIES):
            _throttle()
            try:
                resp = _session.get(target, params=params, timeout=timeout)
                resp.raise_for_status()
                return resp
            except requests.RequestException as exc:  # network, DNS, proxy, status
                last = exc
                if attempt < _RETRIES - 1:
                    time.sleep(1.0 * (attempt + 1))
    raise VendorUnavailableError(f"Eastmoney request failed for {url}: {last}") from last


def _json(resp: requests.Response) -> dict:
    try:
        return resp.json()
    except ValueError as exc:
        raise VendorUnavailableError(f"Eastmoney returned non-JSON: {resp.text[:120]}") from exc


def quote(symbol: str, fields: str | None = None) -> dict:
    """Live (or last-session) quote snapshot.

    ``push2.eastmoney.com`` (the live-quote edge) is the flakiest Eastmoney host
    and is regularly unreachable from this network — that single failure used to
    take down ``get_fundamentals`` entirely, so every diligence run reported
    "Eastmoney 连接中断 / 数据不可用" while the F10 and history hosts were
    answering fine. When the live edge is down the snapshot is rebuilt from the
    last historical bar plus the latest filed report and flagged ``_derived``.
    """
    fields = fields or (
        "f43,f44,f45,f46,f47,f48,f57,f58,f60,f116,f117,f162,f167,f168,f169,f170"
    )
    try:
        data = _json(_get(QUOTE_URL, {"secid": to_secid(symbol), "fields": fields})).get("data")
    except VendorUnavailableError:
        data = None
    if data:
        return data
    return _quote_from_history(symbol)


def _quote_from_history(symbol: str) -> dict:
    """Last-bar quote rebuilt from push2his + the latest F10 report."""
    from datetime import timedelta

    end = datetime.now()
    beg = end - timedelta(days=30)
    rows = kline(symbol, beg.strftime("%Y%m%d"), end.strftime("%Y%m%d"))
    if not rows:
        raise VendorUnavailableError(
            f"Eastmoney live quote is down and no recent bars for {symbol}"
        )
    last = rows[-1]
    prev = rows[-2]["close"] if len(rows) > 1 else last["close"]
    price = last["close"]

    name, bps, eps, equity = symbol, None, None, None
    try:
        report = (f10_reports(symbol, 1) or [{}])[0]
        name = report.get("SECURITY_NAME_ABBR") or symbol
        bps = report.get("BPS")
        eps = report.get("EPSJB")
        equity = report.get("TOTAL_PARENT_EQUITY")
    except Exception:  # noqa: BLE001 — the price snapshot matters more than the name
        pass

    shares = (equity / bps) if equity and bps else None
    return {
        "f43": price * 100,
        "f57": bare_code(symbol),
        "f58": name,
        "f60": prev * 100,
        "f116": price * shares if shares else None,
        "f117": None,
        "f162": (price / eps * 100) if eps else None,
        "f167": (price / bps * 100) if bps else None,
        "f168": None,
        "_derived": True,
        "_asof": last["date"],
        "_source": "push2his last bar + latest F10 report (live quote edge unreachable)",
    }


def company_name(symbol: str) -> str:
    return quote(symbol, "f58").get("f58") or symbol


def kline(
    symbol: str,
    beg: str = "20200101",
    end: str = "20991231",
    adjust: int = 1,
) -> list[dict]:
    """Daily bars, forward-adjusted (``adjust=1``) to match yfinance auto_adjust.

    A throttled Eastmoney call answers HTTP 200 with ``data: null`` instead of an
    error, which used to be read as "this range has no bars" — a
    ``NoMarketDataError`` — and the analyst then reported the *symbol* as
    uncovered or miscoded (2026-11-30: "600885 可能未被覆盖、代码映射不正确").
    An empty payload is a vendor problem, so it is retried; if the history host
    stays down the bars come from Tencent's forward-adjusted feed instead of
    disappearing, and every row carries a ``source`` field saying which one.
    Only a well-formed answer with zero bars is a genuine "no data for this
    range" (returns ``[]``).
    """
    params = {
        "secid": to_secid(symbol),
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57",
        "klt": "101",
        "fqt": str(adjust),
        "beg": beg,
        "end": end,
    }

    rows: list[dict] = []
    eastmoney_down = False
    try:
        payload: dict = {}
        for attempt in range(3):
            payload = _json(_get(KLINE_URL, params))
            if isinstance(payload.get("data"), dict):
                break
            time.sleep(0.6 * (attempt + 1))  # 东财空 payload 多为瞬时限流
        else:
            raise VendorUnavailableError(
                f"Eastmoney returned no kline payload for {symbol} ({beg}-{end}) "
                "after 3 attempts; treat as a vendor outage, not a missing symbol"
            )

        data = payload.get("data") or {}
        for line in data.get("klines") or []:
            p = line.split(",")
            rows.append(
                {
                    "date": p[0],
                    "open": float(p[1]),
                    "close": float(p[2]),
                    "high": float(p[3]),
                    "low": float(p[4]),
                    "volume": int(float(p[5]) * 100),  # 手 -> 股
                    "amount": float(p[6]),
                    "source": "eastmoney",
                }
            )
    except VendorUnavailableError:
        eastmoney_down = True

    # Only an outage falls back. A well-formed answer with zero bars is a real
    # "nothing in this range" and must not be papered over with another vendor.
    if eastmoney_down and not rows:
        rows = _kline_tencent(symbol, beg, end)
    return rows


def _kline_tencent(symbol: str, beg: str, end: str) -> list[dict]:
    """Forward-adjusted daily bars from Tencent — the desk's other A-share feed.

    Used only when Eastmoney's history host is down, so a vendor outage stops
    erasing the price series the analysts need to say anything about levels.
    """
    code = bare_code(symbol)
    sym = ("sh" if code.startswith(("6", "9")) else "sz") + code
    beg_dash = f"{beg[:4]}-{beg[4:6]}-{beg[6:8]}" if len(beg) == 8 else beg
    end_dash = f"{end[:4]}-{end[4:6]}-{end[6:8]}" if len(end) == 8 else end
    param = f"{sym},day,{beg_dash},{end_dash},900,qfq"
    last: Exception | None = None
    for url in (
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
    ):
        try:
            resp = requests.get(url, params={"param": param}, headers=_HEADERS, timeout=12)
            if resp.status_code != 200:
                last = RuntimeError(f"HTTP {resp.status_code}")
                continue
            data = resp.json()["data"][sym]
            bars = data.get("qfqday") or data.get("day") or []
            rows = []
            for p in bars:
                volume_shou = float(p[5])
                close = float(p[2])
                rows.append(
                    {
                        "date": p[0],
                        "open": float(p[1]),
                        "close": close,
                        "high": float(p[3]),
                        "low": float(p[4]),
                        "volume": int(volume_shou * 100),  # 手 -> 股
                        "amount": volume_shou * 100 * close,
                        "source": "tencent",
                    }
                )
            if rows:
                return rows
        except Exception as exc:  # noqa: BLE001 — try the next host
            last = exc
            continue
    raise VendorUnavailableError(
        f"neither Eastmoney nor Tencent could serve daily bars for {symbol} ({beg}-{end}): {last}"
    )


def f10_reports(symbol: str, size: int = 8) -> list[dict]:
    """Main financial indicators, newest report first.

    An empty payload for a valid A-share code is throttling, not "this company
    never filed": it is retried, and only then reported as a vendor outage so
    the analyst does not read it as a missing symbol.
    """
    params = {
        "reportName": "RPT_F10_FINANCE_MAINFINADATA",
        "columns": "ALL",
        "filter": f'(SECUCODE="{secucode(symbol)}")',
        "pageNumber": 1,
        "pageSize": size,
        "sortTypes": -1,
        "sortColumns": "REPORT_DATE",
    }
    rows: list[dict] = []
    for attempt in range(3):
        payload = _json(_get(F10_URL, params))
        rows = (payload.get("result") or {}).get("data") or []
        if rows:
            break
        time.sleep(0.6 * (attempt + 1))
    else:
        raise VendorUnavailableError(
            f"Eastmoney returned no F10 payload for {symbol} after 3 attempts; "
            "treat as a vendor outage, not a missing symbol"
        )
    return rows


def money_flow(symbol: str, days: int = 10) -> list[dict]:
    """Daily main-capital flow (主力 = 超大单 + 大单), oldest first."""
    payload = _json(
        _get(
            FLOW_URL,
            {
                "lmt": "0",
                "klt": "101",
                "secid": to_secid(symbol),
                "fields1": "f1,f2,f3,f7",
                "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f62,f63",
            },
        )
    )
    data = payload.get("data") or {}
    rows = []
    for line in data.get("klines") or []:
        p = line.split(",")
        rows.append(
            {
                "date": p[0],
                "main_net": float(p[1]),        # 主力净流入 (元)
                "small_net": float(p[2]),
                "mid_net": float(p[3]),
                "large_net": float(p[4]),
                "xlarge_net": float(p[5]),
                "main_pct": float(p[6]),        # 主力净占比 %
                "close": float(p[11]),
                "change_pct": float(p[12]),
            }
        )
    return rows[-days:]


def _strip_jsonp(text: str) -> dict:
    match = re.search(r"\((.*)\)\s*$", text, re.S)
    raw = match.group(1) if match else text
    return json.loads(raw)


def search_news(keyword: str, size: int = 20) -> list[dict]:
    """Eastmoney article search, newest first."""
    payload = {
        "uid": "",
        "keyword": keyword,
        "type": ["cmsArticleWebOld"],
        "client": "web",
        "clientType": "web",
        "clientVersion": "curr",
        "param": {
            "cmsArticleWebOld": {
                "searchScope": "default",
                "sort": "time",
                "pageIndex": 1,
                "pageSize": size,
                "preTag": "",
                "postTag": "",
            }
        },
    }
    resp = _get(SEARCH_URL, {"cb": "x", "param": json.dumps(payload, ensure_ascii=False)})
    data = _strip_jsonp(resp.text)
    return (data.get("result") or {}).get("cmsArticleWebOld") or []


def announcements(symbol: str, size: int = 20) -> list[dict]:
    """Company filings (公告), newest first."""
    payload = _json(
        _get(
            NOTICE_URL,
            {
                "sr": -1,
                "page_size": size,
                "page_index": 1,
                "ann_type": "A",
                "client_source": "web",
                "stock_list": bare_code(symbol),
            },
        )
    )
    return ((payload.get("data") or {}).get("list")) or []


def fast_news(size: int = 30) -> list[dict]:
    """Market-wide 7x24 newswire."""
    payload = _json(
        _get(
            FAST_NEWS_URL,
            {
                "client": "web",
                "biz": "web_724",
                "fastColumn": "102",
                "sortEnd": "",
                "pageSize": str(size),
                "req_trace": "1",
            },
        )
    )
    return ((payload.get("data") or {}).get("fastNewsList")) or []


def today_local() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
