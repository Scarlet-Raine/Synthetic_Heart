"""Read-only aggregate: python -m scripts.chutes_cache_audit FROM_UTC [TO_UTC]."""

import argparse
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import requests

from scripts.prompt_blocks import base_url, read_env


def observations(start, end):
    env = read_env(Path(__file__).resolve().parents[1] / ".env")
    rows = {}
    with requests.Session() as session:
        session.auth = env["LANGFUSE_PUBLIC_KEY"], env["LANGFUSE_SECRET_KEY"]
        page = 1
        while True:
            reply = session.get(
                base_url(env) + "/api/public/observations",
                params={
                    "name": "completion:chutes:chutes",
                    "type": "GENERATION",
                    "limit": 100,
                    "fromStartTime": start,
                    "toStartTime": end,
                    "page": page,
                },
                timeout=45,
            )
            reply.raise_for_status()
            payload = reply.json()
            for row in payload["data"]:
                rows[row["id"]] = row
            if page >= payload["meta"]["totalPages"]:
                break
            page += 1
    return sorted(rows.values(), key=lambda x: x["startTime"])


def family(row):
    meta = row.get("metadata") or {}
    payload = row.get("input")
    messages = payload.get("messages") if isinstance(payload, dict) else None
    if (
        messages
        and isinstance(messages[0], dict)
        and messages[0].get("role") == "system"
    ):
        header = str(messages[0].get("content") or "")
        for prefix, name in (
            ("This is a Recon prompt", "recon"),
            ("You extract TEMPORAL", "notes"),
            ("GRILLO INTERNAL MODE:", "grillo-internal"),
            ("Write each message in the language", "grillo-outbound"),
        ):
            if header.startswith(prefix):
                return name
    route = meta.get("interface_name") or meta.get("scope")
    return (
        route
        if route in {"telegram_bot", "grillo", "webui", "discord_bot", "chat"}
        else "unclassified"
    )


def stats(rows):
    valid = [
        (p, c)
        for p, c in rows
        if type(p) is int and type(c) is int and p > 0 and 0 <= c <= p
    ]
    total = sum(p for p, c in valid)
    cached = sum(c for p, c in valid)
    hits = sum(c > 0 for p, c in valid)
    return dict(
        calls=len(rows),
        reported=len(valid),
        missing=len(rows) - len(valid),
        prompt=total,
        cached=cached,
        cached_pct=round(100 * cached / total, 2) if total else None,
        hit_calls=hits,
        hit_pct=round(100 * hits / len(valid), 2) if valid else None,
    )


def summarize(rows):
    previous = {}
    groups = defaultdict(list)
    families = defaultdict(list)
    all_calls = []
    excluded = 0
    for i, row in enumerate(sorted(rows, key=lambda x: x["startTime"])):
        meta = row.get("metadata") or {}
        if str(meta.get("status")) != "200":
            excluded += 1
            continue
        route = family(row)
        group = f"{row.get('model')} / {route}"
        scope = group, meta.get("interface_path") or ""
        now = datetime.fromisoformat(row["startTime"])
        alias = meta.get("cache_worker")
        if not isinstance(alias, str) or not re.fullmatch("[0-9a-f]{16}", alias):
            alias = None
        worker = "unknown"
        gap = work = "first"
        if scope in previous:
            last, ts, old = previous[scope]
            seconds = (now - ts).total_seconds()
            gap = "<2m" if seconds < 120 else "2-10m" if seconds < 600 else ">=10m"
            work = "consecutive" if i == last + 1 else "interleaved"
            if old and alias:
                worker = "same" if old == alias else "different"
        previous[scope] = i, now, alias
        usage = row.get("usageDetails") or {}
        pair = usage.get("prompt_tokens"), usage.get("cache_read_input_tokens")
        all_calls.append(pair)
        families[group].append(pair)
        groups[f"{group} / {gap} / {worker} / {work}"].append(pair)
    return dict(
        overall=stats(all_calls),
        excluded=excluded,
        families={k: stats(v) for k, v in families.items()},
        comparisons={k: stats(v) for k, v in groups.items()},
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("start")
    parser.add_argument(
        "end", nargs="?", default=datetime.now(timezone.utc).isoformat()
    )
    args = parser.parse_args()
    print(json.dumps(summarize(observations(args.start, args.end)), indent=2))
