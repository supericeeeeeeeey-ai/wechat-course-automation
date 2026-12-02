from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
THREAD_ID = os.environ.get("CODEX_THREAD_ID") or os.environ.get("CODEX_SESSION_ID") or ""
SCRIPT_DIR = Path(__file__).resolve().parent
STATE_PATH = SCRIPT_DIR / "logs" / "token_meter_state.json"
HISTORY_PATH = SCRIPT_DIR / "logs" / "token_costs.jsonl"
FX_CNY_PER_USD = 6.665393
PEAK_PRICES = {
    "cache_hit": 0.006,
    "cache_miss": 0.30,
    "output": 1.20,
}
PRICING_DATE = "2026-11-03"


def find_session() -> Path:
    candidates = list((CODEX_HOME / "sessions").glob("**/rollout-*.jsonl"))
    if THREAD_ID:
        matching = [path for path in candidates if THREAD_ID in path.name]
        if matching:
            return max(matching, key=lambda path: path.stat().st_mtime)
    if not candidates:
        raise RuntimeError("未找到 Codex 会话日志")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def latest_usage(path: Path) -> dict:
    latest = None
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("type") != "token_usage_record":
                continue
            payload = row.get("payload") or {}
            usage = payload.get("thread_token_usage") or payload.get("usage")
            if usage:
                latest = {
                    "timestamp": row.get("timestamp", ""),
                    "ordinal": row.get("ordinal", 0),
                    "usage": normalize_usage(usage),
                }
    if latest is None:
        raise RuntimeError("会话中还没有 token 用量记录")
    return latest


def normalize_usage(usage: dict) -> dict:
    input_tokens = int(usage.get("input_tokens", 0))
    cache_hit = int(usage.get("cached_input_tokens", 0))
    return {
        "input_tokens": input_tokens,
        "cache_hit_tokens": cache_hit,
        "cache_miss_tokens": max(0, input_tokens - cache_hit),
        "output_tokens": int(usage.get("output_tokens", 0)),
        "reasoning_output_tokens": int(usage.get("reasoning_output_tokens", 0)),
        "total_tokens": int(usage.get("total_tokens", input_tokens + int(usage.get("output_tokens", 0)))),
    }


def usage_delta(start: dict, end: dict) -> dict:
    keys = (
        "input_tokens",
        "cache_hit_tokens",
        "cache_miss_tokens",
        "output_tokens",
        "reasoning_output_tokens",
        "total_tokens",
    )
    return {key: max(0, int(end.get(key, 0)) - int(start.get(key, 0))) for key in keys}


def price(usage: dict) -> dict:
    hit = usage["cache_hit_tokens"]
    miss = usage["cache_miss_tokens"]
    output = usage["output_tokens"]
    peak_usd = (
        hit * PEAK_PRICES["cache_hit"]
        + miss * PEAK_PRICES["cache_miss"]
        + output * PEAK_PRICES["output"]
    ) / 1_000_000
    return {
        "peak_usd": peak_usd,
        "peak_cny": peak_usd * FX_CNY_PER_USD,
        "offpeak_usd": peak_usd / 2,
        "offpeak_cny": peak_usd * FX_CNY_PER_USD / 2,
    }


def load_state() -> dict:
    if not STATE_PATH.exists():
        return {"schema": 1, "fx_cny_per_usd": FX_CNY_PER_USD, "current": None, "history": []}
    with STATE_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_PATH.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    temp.replace(STATE_PATH)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def format_tokens(value: int) -> str:
    return f"{value:,}"


def print_usage(label: str, usage: dict) -> None:
    print(
        f"{label}: total={format_tokens(usage['total_tokens'])} "
        f"input={format_tokens(usage['input_tokens'])} "
        f"cache_hit={format_tokens(usage['cache_hit_tokens'])} "
        f"cache_miss={format_tokens(usage['cache_miss_tokens'])} "
        f"output={format_tokens(usage['output_tokens'])}"
    )


def start_lesson(name: str, replace: bool) -> int:
    state = load_state()
    if state.get("current") and not replace:
        active = state["current"]["lesson"]
        print(f"已有进行中的课程：{active}。如需覆盖，加 --replace。", file=sys.stderr)
        return 2
    session = find_session()
    snapshot = latest_usage(session)
    state["current"] = {
        "lesson": name,
        "session": str(session),
        "started_at": now_iso(),
        "baseline": snapshot,
    }
    save_state(state)
    print(f"开始计量：{name}")
    print_usage("基线", snapshot["usage"])
    return 0


def end_lesson(name: str | None) -> int:
    state = load_state()
    current = state.get("current")
    if not current:
        print("没有进行中的课程。", file=sys.stderr)
        return 2
    if name and current["lesson"] != name:
        print(f"当前课程是 {current['lesson']}，不是 {name}。", file=sys.stderr)
        return 2
    session = Path(current["session"])
    end = latest_usage(session)
    delta = usage_delta(current["baseline"]["usage"], end["usage"])
    costs = price(delta)
    record = {
        "lesson": current["lesson"],
        "session": str(session),
        "started_at": current["started_at"],
        "ended_at": now_iso(),
        "usage": delta,
        "pricing_date": PRICING_DATE,
        "fx_cny_per_usd": FX_CNY_PER_USD,
        **costs,
    }
    state["history"].append(record)
    state["current"] = None
    state["last_result"] = record
    save_state(state)
    HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"课程完成：{record['lesson']}")
    print_usage("本节用量", delta)
    print(
        f"峰时费用：${costs['peak_usd']:.6f} / ¥{costs['peak_cny']:.4f} "
        f"（谷时参考 ¥{costs['offpeak_cny']:.4f}）"
    )
    print(f"峰时单价：命中 ${PEAK_PRICES['cache_hit']}/M，未命中 ${PEAK_PRICES['cache_miss']}/M，输出 ${PEAK_PRICES['output']}/M")
    return 0


def status() -> int:
    state = load_state()
    session = find_session()
    latest = latest_usage(session)
    total = latest["usage"]
    costs = price(total)
    print(f"会话：{session.name}")
    print_usage("累计", total)
    print(f"全线程峰时等效费用：${costs['peak_usd']:.4f} / ¥{costs['peak_cny']:.3f}")
    print(f"汇率：1 USD = {FX_CNY_PER_USD:.6f} CNY；价格日期：{PRICING_DATE}")
    current = state.get("current")
    if current:
        print(f"进行中：{current['lesson']}")
        print_usage("基线", current["baseline"]["usage"])
    else:
        print("进行中：无")
    if state.get("history"):
        print(f"已结算课程数：{len(state['history'])}")
    return 0


def report() -> int:
    state = load_state()
    history = state.get("history") or []
    if not history:
        print("还没有已结算的课程。")
        return 0
    total_usage = {key: sum(row["usage"].get(key, 0) for row in history) for key in history[0]["usage"]}
    total_cost = price(total_usage)
    for row in history:
        print(
            f"{row['lesson']}: {format_tokens(row['usage']['total_tokens'])} tokens, "
            f"峰时 ¥{row['peak_cny']:.4f}"
        )
    print_usage("合计", total_usage)
    print(f"峰时合计：${total_cost['peak_usd']:.6f} / ¥{total_cost['peak_cny']:.4f}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="按课程统计 Codex token 用量和 DeepSeek 峰时费用")
    subparsers = parser.add_subparsers(dest="command", required=True)
    start = subparsers.add_parser("start", help="开始一节课的计量")
    start.add_argument("lesson")
    start.add_argument("--replace", action="store_true")
    end = subparsers.add_parser("end", help="结束一节课并结算")
    end.add_argument("lesson", nargs="?")
    subparsers.add_parser("status", help="查看当前累计和基线")
    subparsers.add_parser("report", help="查看所有已结算课程")
    args = parser.parse_args()
    if args.command == "start":
        return start_lesson(args.lesson, args.replace)
    if args.command == "end":
        return end_lesson(args.lesson)
    if args.command == "status":
        return status()
    if args.command == "report":
        return report()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
