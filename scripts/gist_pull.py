#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gist_pull.py —— AFU 体脂秤 PC 端拉取脚本（GitHub Gist 公网同步）

手机 App 把记录 POST/合并进一个 GitHub Gist（文件 records.json，内容 {"records":[...]}），
本脚本从 Gist 拉取 → 与本地 jsonl 合并（App 端为准）→ 合并结果 PATCH 回 Gist → 写本地 +
sync_state.json。同一 WiFi 不再是前提。

用法：
  python gist_pull.py --url "https://api.github.com/gists/GIST_ID?access_token=YOUR_GITHUB_PAT"
  python gist_pull.py --url "..." --out data/scale_records.jsonl --state state/sync_state.json --window-days 30

Gist URL 里的 access_token 是 GitHub 经典 PAT（须勾选 gist 权限，否则写操作 404）。
GitHub 已弃用 query 里的 access_token，本脚本自动剥掉 query、改用 Authorization 头。
EdgeOne 旧脚本 cloud_pull.py 保留作回退。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
GIST_FILE = 'records.json'          # Gist 内记录文件名（与 App 端 _kGistFileName 一致）
GIST_ACCEPT = 'application/vnd.github+json'
DEFAULT_WINDOW_DAYS = 30
DEFAULT_STATE_NAME = 'sync_state.json'


def log(msg: str) -> None:
    print(f'[{datetime.now().strftime("%H:%M:%S")}] {msg}', flush=True)


# ---------------------------------------------------------------- HTTP ---

def _headers(url: str) -> Dict[str, str]:
    h = {'User-Agent': UA, 'Accept': GIST_ACCEPT}
    if 'access_token=' in url:
        pat = url.split('access_token=', 1)[1].split('&', 1)[0]
        if pat:
            h['Authorization'] = f'token {pat}'
    return h


def _clean_url(url: str) -> str:
    """GitHub 已弃用 query 里的 access_token（会 400），请求前剥掉 query。"""
    return url.split('?', 1)[0] if 'access_token=' in url else url


def http_get_json(url: str, timeout: int = 15) -> Optional[Dict[str, Any]]:
    req = urllib.request.Request(_clean_url(url), headers=_headers(url))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        body = e.read().decode('utf-8', 'replace')[:200]
        log(f'HTTP {e.code}: {body}')
    except Exception as e:  # noqa: BLE001
        log(f'GET failed: {e}')
    return None


def http_patch_json(url: str, payload: Dict[str, Any], timeout: int = 20) -> Tuple[bool, str]:
    """PATCH Gist。返回 (ok, body[:120])。"""
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(
        url, data=data, method='PATCH',
        headers={**_headers(url), 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, resp.read().decode('utf-8', 'replace')[:120]
    except urllib.error.HTTPError as e:
        return False, f'HTTP {e.code}: ' + e.read().decode('utf-8', 'replace')[:100]
    except Exception as e:  # noqa: BLE001
        return False, str(e)[:120]


# ------------------------------------------------------------- 解析/合并 ---

def _is_gist(url: str) -> bool:
    return '/gists/' in url


def parse_gist_doc(text: str) -> List[Dict[str, Any]]:
    """Gist 文件内容 {"records":[...]} → 记录列表。容错：裸列表也行。"""
    if not text:
        return []
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        log('Gist 内容不是合法 JSON')
        return []
    if isinstance(doc, dict):
        recs = doc.get('records', [])
        return recs if isinstance(recs, list) else []
    if isinstance(doc, list):
        return doc
    return []


def _soft_key(r: Dict[str, Any]) -> Optional[Tuple]:
    try:
        unit = r.get('unit', '')
        t = r.get('time', '')
        w = r.get('weight_kg')
        if w is None:
            return None
        return (unit, t, round(float(w), 2))
    except (TypeError, ValueError):
        return None


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(text, encoding='utf-8')
    os.replace(tmp, path)


def load_local(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            log(f'跳过坏行: {line[:80]}')
    return out


def merge_records(local: List[Dict[str, Any]],
                  remote: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int, int]:
    """按 id 去重，local 优先（App 是最新写入方）。返回 (合并后, 新增数, 总数)。"""
    by_id: Dict[str, Dict[str, Any]] = {}
    for r in local:
        rid = str(r.get('id', ''))
        if rid:
            by_id[rid] = r
    added = 0
    for r in remote:
        rid = str(r.get('id', ''))
        if rid and rid not in by_id:
            by_id[rid] = r
            added += 1
        elif not rid:
            sk = _soft_key(r)
            if sk and not any(_soft_key(x) == sk for x in by_id.values()):
                by_id[f'r{int(time.time() * 1000)}'] = r
                added += 1
    return list(by_id.values()), added, len(by_id)


# ----------------------------------------------------------------- 主流程 ---

def main() -> int:
    ap = argparse.ArgumentParser(description='AFU 体脂秤 Gist 同步（拉取→合并→回写）')
    ap.add_argument('--url', required=True, help='Gist URL，含 access_token 查询参数')
    ap.add_argument('--out', default='data/scale_records.jsonl')
    ap.add_argument('--state', default='state/' + DEFAULT_STATE_NAME)
    ap.add_argument('--window-days', type=int, default=DEFAULT_WINDOW_DAYS)
    args = ap.parse_args()

    url = args.url.strip()
    if not _is_gist(url):
        log('URL 不是 GitHub Gist（应形如 https://api.github.com/gists/GIST_ID?access_token=...）')
        return 2

    # 1) 拉 Gist
    gist = http_get_json(url)
    if gist is None:
        log('Gist 拉取失败（检查 URL / PAT / 网络）')
        return 1
    files = gist.get('files', {})
    content = files.get(GIST_FILE, {}).get('content', '')
    remote = parse_gist_doc(content)
    log(f'Gist 拉取成功：{len(remote)} 条记录')

    # 2) 本地合并（App 端为准）
    local = load_local(Path(args.out))
    merged, added, total = merge_records(local, remote)
    dup = len(remote) - added
    if dup > 0:
        log(f'{dup} 条与本地重复（本地优先，未覆盖）')

    # 3) 合并结果回写 Gist
    doc = {'records': merged}
    payload = {'files': {}}
    payload['files'][GIST_FILE] = {'content': json.dumps(doc, ensure_ascii=False)}
    ok, body = http_patch_json(url, payload)
    if ok:
        log(f'Gist 回写成功：{total} 条（新增 {added}）')
    else:
        log(f'Gist 回写失败：{body}')

    # 4) 本地落盘 + 状态
    _atomic_write(Path(args.out),
                  '\n'.join(json.dumps(r, ensure_ascii=False) for r in merged) + '\n')
    state = {
        'lastSyncAt': datetime.now().isoformat(timespec='seconds'),
        'pulled': len(remote),
        'added': added,
        'total': total,
        'pushed': total if ok else 0,
    }
    _atomic_write(Path(args.state), json.dumps(state, ensure_ascii=False, indent=2))
    log(f'完成：Gist {len(remote)} 条 → 本地 {total} 条（新增 {added}）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
