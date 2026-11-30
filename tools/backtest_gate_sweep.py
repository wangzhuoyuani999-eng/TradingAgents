"""基本面门槛敏感性扫描：净利同比 / 营收同比 各档到底伤不伤收益？

问题来源（2026-11-30）：候选池常年只有 2–3 只，几乎全被「净利 ≥+20% 且 营收 ≥+10%」砍掉。
需要回答：这道门槛是"过滤噪音"还是"过滤机会"？拆开看：
  - 两个条件各自的作用；
  - 门槛从 0/0 → 10/5 → 20/10 → 30/15 的单调性。

复用 `tools/backtest_v4.py` 的框架（固定股票池 + 逐日盯市 + 真实费用滑点），
只替换「基本面闸门」这一段，其余（趋势 8/8、20 日持有、破 MA20 离场、3 只上限）完全一致。

用法：
    .venv/Scripts/python.exe tools/backtest_gate_sweep.py
    .venv/Scripts/python.exe tools/backtest_gate_sweep.py --timing ma20   # 只跑当前规则
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import backtest_fund as bf  # noqa: E402
import backtest_v4 as b4  # noqa: E402

# (标签, 净利下限, 营收下限)  None = 不限
GATES = [
    ("无门槛", None, None),
    ("0/0 只要有数据", 0.0, 0.0),
    ("净利≥20 仅", 20.0, None),
    ("营收≥10 仅", None, 10.0),
    ("10/5", 10.0, 5.0),
    ("15/8", 15.0, 8.0),
    ("20/10（现行）", 20.0, 10.0),
    ("30/15", 30.0, 15.0),
    ("营收≥10 且 净利≥0", 0.0, 10.0),
    ("营收≥10 且 净利≥-10", -10.0, 10.0),
    ("营收≥10 且 净利≥10", 10.0, 10.0),
]


def build_gate(books: dict, min_net, min_rev) -> dict[str, set[str]] | None:
    if min_net is None and min_rev is None:
        return None
    gate: dict[str, set[str]] = {}
    for code, df in books.items():
        hist = bf.fetch_history(code)
        ok: set[str] = set()
        if hist:
            for d in df["date"].tolist():
                usable = [h for h in hist if bf.available_on(h["report_date"]) <= d]
                if not usable:
                    continue
                latest = max(usable, key=lambda h: h["report_date"])
                net, rev = latest.get("yoy_net"), latest.get("yoy_rev")
                if net is None or rev is None:
                    if min_net is None or min_rev is None:
                        # 单条件时：缺的那个不参与判断
                        val = net if min_net is not None else rev
                        need = min_net if min_net is not None else min_rev
                        if val is not None and float(val) >= float(need):
                            ok.add(d)
                    continue
                ok_net = min_net is None or float(net) >= float(min_net)
                ok_rev = min_rev is None or float(rev) >= float(min_rev)
                if ok_net and ok_rev:
                    ok.add(d)
        gate[code] = ok
    return gate


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    ap = argparse.ArgumentParser(description="基本面门槛敏感性扫描")
    ap.add_argument("--symbols", type=int, default=150)
    ap.add_argument("--timing", choices=["ma20", "ma200", "none"], default="ma20")
    ap.add_argument("--out", default="data/logs/backtest_gate_sweep.json")
    args = ap.parse_args()

    t0 = time.time()
    pool = b4.load_pool(args.symbols, False)
    books: dict = {}
    for item in pool:
        df = b4.load_kline(item["code"])
        if df is None:
            continue
        df = b4.with_signals(df)
        df["name"] = item["name"]
        books[item["code"]] = df
    print(f"标的 {len(books)} 只，交易日 {len({d for df in books.values() for d in df['date']})} 个")
    reg200 = b4.index_regime(200)
    reg20 = b4.index_regime(20)
    timing = False if args.timing == "none" else args.timing

    gates = {}
    print("预计算各档门槛…")
    for label, net, rev in GATES:
        gates[label] = build_gate(books, net, rev)
        n = sum(1 for v in (gates[label] or {}).values() if v)
        print(f"  {label:16s} 可买标的数 {n}/{len(books)}")

    rows = []
    print(f"\n择时口径：{args.timing}")
    for label, _net, _rev in GATES:
        st = b4.run_variant(books, reg200, reg20, gates[label], timing, 100_000.0)
        rows.append({"gate": label, **{k: v for k, v in st.items() if k not in ("equity", "trades_detail")}})
        print(f"  {label:16s} 成交 {st['trades']:3d}  胜率 {st['win_rate']*100:5.1f}%  "
              f"均值 {st['avg']*100:+.2f}%  PF {st['pf']:5.2f}  "
              f"总收益 {st['total_return']*100:+7.1f}%  年化 {st['cagr']*100:+6.1f}%  "
              f"回撤 {st['mdd']*100:6.1f}%  夏普 {st['sharpe']:.2f}")

    out = {"generated_at": datetime.now().isoformat(), "pool": len(books),
           "timing": args.timing, "period": [min(d for df in books.values() for d in df["date"]),
                                              max(d for df in books.values() for d in df["date"])],
           "rows": rows}
    path = ROOT / args.out
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n用时 {time.time() - t0:.0f}s，写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
