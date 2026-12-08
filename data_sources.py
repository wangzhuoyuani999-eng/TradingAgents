"""统一行情数据层：优先直连（新浪/腾讯），东财作为可选补充。

背景：这台机器直连 eastmoney 被阻断、只能走 127.0.0.1:7890 代理，而代理会间断挂掉。
新浪和腾讯可以直连，所以把「全市场列表 + 日线」放到新浪，东财只用于基本面（可选）。

对外接口：
    universe()            -> DataFrame(code,name,price,pct,amount,mktcap,floatcap,pe,pb)
    kline(code, n=300)    -> DataFrame(date,open,close,high,low,volume)
    quote(codes)          -> dict(code -> {px,pct,high,low})
"""

from __future__ import annotations

import sys
import time

import pandas as pd
import requests

UA = {"User-Agent": "Mozilla/5.0", "Referer": "https://finance.sina.com.cn"}
SINA_LIST = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData"
SINA_KLINE = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"
TX_QUOTE = "https://qt.gtimg.cn/q="

_session = requests.Session()
_session.trust_env = False  # 直连，避免代理挂掉时整体失效


def _get(url: str, params: dict | None = None, timeout: int = 10, tries: int = 4):
    last = None
    for i in range(tries):
        try:
            r = _session.get(url, params=params, headers=UA, timeout=timeout)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:80]
        time.sleep(0.5 * (i + 1))
    raise RuntimeError(f"请求失败 {url}: {last}")


INDEX_SYMBOLS = {
    "000001": "sh000001",   # 上证指数（注意与平安银行 000001 冲突，指数必须显式指定）
    "399001": "sz399001",   # 深证成指
    "399006": "sz399006",   # 创业板指
    "000300": "sh000300",   # 沪深300
    "000688": "sh000688",   # 科创50
}


def _sym(code: str, index: bool = False) -> str:
    code = str(code).zfill(6)
    if index and code in INDEX_SYMBOLS:
        return INDEX_SYMBOLS[code]
    return ("sh" if code[0] == "6" else "sz") + code


MIN_UNIVERSE = 4500          # 正常约 5,200 只；低于此值就是列表被截断，不是市场变小
UNIVERSE_STATS: dict = {}    # 最近一次 universe() 的分页统计，供调用方记录


def _universe_once(max_pages: int) -> tuple[pd.DataFrame, dict]:
    rows: list[dict] = []
    failed: list[int] = []
    ok_pages = 0
    empty_streak = 0
    for page in range(1, max_pages + 1):
        batch = None
        for attempt in range(3):
            try:
                r = _get(SINA_LIST, {"page": page, "num": 100, "sort": "amount", "asc": 0,
                                     "node": "hs_a", "symbol": "", "_s_r_a": "page"}, tries=2)
                batch = r.json()
                break
            except Exception:
                time.sleep(1.0 * (attempt + 1))
        if batch is None:
            # 以前这里直接 break：一页被限流就丢掉后面所有页，池子从 5,223 掉到 899
            # 还照常出结果。改成记下来、继续翻下一页。
            failed.append(page)
            empty_streak += 1
            if empty_streak >= 3:
                break
            continue
        if not batch:
            empty_streak += 1
            if empty_streak >= 2:
                break
            continue
        empty_streak = 0
        ok_pages += 1
        rows.extend(batch)
        if len(batch) < 100 and not failed:
            break
    df = pd.DataFrame(rows)
    if not df.empty:
        df = df[df["symbol"].astype(str).str.match(r"^(sh6|sz0|sz3)")]
        for col in ["trade", "changepercent", "amount", "mktcap", "nmc", "per", "pb"]:
            df[col] = pd.to_numeric(df.get(col), errors="coerce")
        df = df.rename(columns={"code": "code", "name": "name", "trade": "price",
                                "changepercent": "pct", "amount": "amount", "mktcap": "mktcap",
                                "nmc": "floatcap", "per": "pe", "pb": "pb"})
        df = df.drop_duplicates(subset=["code"]).reset_index(drop=True)
    stats = {"rows": len(df), "pages_failed": failed, "pages_ok": ok_pages}
    return df, stats


def universe(max_pages: int = 60, min_expected: int = MIN_UNIVERSE, retries: int = 3) -> pd.DataFrame:
    """全 A 股，按成交额降序（新浪分页，每页 100）。

    分页被限流时不再静默截断：失败的页会重试、跳过并记录，池子偏小就整体
    重拉。2026-12-08 收盘定池时列表从 5,223 掉到 2,283（重跑一次只剩 899），
    当时没有任何报错，漏掉的约 2,900 只票就这么消失了。
    """
    best = pd.DataFrame()
    best_stats: dict = {}
    for attempt in range(retries):
        df, stats = _universe_once(max_pages)
        if len(df) > len(best):
            best, best_stats = df, stats
        if len(df) >= min_expected:
            break
        time.sleep(2.0 * (attempt + 1))
    best_stats["attempts"] = attempt + 1
    best_stats["complete"] = len(best) >= min_expected
    UNIVERSE_STATS.clear()
    UNIVERSE_STATS.update(best_stats)
    if not best_stats["complete"]:
        print(f"[!] 全市场列表不完整：{len(best)} 只（期望 ≥{min_expected}），"
              f"失败页 {best_stats['pages_failed']}，已重试 {best_stats['attempts']} 次",
              file=sys.stderr)
    return best


def kline(code: str, n: int = 320) -> pd.DataFrame | None:
    """日线（前复权用 eastmoney 的 fqt=1；新浪这里是原始价，做均线足够）。"""
    try:
        r = _get(SINA_KLINE, {"symbol": _sym(code), "scale": 240, "ma": "no", "datalen": n})
        data = r.json()
    except Exception:
        return None
    if not data:
        return None
    df = pd.DataFrame(data)
    for col in ["open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.rename(columns={"day": "date"}).dropna()
    return df if len(df) >= 120 else None


def kline_qfq(code: str, n: int = 900) -> pd.DataFrame | None:
    """前复权日线（腾讯）。

    注意：web.ifzq.gtimg.cn 的 fqkline 接口在被高频调用后会返回 501，
    所以优先用 proxy.finance.qq.com 的同源接口，失败再退回老接口。
    """
    sym = _sym(code)
    param = f"{sym},day,2020-01-01,2030-12-31,{n},qfq"
    urls = [
        "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
        "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
    ]
    k = []
    for url in urls:
        try:
            r = _session.get(url, params={"param": param}, headers=UA, timeout=12)
            if r.status_code != 200:
                continue
            d = r.json()["data"][sym]
            k = d.get("qfqday") or d.get("day") or []
            if k:
                break
        except Exception:
            continue
    if not k:
        return None
    df = pd.DataFrame([row[:6] for row in k],
                      columns=["date", "open", "close", "high", "low", "volume"])
    for col in ["open", "close", "high", "low", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna()
    # 腾讯的 volume 单位是「手」（100 股），换算成股再乘价格得到近似成交额
    df["amount"] = df["volume"] * 100 * df["close"]
    time.sleep(0.03)
    return df if len(df) >= 120 else None


def quote(codes: list[str], index: bool = False) -> dict:
    """腾讯实时报价（盘中用）：code -> {px,pct,high,low}。index=True 时按指数映射。"""
    out = {}
    for i in range(0, len(codes), 20):
        chunk = codes[i:i + 20]
        try:
            r = _session.get(TX_QUOTE + ",".join(_sym(c, index) for c in chunk), headers=UA, timeout=8)
            r.encoding = "gbk"
        except Exception:
            continue
        for line in r.text.strip().split("\n"):
            if "=" not in line:
                continue
            f = line.split("=", 1)[1].strip().strip(";").strip('"').split("~")
            if len(f) < 35:
                continue
            try:
                cur, prev = float(f[3]), float(f[4])
                out[f[2]] = {"px": cur, "pct": (cur / prev - 1) * 100,
                             "high": float(f[33]), "low": float(f[34])}
            except Exception:
                continue
    return out
