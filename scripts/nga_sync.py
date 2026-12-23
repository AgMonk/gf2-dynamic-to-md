#!/usr/bin/env python3
"""NGA 卡池排期同步脚本（Python 版，复用 nga_post.py 的 NgaClient）。

规则：
  1. 每个年度文件对应一个楼层
  2. 最新年度文件输出在主楼，主楼头部有各楼层跳转链接
  3. 产生新年度文件时，原最新年度文件新发一层楼
  4. 年度文件转换结果与楼层不同时：发布30天内 → 编辑楼层
  5. 所有发帖/编辑操作间隔至少30秒
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nga_post import NgaClient, load_cookies, resolve_base_url, do_reply, do_edit  # noqa: E402

SCHEDULE_DIR = Path(__file__).resolve().parent.parent / "data" / "schedule"
STATE_FILE = SCHEDULE_DIR / "nga_state.json"
MIN_INTERVAL_SEC = 30


def hash_content(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def generate_subject(year: int) -> str:
    return f"{year}年度卡池排期"


def generate_body(year: int, data: dict, floors: dict, tid: int, is_latest: bool) -> str:
    records = data.get("records", [])
    total = data.get("totalPools", len(records))
    up_count = data.get("limitedUpCount", sum(1 for r in records if r.get("poolType") == "限定UP"))

    nav_header = ""
    if is_latest:
        year_keys = sorted(floors.keys())
        if len(year_keys) > 1:
            parts = []
            for y in year_keys:
                f = floors[y]
                pid = f.get("pid", 0)
                if pid and pid > 0:
                    parts.append(f"[pid={pid}]{y}年[/pid]")
                else:
                    parts.append(f"{y}年")
            nav_header = " | ".join(parts) + "\n\n"

    lines = [
        f"{nav_header}卡池数量：{total}，UP池数量：{up_count}",
        "",
        "说明：开始日期链接=预告视频，类型链接=情报回顾动态，角色名链接=角色PV",
        "",
        "[table]",
        "[tr][td][b]开始[/b][/td][td][b]结束[/b][/td][td][b]类型[/b][/td][td][b]角色[/b][/td][/tr]",
    ]
    for r in records:
        start = r.get("startDate", "")
        end = r.get("endDate", "")
        pool_type = r.get("poolType", "")
        chars = r.get("characters", [])
        preview = r.get("previewVideo", "")
        post = r.get("bilibiliPost", "")
        char_pv = r.get("characterPV", "")

        start_cell = f"[url={preview}]{start}[/url]" if preview else start
        type_cell = f"[url={post}]{pool_type}[/url]" if post else pool_type
        char_cell = "|".join(
            f"[url={char_pv}]{c}[/url]" if char_pv else c for c in chars
        )
        lines.append(f"[tr][td]{start_cell}[/td][td]{end}[/td][td]{type_cell}[/td][td]{char_cell}[/td][/tr]")
    lines.append("[/table]")
    return "\n".join(lines)


def wait_interval(state: dict):
    last = state.get("lastActionAt")
    if not last:
        return
    elapsed = time.time() - datetime.fromisoformat(last).timestamp()
    if elapsed < MIN_INTERVAL_SEC:
        wait = MIN_INTERVAL_SEC - elapsed
        print(f"  等待 {int(wait)} 秒（操作间隔）...", flush=True)
        time.sleep(wait)


def main():
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    tid = state["tid"]

    # 读取所有年份文件
    year_files = sorted(
        [int(f.stem.split("-")[1]) for f in SCHEDULE_DIR.glob("character-*.json")]
    )
    print(f"发现 {len(year_files)} 个年份文件: {year_files}", flush=True)

    latest_year = year_files[-1]
    print(f"最新年份: {latest_year}", flush=True)

    # 初始化客户端
    base_url = resolve_base_url(None)
    cookies = load_cookies(None)
    client = NgaClient(base_url, cookies)
    fid = client.resolve_fid(tid)
    print(f"fid: {fid}", flush=True)

    # 为每个年份生成内容
    jobs = []
    for year in year_files:
        data = json.loads((SCHEDULE_DIR / f"character-{year}.json").read_text(encoding="utf-8"))
        is_latest = year == latest_year
        body = generate_body(year, data, state["floors"], tid, is_latest)
        jobs.append({
            "year": year,
            "subject": generate_subject(year),
            "body": body,
            "hash": hash_content(body),
            "is_latest": is_latest,
            "data": data,
        })

    for job in jobs:
        floor = state["floors"].get(str(job["year"]))
        need_update = not floor or floor["contentHash"] != job["hash"]

        if not need_update:
            print(f"  {job['year']}年: 无变化，跳过", flush=True)
            continue

        if job["is_latest"]:
            # 最新年份 → 主楼（重新生成body，此时floors已含刚发的楼层pid）
            final_body = generate_body(job["year"], job["data"], state["floors"], tid, True)
            final_hash = hash_content(final_body)
            job["body"] = final_body
            job["hash"] = final_hash

            print(f"  {job['year']}年: 编辑主楼", flush=True)
            wait_interval(state)
            result = do_edit(client, tid, 0, final_body, fid=fid)
            pid = 0
            state["floors"][str(job["year"])] = {
                "pid": pid, "contentHash": final_hash,
                "postedAt": datetime.now().strftime("%Y-%m-%d")
            }
        else:
            if floor:
                posted_at = floor.get("postedAt", "2020-01-01")
                days_since = (datetime.now() - datetime.fromisoformat(posted_at)).days
                if days_since <= 30:
                    print(f"  {job['year']}年: 编辑楼层 pid={floor['pid']}（发布{days_since}天内）", flush=True)
                    wait_interval(state)
                    do_edit(client, tid, floor["pid"], job["body"], fid=fid)
                    floor["contentHash"] = job["hash"]
                else:
                    print(f"  {job['year']}年: 发布超过30天（{days_since}天），跳过", flush=True)
            else:
                print(f"  {job['year']}年: 新发楼层", flush=True)
                wait_interval(state)
                result = do_reply(client, tid, job["body"], fid=fid)
                state["floors"][str(job["year"])] = {
                    "pid": result["pid"], "contentHash": job["hash"],
                    "postedAt": datetime.now().strftime("%Y-%m-%d")
                }

        state["lastActionAt"] = datetime.now().isoformat()

    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\n同步完成，状态已保存。", flush=True)


if __name__ == "__main__":
    main()
