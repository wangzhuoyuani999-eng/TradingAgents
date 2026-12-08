"""把收盘 K 线补进 `data/cache/<TICKER>-YFin-data.csv`（AGENTS.md §4 的每日动作）。

为什么需要：AGENTS.md 把价格缓存列为数据来源，并要求「每日收盘后补当日 K 线」，
但 `data/cache/` 里**一只票都没有**（只有回测用的 `bt_klines/`）——`watch_quotes.py`
一读就 `FileNotFoundError`，面板/脚本都拿不到历史序列。这里用腾讯前复权日线
补齐，并用腾讯收盘报价补上当日 bar（收盘后日线接口常常还停在 T-1，坑 #2）。

用法（工作目录 = 仓库根）：
    .venv/Scripts/python.exe tools/seed_price_cache.py            # 持仓 + 候选池 + 定池名单
    .venv/Scripts/python.exe tools/seed_price_cache.py 600428 601918
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import data_sources as ds  # noqa: E402
from _recheck_pool import tx_raw  # noqa: E402
from tools.desk_symbols import desk_symbols  # noqa: E402

CACHE = ROOT / "data" / "cache"
TODAY = datetime.now().strftime("%Y-%m-%d")


def build(code: str, quote: dict | None) -> pd.DataFrame | None:
    k = ds.kline_qfq(code, 900)
    if k is None or k.empty:
        return None
    df = pd.DataFrame({
        "Date": k["date"].astype(str).str.slice(0, 10),
        "Open": k["open"], "High": k["high"], "Low": k["low"],
        "Close": k["close"], "Volume": k["volume"],
    })
    if quote and str(df["Date"].iloc[-1]) < TODAY:
        df = pd.concat([df, pd.DataFrame([{
            "Date": TODAY, "Open": quote["open"], "High": quote["high"],
            "Low": quote["low"], "Close": quote["close"], "Volume": quote["vol_shou"] * 100,
        }])], ignore_index=True)
    df["Date"] = df["Date"] + " 00:00:00+08:00"
    return df


def main() -> int:
    if len(sys.argv) > 1:
        targets = [(c.strip(), c.strip(), "手动指定") for c in sys.argv[1:] if c.strip()]
    else:
        targets = desk_symbols()
    if not targets:
        print("没有标的可补（PORTFOLIO.md / 定池名单为空）", file=sys.stderr)
        return 2

    CACHE.mkdir(parents=True, exist_ok=True)
    quotes = tx_raw([c for c, _, _ in targets])
    ok = 0
    for code, name, source in targets:
        df = build(code, quotes.get(code))
        if df is None:
            print(f"  ✗ {code} {name}：日线取不到，未写入")
            continue
        path = CACHE / f"{code}-YFin-data.csv"
        df.to_csv(path, index=False, encoding="utf-8")
        ok += 1
        print(f"  ✓ {code} {name}（{source}）：{len(df)} 根，末根 {df['Date'].iloc[-1][:10]}"
              f" 收 {df['Close'].iloc[-1]:.2f} → {path.relative_to(ROOT)}")
    print(f"\n补齐 {ok}/{len(targets)} 只")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
