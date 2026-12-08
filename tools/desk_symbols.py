"""交易台标的清单：持仓 + 候选池 + 当日选股漏斗产出的候选。

为什么单独抽出来（2026-12-08）：`news_digest.py` / `research_digest.py` 原来只从
PORTFOLIO.md 的两节表格里取代码，而当日收盘定池刚选出的新候选还没写进
PORTFOLIO.md，于是 07:00 的消息面/研报摘要**根本没覆盖观察名单**（12-08 只有 3 只
持仓进了摘要，603317 与 601918 被漏掉）。现在统一从这里取，并把「取自哪里」
一并返回，摘要里能看出来。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_CODE_RE = re.compile(r"\b(0\d{5}|3\d{5}|6\d{5})\b")


def portfolio_symbols() -> list[tuple[str, str, str]]:
    """(代码, 名称, 来源) —— PORTFOLIO.md 的「持仓与止损止盈」「候选池」。"""
    path = ROOT / "PORTFOLIO.md"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    out: list[tuple[str, str, str]] = []
    for heading, source in (("## 持仓与止损止盈", "持仓"), ("## 候选池", "候选池")):
        try:
            start = next(i for i, ln in enumerate(lines) if ln.startswith(heading))
        except StopIteration:
            continue
        for ln in lines[start + 1:]:
            if ln.startswith("## "):
                break
            if not ln.lstrip().startswith("|"):
                continue
            cells = [c.strip().replace("**", "") for c in ln.strip().strip("|").split("|")]
            if len(cells) < 2 or "标的" in cells[0]:
                continue
            m = _CODE_RE.search(cells[1])
            if not m:
                continue
            pair = (m.group(1), cells[0], source)
            if all(p[0] != pair[0] for p in out):
                out.append(pair)
    return out


def screen_symbols(max_items: int = 12) -> list[tuple[str, str, str]]:
    """(代码, 名称, 来源) —— 最近一次收盘定池的过门槛标的与 7/8 观察名单。"""
    logs = ROOT / "data" / "logs"
    if not logs.is_dir():
        return []
    files = sorted(logs.glob("screen_today_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return []
    try:
        data = json.loads(files[0].read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    out: list[tuple[str, str, str]] = []
    for key, source in (("gate", "定池过门槛"), ("near_miss_78", "定池 7/8 观察")):
        for row in data.get(key) or []:
            code, name = str(row.get("code") or ""), str(row.get("name") or "")
            if not _CODE_RE.fullmatch(code):
                continue
            if all(p[0] != code for p in out):
                out.append((code, name, source))
            if len(out) >= max_items:
                return out
    return out


def desk_symbols(include_screen: bool = True) -> list[tuple[str, str, str]]:
    """持仓 + 候选池 + 定池名单，按代码去重，持仓优先。"""
    out = portfolio_symbols()
    if include_screen:
        for item in screen_symbols():
            if all(p[0] != item[0] for p in out):
                out.append(item)
    return out


def today() -> str:
    return datetime.now().strftime("%Y%m%d")
