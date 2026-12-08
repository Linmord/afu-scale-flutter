#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloud_pull.py — AFU 体脂秤 PC 端公网拉取脚本（EdgeOne Makers 兼容）

契约依据：docs/cloud-sync-contract.md（与 App 端 sync_client.dart 对齐）

  推送（App -> 云端）：POST {records:[...]} -> {received:n}
  拉取（云端 -> PC） ：GET  /records -> {records:[...]}
  探活             ：GET  /ping     -> {ok:true,ms,detail}

落盘布局（仓库根 data/，已 gitignore）：
  data/cloud_records.jsonl  真源，只追加；每行 = App 原始键 + _pc 子对象
  data/sync_state.json      标记账本（id -> mark），原子替换
  data/conflicts.jsonl      冲突记录（不自动覆盖）
  data/last_pull.json       游标 {since,last_run,last_ok,total_ids}
  logs/cloud_pull.log       结果摘要（token 一律 redacted）

用法：
  python cloud_pull.py --url "https://xxx.edgeone.app/records?token=EDGEONE_TOKEN"
  python cloud_pull.py --conf conf.json     # conf.json: {"url": "..."}
  python cloud_pull.py --url ... --dry-run  # 只解析不落盘

退出码：0 成功 / 2 网络 / 3 鉴权 / 4 校验 / 5 有冲突需人工复核
"""

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta

TZ = timezone(timedelta(hours=8))  # Asia/Shanghai
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(REPO, "data")
LOGS = os.path.join(REPO, "logs")

BUSINESS_KEYS = [
    "id", "time", "unit", "weight_kg", "impedance_1", "impedance_2",
    "electrode_on", "body_composition",
]

EXIT_OK, EXIT_NET, EXIT_AUTH, EXIT_VALID, EXIT_CONFLICT = 0, 2, 3, 4, 5


def now_iso():
    return datetime.now(TZ).strftime("%Y-%m-%dT%H:%M:%S")


def sha256_hex(obj):
    payload = json.dumps(obj, sort_keys=True, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def business_hash(rec):
    subset = {k: rec.get(k) for k in BUSINESS_KEYS if k in rec}
    return sha256_hex(subset)


def bc_hash(rec):
    bc = rec.get("body_composition")
    return sha256_hex(bc) if isinstance(bc, dict) else None


def redact(url):
    return re.sub(r"(token=)[^&\s]+", r"\1***", url or "")


def log_line(event, **kw):
    ts = now_iso()
    line = {"ts": ts, "event": event}
    line.update(kw)
    os.makedirs(LOGS, exist_ok=True)
    with open(os.path.join(LOGS, "cloud_pull.log"), "a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return line


def http_get_json(url, timeout=8):
    """GET 并解析 JSON。返回 (status, data)。网络/鉴权异常单独抛出。"""
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(body)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise AuthError(f"HTTP {e.code}")
        try:
            body = e.read().decode("utf-8", "replace")
            return e.code, json.loads(body)
        except Exception:
            return e.code, {}
    except urllib.error.URLError as e:
        raise NetError(str(e))


class NetError(Exception):
    pass


class AuthError(Exception):
    pass


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def load_jsonl(path):
    rows = []
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    return rows


def append_jsonl(path, row):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def save_json_atomic(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def parse_window(rec):
    try:
        return datetime.strptime(rec.get("time", ""), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=TZ)
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description="AFU 云端拉取脚本")
    ap.add_argument("--url", help="云端 records 地址，如 https://host/records?token=XXX")
    ap.add_argument("--conf", help="配置文件 JSON，键 url")
    ap.add_argument("--dry-run", action="store_true", help="只解析不落盘")
    args = ap.parse_args()

    url = args.url
    if not url and args.conf:
        cfg = load_json(args.conf, {})
        url = cfg.get("url", "")
    if not url:
        print("未提供 --url 或 --conf", file=sys.stderr)
        return EXIT_VALID

    run_id = now_iso().replace("-", "").replace(":", "").replace("T", "_")
    counts = {"new": 0, "dup": 0, "bc_refresh": 0, "conflict": 0,
              "rejected": 0, "unchanged": 0}
    log_line("pull_start", url=redact(url), run=run_id, dry=args.dry_run)

    # ---- 1. 探活 ----
    base = url.split("?")[0]
    ping_url = base.replace("/records", "/ping", 1) if base.endswith("/records") else base
    try:
        status, ping = http_get_json(ping_url)
        ok = status < 300 and isinstance(ping, dict) and ping.get("ok") is True
        log_line("pull_http", stage="ping", status=status, ok=ok,
                 ms=ping.get("ms") if isinstance(ping, dict) else None)
        if not ok:
            print(f"探活失败：HTTP {status} {ping}", file=sys.stderr)
            return EXIT_NET
    except AuthError as e:
        log_line("error", stage="ping", err=str(e))
        print("鉴权失败：token 无效或过期", file=sys.stderr)
        return EXIT_AUTH
    except NetError as e:
        log_line("error", stage="ping", err=str(e))
        print(f"网络失败：{e}", file=sys.stderr)
        return EXIT_NET

    # ---- 2. 拉取 ----
    try:
        status, data = http_get_json(url)
    except AuthError as e:
        log_line("error", stage="pull", err=str(e))
        print("鉴权失败：token 无效或过期", file=sys.stderr)
        return EXIT_AUTH
    except NetError as e:
        log_line("error", stage="pull", err=str(e))
        print(f"网络失败：{e}", file=sys.stderr)
        return EXIT_NET
    if status >= 300 or not isinstance(data, dict) or not isinstance(data.get("records"), list):
        log_line("error", stage="pull", status=status, bad_response=True)
        print(f"拉取失败：HTTP {status}，响应不是 {{records:[...]}}", file=sys.stderr)
        return EXIT_NET
    remote = data["records"]
    log_line("pull_http", stage="pull", status=status, recv=len(remote))

    # ---- 3. 游标过滤（云端全量返回，客户端按时间窗过滤）----
    cursor = load_json(os.path.join(DATA, "last_pull.json"),
                       {"since": None, "last_run": None, "last_ok": False,
                        "total_ids": 0})
    since_dt = None
    if cursor.get("since"):
        try:
            since_dt = datetime.strptime(cursor["since"], "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=TZ)
        except Exception:
            since_dt = None
    window = [r for r in remote if (since_dt is None or
              (parse_window(r) and parse_window(r) >= since_dt))]
    log_line("recv", total=len(remote), in_window=len(window))
    accepted_times = []  # 只统计通过校验的记录时间，游标不因脏数据前进

    # ---- 4. 载入本地账本 ----
    state_path = os.path.join(DATA, "sync_state.json")
    jsonl_path = os.path.join(DATA, "cloud_records.jsonl")
    state = load_json(state_path, {"records": {}, "version": 1})
    if "records" not in state:
        state["records"] = {}
    local_by_id = {row.get("id"): row for row in load_jsonl(jsonl_path)}

    conflicts_path = os.path.join(DATA, "conflicts.jsonl")
    soft_keys = {}  # (unit,time,weight_kg) -> idseen
    for row in local_by_id.values():
        sk = (row.get("unit"), row.get("time"), row.get("weight_kg"))
        soft_keys.setdefault(sk, row.get("id"))

    new_lines = []

    for rec in window:
        rid = str(rec.get("id") or "").strip()
        if not rid:
            counts["rejected"] += 1
            log_line("reject", reason="missing_id", rec=redact(str(rec))[:200])
            continue
        weight = rec.get("weight_kg")
        if weight is None or not isinstance(weight, (int, float)) or weight <= 0:
            counts["rejected"] += 1
            log_line("reject", id=rid, reason="bad_weight", weight=weight)
            continue
        accepted_times.append(rec.get("time", ""))

        ch = business_hash(rec)
        bh = bc_hash(rec)
        existing = local_by_id.get(rid)

        if existing is None:
            # 新记录：落盘，mark=new -> fetched
            row = dict(rec)
            row["_pc"] = {
                "sync_state": "fetched",
                "source": "cloud",
                "fetched_at": now_iso(),
                "applied_at": now_iso(),
                "content_hash": ch,
                "bc_hash": bh,
                "pull_run": run_id,
                "mark_version": 1,
            }
            new_lines.append(row)
            state["records"][rid] = {
                "mark": "fetched", "since": "new", "first_seen": now_iso(),
                "content_hash": ch, "bc_hash": bh, "pull_run": run_id,
            }
            counts["new"] += 1
            log_line("rec", id=rid, ev="new", time=rec.get("time"))
        else:
            old_ch = existing.get("_pc", {}).get("content_hash")
            old_bh = existing.get("_pc", {}).get("bc_hash")
            if ch == old_ch:
                if existing.get("_pc", {}).get("sync_state") == "new":
                    existing["_pc"]["sync_state"] = "fetched"
                    existing["_pc"]["applied_at"] = now_iso()
                    new_lines.append(existing)
                    state["records"][rid]["mark"] = "fetched"
                    counts["new"] += 1
                else:
                    counts["unchanged"] += 1
                    log_line("rec", id=rid, ev="unchanged")
            elif bh is not None and bh != old_bh and old_bh is not None \
                    and _core_unchanged(rec, existing):
                # A 类：仅体成分变化 -> bc_refresh 覆盖
                row = dict(existing)
                row["body_composition"] = rec.get("body_composition")
                row["_pc"] = dict(existing.get("_pc", {}))
                row["_pc"]["sync_state"] = "applied"
                row["_pc"]["bc_hash"] = bh
                row["_pc"]["applied_at"] = now_iso()
                row["_pc"]["mark"] = "bc_refresh"
                row["_pc"]["pull_run"] = run_id
                new_lines.append(row)
                state["records"][rid]["mark"] = "bc_refresh"
                counts["bc_refresh"] += 1
                log_line("rec", id=rid, ev="bc_refresh")
            else:
                # B 类：核心字段变化 -> conflict，不覆盖
                conflict = {
                    "ts": now_iso(), "id": rid, "pull_run": run_id,
                    "cloud": rec, "local": existing,
                }
                if not args.dry_run:
                    append_jsonl(conflicts_path, conflict)
                state["records"][rid]["mark"] = "conflict"
                counts["conflict"] += 1
                log_line("conflict", id=rid)

        # 二级软键：疑似重复（补录会生成不同 id 但同 time/weight）
        sk = (rec.get("unit"), rec.get("time"), weight)
        owner = soft_keys.get(sk)
        if owner and owner != rid and state["records"].get(rid, {}).get("mark") == "fetched":
            state["records"][rid]["mark"] = "dup"
            counts["dup"] += 1
            log_line("dup", id=rid, shadowed_by=owner)
        soft_keys.setdefault(sk, rid)

    # ---- 5. 落盘 ----
    if not args.dry_run:
        for row in new_lines:
            append_jsonl(jsonl_path, row)
        save_json_atomic(state_path, state)
        cursor.update({
            "since": max(accepted_times, default=cursor.get("since")),
            "last_run": now_iso(),
            "last_ok": True,
            "total_ids": len(state["records"]),
        })
        save_json_atomic(os.path.join(DATA, "last_pull.json"), cursor)

    summary = {
        "run": run_id, "url": redact(url), "counts": counts,
        "window": len(window), "total_local": len(state["records"]),
        "dry_run": args.dry_run,
    }
    log_line("pull_end", **summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    if counts["conflict"]:
        return EXIT_CONFLICT
    return EXIT_OK


def _core_unchanged(cloud_rec, local_rec):
    """核心字段（id/time/unit/weight/impedance/electrode）一致，才允许 bc_refresh。"""
    for k in ("id", "time", "unit", "weight_kg", "impedance_1",
              "impedance_2", "electrode_on"):
        if cloud_rec.get(k) != local_rec.get(k):
            return False
    return True


if __name__ == "__main__":
    sys.exit(main())
