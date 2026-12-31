#!/usr/bin/env python3
"""NGA 卡池排期同步脚本（Python 版，复用 nga_post.py 的 NgaClient）。

规则：
  1. 每个年度文件对应一个楼层
  2. 最新年度文件输出在主楼，主楼头部有各楼层跳转链接
  3. 产生新年度文件时，原最新年度（主楼 pid=0）自动新发一层楼，新年份占用主楼
  4. 年度文件转换结果与楼层不同时：发布30天内 → 编辑楼层（主楼不检查30天）
  5. 所有发帖/编辑操作间隔至少30秒
  6. 内容对比：从NGA读楼层实际BBCode → 规范化 → 与本地生成内容比较
"""
from __future__ import annotations

import contextlib
import html
import json
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from nga_post import NgaClient, NgaError, load_cookies, resolve_base_url, do_reply, do_edit  # noqa: E402

SCHEDULE_DIR = Path(__file__).resolve().parent.parent / "data" / "schedule"
STATE_FILE = SCHEDULE_DIR / "nga_state.json"
MIN_INTERVAL_SEC = 30.0
BEIJING = timezone(timedelta(hours=8))
WINDOW_30D = 30 * 24 * 3600

# NGA 服务端会把换行存成 <br/>，且可能连续出现多个
BR_RE = re.compile(r"(?:<br\s*/?>\s*)+", re.I)


def normalize_bbcode(
    text: str,
    *,
    convert_newlines: bool = False,
) -> str:
    """把 BBCode 规范化为可比较形式，屏蔽 NGA 服务端的等价转换。"""
    s = html.unescape(text or "")
    if convert_newlines:
        s = s.replace("\r\n", "\n").replace("\r", "\n")
        s = s.replace("\n", "<br/>")
    s = BR_RE.sub("<br/>", s)
    s = re.sub(r"^(?:<br/>)+", "", s)
    s = re.sub(r"(?:<br/>)+$", "", s)
    # NGA 会把全角括号转成半角
    s = s.replace("（", "(").replace("）", ")")
    return s.strip()


def bbcode_equal(desired: str, existing: str) -> bool:
    """比较目标 BBCode 与楼层已有内容，规范化后比较。"""
    desired_norm = normalize_bbcode(desired, convert_newlines=True)
    existing_norm = normalize_bbcode(existing)
    return existing_norm == desired_norm


def read_floor(client: NgaClient, tid: int, pid: int) -> Dict[str, Any]:
    """读取指定楼层，返回接口中的楼层字段（含 content、postdate、postdatetimestamp）。"""
    payload = client.request_json(
        "GET",
        "read.php",
        query={"tid": tid, "pid": pid, "__output": 8, "__inchst": "UTF8"},
    )
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise NgaError(f"读取楼层失败：tid={tid} pid={pid}")
    rows = data.get("__R")
    values = rows.values() if isinstance(rows, dict) else (rows if isinstance(rows, list) else [])
    for row in values:
        if isinstance(row, dict):
            row_pid = int(str(row.get("pid", "0")).strip() or "0")
            if row_pid == pid:
                return row
    raise NgaError(f"楼层未返回：tid={tid} pid={pid}")


def floor_post_ts(row: Dict[str, Any]) -> int:
    """楼层发布时间戳；优先 postdatetimestamp，缺省按北京时间解析 postdate。"""
    post_ts = int(str(row.get("postdatetimestamp", "0")).strip() or "0")
    if post_ts <= 0:
        postdate = row.get("postdate")
        if isinstance(postdate, str):
            try:
                post_ts = int(
                    datetime.strptime(postdate, "%Y-%m-%d %H:%M")
                    .replace(tzinfo=BEIJING)
                    .timestamp()
                )
            except ValueError:
                post_ts = 0
    return post_ts


class Spacer:
    """保证两次写操作之间至少间隔 min_interval 秒。"""

    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self.last_finished: Optional[float] = None

    @contextlib.contextmanager
    def write(self, label: str) -> Iterator[None]:
        if self.last_finished is not None and self.min_interval > 0:
            remain = self.min_interval - (time.monotonic() - self.last_finished)
            if remain > 0:
                print(f"  [间隔] 等待 {remain:.1f} 秒后执行：{label}", flush=True)
                time.sleep(remain)
        started = time.monotonic()
        print(f"  [写操作] {label}", flush=True)
        try:
            yield
        finally:
            self.last_finished = time.monotonic()
            print(f"  [写操作结束] {label}（耗时 {self.last_finished - started:.1f} 秒）", flush=True)


def generate_subject(year: int) -> str:
    return f"{year}年度卡池排期"


def generate_main_subject() -> str:
    """主楼标题：编辑时间格式 yy-MM-dd HH:mm（北京时间）。"""
    now = datetime.now(BEIJING).strftime("%y-%m-%d %H:%M")
    return f"[图书馆] 卡池排期（{now} 更新）"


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


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def main():
    state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    tid = state["tid"]
    state.setdefault("floors", {})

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

    spacer = Spacer(MIN_INTERVAL_SEC)

    for year in year_files:
        data = json.loads((SCHEDULE_DIR / f"character-{year}.json").read_text(encoding="utf-8"))
        is_latest = year == latest_year
        body = generate_body(year, data, state["floors"], tid, is_latest)
        floor = state["floors"].get(str(year))

        # 原最新年度此前占用主楼（pid=0），出现更新年份后迁移为新回复楼层
        if floor and int(floor.get("pid", 0) or 0) == 0 and not is_latest:
            print(f"  {year}年: 原主楼年度迁移为新楼层", flush=True)
            with spacer.write(f"{year}年 迁移新楼层"):
                result = do_reply(client, tid, body, fid=fid)
            state["floors"][str(year)] = {
                "pid": result["pid"], "postedAt": datetime.now(BEIJING).strftime("%Y-%m-%d")
            }
            save_state(state)
            continue

        if not floor:
            # 新楼层：直接发回复
            if is_latest:
                # 最新年份 → 主楼（先准备导航，再编辑）
                # 此时 floors 还没有当前年份的 pid，但其他楼层已有
                final_body = generate_body(year, data, state["floors"], tid, True)
                print(f"  {year}年: 编辑主楼（首次）", flush=True)
                with spacer.write(f"{year}年 编辑主楼"):
                    do_edit(client, tid, 0, final_body, fid=fid, subject=generate_main_subject())
                state["floors"][str(year)] = {
                    "pid": 0, "postedAt": datetime.now(BEIJING).strftime("%Y-%m-%d")
                }
                save_state(state)
            else:
                print(f"  {year}年: 新发楼层", flush=True)
                with spacer.write(f"{year}年 新发楼层"):
                    result = do_reply(client, tid, body, fid=fid)
                state["floors"][str(year)] = {
                    "pid": result["pid"], "postedAt": datetime.now(BEIJING).strftime("%Y-%m-%d")
                }
                save_state(state)
            continue

        # 已有楼层：从NGA读实际内容对比
        pid = floor.get("pid", 0)
        try:
            row = read_floor(client, tid, pid)
        except NgaError as exc:
            print(f"  {year}年: 读取楼层失败 pid={pid}: {exc}，跳过", flush=True)
            continue

        existing_content = str(row.get("content") or "")
        equal = bbcode_equal(body, existing_content)

        if equal:
            print(f"  {year}年: 内容一致（pid={pid}），跳过", flush=True)
            continue

        # 内容不一致，判断是否可编辑
        if pid == 0:
            # 主楼：不检查30天窗口，随时可编辑
            print(f"  {year}年: 内容不一致，编辑主楼", flush=True)
            with spacer.write(f"{year}年 编辑主楼"):
                do_edit(client, tid, 0, body, fid=fid, subject=generate_main_subject())
        else:
            # 普通楼层：检查30天窗口
            post_ts = floor_post_ts(row)
            recent_30d = post_ts > 0 and (time.time() - post_ts) <= WINDOW_30D
            if recent_30d:
                post_time = datetime.fromtimestamp(post_ts, BEIJING).strftime("%Y-%m-%d %H:%M")
                print(f"  {year}年: 内容不一致，编辑楼层 pid={pid}（发布于{post_time}，30天内）", flush=True)
                with spacer.write(f"{year}年 编辑楼层 pid={pid}"):
                    do_edit(client, tid, pid, body, fid=fid)
            else:
                post_time = datetime.fromtimestamp(post_ts, BEIJING).strftime("%Y-%m-%d %H:%M") if post_ts > 0 else "未知"
                print(f"  {year}年: 内容不一致但发布超过30天（{post_time}），跳过", flush=True)

    save_state(state)
    print("\n同步完成，状态已保存。", flush=True)


if __name__ == "__main__":
    main()
