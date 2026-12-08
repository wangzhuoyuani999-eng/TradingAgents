"""今天（收盘后）的选股漏斗：给每只票补一根当日 bar 再算趋势/RS/基本面。

背景：screen_v3.py 的 kline() 只在盘中补当日 bar，15:10 跑拿到的是 T-1，
用它定池等于拿昨天的收盘价定今天的池。这里复用 screen_v3 的漏斗逻辑，
但把当日 bar 用腾讯收盘价/量/额补上，再复算。

输出：data/logs/screen_today_<YYYYMMDD>.json（含漏斗各层 + 7/8+ 全名单）
"""
from __future__ import annotations

import json
import time
from datetime import datetime

import numpy as np
import pandas as pd

import data_sources as ds
import screen_v3 as sv
from _recheck_pool import tx_raw

TODAY = datetime.now().strftime("%Y-%m-%d")
SCAN_LIMIT = 800   # v1.5：K 线扫描范围 400 → 800


def kline_today(code: str, q: dict) -> pd.DataFrame | None:
    k = ds.kline_qfq(code, 320)
    if k is None:
        return None
    k = k.copy()
    info = q.get(code)
    if info and str(k["date"].iloc[-1])[:10] < TODAY:
        vol = info["vol_shou"]
        amt = info["amount_wan"] * 1e4 if info["amount_wan"] else vol * 100 * info["close"]
        k = pd.concat([k, pd.DataFrame([{
            "date": TODAY, "open": info["open"], "close": info["close"],
            "high": info["high"], "low": info["low"],
            "volume": vol, "amount": amt,
        }])], ignore_index=True)
    if "amount" not in k.columns:
        k["amount"] = k["volume"] * k["close"]
    return k[["date", "open", "close", "high", "low", "volume", "amount"]].reset_index(drop=True)


def main() -> None:
    t0 = time.time()
    uni = sv.fetch_universe()
    uni_stats = dict(getattr(ds, "UNIVERSE_STATS", {}) or {})
    print(f"全市场 {len(uni)}（完整={uni_stats.get('complete')}，失败页 {uni_stats.get('pages_failed')}）")
    if not uni_stats.get("complete", len(uni) >= 4500):
        print("⚠️ 全市场列表不完整：本次结果会漏选，不要据此定池！", flush=True)
    s0 = sv.stage0(uni)
    print(f"生存过滤后 {len(s0)}")
    cand = s0.sort_values("amount", ascending=False).head(SCAN_LIMIT)   # v1.5：扫描前 800
    print("批量取收盘报价…")
    q = tx_raw([str(c).zfill(6) for c in cand["code"]])
    print(f"  拿到 {len(q)}/{len(cand)} 只报价")

    recs = []
    for i, row in enumerate(cand.itertuples(), 1):
        k = kline_today(str(row.code).zfill(6), q)
        if k is None:
            continue
        t = sv.trend_score(k)
        if t is None or t["amt20"] < sv.AMOUNT_MIN:
            continue
        info = q.get(str(row.code).zfill(6))
        recs.append({
            "code": str(row.code).zfill(6), "name": row.name,
            "close": round(float(k["close"].iloc[-1]), 2),
            "pct": round((info["close"] / info["prev"] - 1) * 100, 2) if info else None,
            "pe_ttm": float(row.pe) if pd.notna(row.pe) else None,
            "pb": float(row.pb) if pd.notna(row.pb) else None,
            "mktcap_yi": round(float(row.mktcap) / 1e8, 1) if pd.notna(row.mktcap) else None,
            **{k2: t[k2] for k2 in ["trend_score", "ret120", "ma20", "ma50", "ma200",
                                    "low52", "high52", "last", "vol20", "amt20", "high60", "low20"]},
            "checks": t["checks"],
        })
        if i % 50 == 0:
            print(f"  …{i}/{SCAN_LIMIT}  {time.time()-t0:.0f}s")

    df = pd.DataFrame(recs)
    df["rs_pct"] = df["ret120"].rank(pct=True)
    df["rs_score"] = (df["rs_pct"] * 20).round(1)
    df["score"] = df["trend_score"] + df["rs_score"]
    full8_count = int((df["trend_score"] >= 32).sum())
    passed = df[df["trend_score"] >= 28].copy().sort_values("score", ascending=False)
    print(f"趋势 8/8 {full8_count} 只；7/8+ {len(passed)} 只")

    # v1.5.3：不再设取数上限 —— 7/8+ 池里每一只都查基本面，杜绝「未查询被当成无数据」
    full8 = passed[passed["trend_score"] == 32]
    rest = passed[passed["trend_score"] < 32]
    fetch_list = pd.concat([full8, rest])
    print(f"拉基本面（{len(fetch_list)} 只 = 8/8 {len(full8)} + 7/8 {len(rest)}，全量）…")
    fetched_ok = 0
    for row in fetch_list.itertuples():
        g = sv.f10_growth(row.code)
        if g:
            fetched_ok += 1
        for k2, v in [("yoy_net", g.get("yoy_net")), ("kcfj_yoy", g.get("kcfj_yoy")),
                      ("kcfj_qoq", g.get("kcfj_qoq")), ("yoy_rev", g.get("yoy_rev")),
                      ("roe", g.get("roe")), ("gross", g.get("gross"))]:
            passed.loc[passed["code"] == row.code, k2] = v
    for col in ["yoy_net", "kcfj_yoy", "kcfj_qoq", "yoy_rev", "roe", "gross"]:
        passed[col] = pd.to_numeric(passed.get(col), errors="coerce")

    # v1.5：扣非净利同比优先（缺失回退归母）；单季扣非环比断崖（<-50%）剔除
    passed["gate_net"] = passed["kcfj_yoy"].fillna(passed["yoy_net"])
    has = passed["gate_net"].notna()
    cliff = passed["kcfj_qoq"] < -50
    ok = has & (passed["gate_net"] >= 10) & (passed["yoy_rev"] >= 10) & (~cliff)
    gate = passed[ok].copy()
    missing = passed[~has]
    print(f"基本面硬门槛后 {len(gate)}/{len(passed)}（扣非≥10% + 营收≥10% + 环比不断崖；"
          f"取数失败 {len(missing)} 只、环比断崖 {int(cliff.sum())} 只）")
    if len(missing):
        print("  ⚠️ 取数失败的标的（接口问题，不是「没有财务数据」）：",
              ", ".join(f"{r.code} {r.name}" for r in missing.itertuples()), flush=True)

    out = {
        "as_of": TODAY,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "universe_complete": bool(uni_stats.get("complete", len(uni) >= 4500)),
        "universe_stats": uni_stats,
        "funnel": {
            "universe": len(uni), "stage0": len(s0), "kline_scan": SCAN_LIMIT,
            "trend_full8": full8_count, "trend_7of8_plus": len(passed),
            "fundamental_gate": len(gate), "no_fundamental_data": len(missing),
            "fundamental_fetched_ok": fetched_ok,
        },
        "gate": [],
        "near_miss_78": [],
    }
    for r in gate.itertuples():
        out["gate"].append({
            "code": r.code, "name": r.name, "close": r.close, "pct": r.pct,
            "trend_score": r.trend_score, "rs_score": r.rs_score,
            "ma20": round(float(r.ma20), 2), "ma50": round(float(r.ma50), 2),
            "ma200": round(float(r.ma200), 2),
            "px_vs_ma20": round((r.close / r.ma20 - 1) * 100, 2),
            "breakout_high60": round(float(r.high60), 2),
            "yoy_net": None if pd.isna(r.yoy_net) else round(float(r.yoy_net), 2),
            "kcfj_yoy": None if pd.isna(r.kcfj_yoy) else round(float(r.kcfj_yoy), 2),
            "kcfj_qoq": None if pd.isna(r.kcfj_qoq) else round(float(r.kcfj_qoq), 2),
            "yoy_rev": None if pd.isna(r.yoy_rev) else round(float(r.yoy_rev), 2),
            "roe": None if pd.isna(r.roe) else round(float(r.roe), 2),
            "gross": None if pd.isna(r.gross) else round(float(r.gross), 2),
            "amt20_yi": round(float(r.amt20) / 1e8, 2),
            "checks": r.checks,
        })
    for r in passed.itertuples():
        out["near_miss_78"].append({
            "code": r.code, "name": r.name, "close": r.close, "pct": r.pct,
            "trend_score": r.trend_score,
            "px_vs_ma20": round((r.close / r.ma20 - 1) * 100, 2),
            "ma20": round(float(r.ma20), 2),
            "yoy_net": None if pd.isna(r.yoy_net) else round(float(r.yoy_net), 2),
            "kcfj_yoy": None if pd.isna(getattr(r, "kcfj_yoy", None)) else round(float(r.kcfj_yoy), 2),
            "kcfj_qoq": None if pd.isna(getattr(r, "kcfj_qoq", None)) else round(float(r.kcfj_qoq), 2),
            "gate_net": None if pd.isna(getattr(r, "gate_net", None)) else round(float(r.gate_net), 2),
            "yoy_rev": None if pd.isna(r.yoy_rev) else round(float(r.yoy_rev), 2),
            "failed_checks": [k2 for k2, v in r.checks.items() if not v],
        })

    path = f"data/logs/screen_today_{datetime.now():%Y%m%d}.json"
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1, default=str)
    print(f"\n用时 {time.time()-t0:.0f}s → {path}")

    if out["gate"]:
        g = pd.DataFrame(out["gate"])
        print(g[["code", "name", "close", "pct", "trend_score", "ma20", "px_vs_ma20",
                 "yoy_net", "yoy_rev", "roe"]].to_string(index=False))
    else:
        print("基本面门槛 0 只过。")


if __name__ == "__main__":
    main()
