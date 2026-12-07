"""Export fetched daily bars for readers outside the analysis runner.

The daily workflow can fetch quotes without an LLM key. This report preserves
those facts so a connected ChatGPT task can analyze them later.
"""

from __future__ import annotations

import argparse
from contextlib import closing
import math
import os
from pathlib import Path
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo


def _number(value: object, places: int = 2) -> str:
    if value is None:
        return "—"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    return f"{number:,.{places}f}" if math.isfinite(number) else "—"


def _percent(value: object) -> str:
    text = _number(value)
    return "—" if text == "—" else f"{text}%"


def _ratio(current: object, previous: list[object]) -> str:
    try:
        latest = float(current)
        values = [float(value) for value in previous if value is not None]
    except (TypeError, ValueError):
        return "—"
    if len(values) != 5 or not all(math.isfinite(value) and value > 0 for value in values):
        return "—"
    return _number(latest / (sum(values) / len(values)))


def _return_20(bars: list[sqlite3.Row]) -> str:
    if len(bars) < 21:
        return "—"
    try:
        latest = float(bars[0]["close"])
        previous = float(bars[20]["close"])
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(latest) or not math.isfinite(previous) or previous <= 0:
        return "—"
    return _percent((latest / previous - 1) * 100)


def export(database: Path, stocks: str) -> Path | None:
    if not database.is_file():
        print(f"No daily-bar database found at {database}; snapshot skipped.")
        return None

    with closing(sqlite3.connect(database)) as connection:
        connection.row_factory = sqlite3.Row
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if "stock_daily" not in tables:
            print("No stock_daily table found; snapshot skipped.")
            return None
        codes = [
            row[0]
            for row in connection.execute(
                "SELECT DISTINCT code FROM stock_daily WHERE code IS NOT NULL ORDER BY code"
            )
        ]
        if not codes:
            print("No daily bars found; snapshot skipped.")
            return None
        bars_by_code = {
            code: connection.execute(
                """SELECT date, open, high, low, close, volume, amount,
                          pct_chg, ma5, ma10, ma20, volume_ratio, data_source
                   FROM stock_daily
                   WHERE code = ?
                   ORDER BY date DESC
                   LIMIT 21""",
                (code,),
            ).fetchall()
            for code in codes
        }

    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    lines = [
        f"# 个股行情事实包 · {now:%Y-%m-%d}",
        "",
        f"- 生成时间：{now:%Y-%m-%d %H:%M}（北京时间）",
        f"- 来源：本次 GitHub Actions 运行中的 `stock_daily` 日线数据库",
        f"- 有行情记录的代码：{len(codes)} 个",
        "- 这是行情数据，不含 AI 个股结论；每只股票以其“最新交易日”为准。",
        "- 不同市场的收盘时间不同。报告生成日不等于每只股票的行情日期。",
        "- 当日涨跌幅和均线来自数据库；近 20 日涨跌及近 5 日成交量比由日线计算。",
        "",
    ]
    requested = [code.strip() for code in stocks.split(",") if code.strip()]
    if requested:
        lines.extend([f"- 请求分析的代码：{', '.join(requested)}", ""])

    lines.extend([
        "## 行情总览",
        "",
        "| 代码 | 最新交易日 | 收盘 | 当日涨跌 | MA5 | MA20 | 近20日涨跌 | 近5日量比 | 数据源 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ])
    for code, bars in bars_by_code.items():
        latest = bars[0]
        volume_ratio = _ratio(latest["volume"], [bar["volume"] for bar in bars[1:6]])
        lines.append(
            f"| {code} | {latest['date']} | {_number(latest['close'])} "
            f"| {_percent(latest['pct_chg'])} | {_number(latest['ma5'])} "
            f"| {_number(latest['ma20'])} | {_return_20(bars)} "
            f"| {volume_ratio} | {latest['data_source'] or '—'} |"
        )

    if requested:
        found = {code.upper() for code in codes}
        absent = [code for code in requested if code.upper() not in found]
        if absent:
            lines.extend([
                "",
                "数据库中未找到以下请求代码的同名行情记录（可能是抓取失败或代码被规范化）：",
                ", ".join(absent),
            ])

    lines.extend(["", "## 每只代码最近 10 条日线", ""])
    for code, bars in bars_by_code.items():
        latest = bars[0]
        highs = [float(bar["high"]) for bar in bars[:20] if bar["high"] is not None]
        lows = [float(bar["low"]) for bar in bars[:20] if bar["low"] is not None]
        lines.extend([
            f"### {code}",
            "",
            f"- 最新交易日：{latest['date']}；数据源：{latest['data_source'] or '—'}",
            f"- 最近 20 条日线最高价：{_number(max(highs) if highs else None)}；"
            f"最低价：{_number(min(lows) if lows else None)}",
            f"- MA5 / MA10 / MA20：{_number(latest['ma5'])} / "
            f"{_number(latest['ma10'])} / {_number(latest['ma20'])}",
            "",
            "| 日期 | 开 | 高 | 低 | 收 | 涨跌幅 | 成交量 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for bar in bars[:10]:
            lines.append(
                f"| {bar['date']} | {_number(bar['open'])} | {_number(bar['high'])} "
                f"| {_number(bar['low'])} | {_number(bar['close'])} "
                f"| {_percent(bar['pct_chg'])} | {_number(bar['volume'], 0)} |"
            )
        lines.append("")

    output = Path("reports") / f"stock_snapshot_{now:%Y%m%d}.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines), encoding="utf-8")
    print(f"Daily-bar snapshot saved to {output} ({len(codes)} codes).")
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="Export daily bars for an external reader")
    parser.add_argument("--stocks", default="", help="Original comma-separated stock list")
    args = parser.parse_args()
    export(Path(os.getenv("DATABASE_PATH", "./data/stock_analysis.db")), args.stocks)


if __name__ == "__main__":
    main()

