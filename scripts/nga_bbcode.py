#!/usr/bin/env python3
"""把 character-{年份}.json 转换为 NGA BBCode 表格。

输出格式：
    标题：{年份}年度卡池排期
    第一行：卡池数量：{totalPools}，UP池数量：{limitedUpCount}
    第二行：说明链接跳转内容
    第三行起：[table]...[/table]

链接规则：
    - 开始日期有 previewVideo → [url=预告视频]日期[/url]
    - 类型有 bilibiliPost → [url=动态链接]类型[/url]
    - 角色有 characterPV → [url=角色PV]角色名[/url]，多个以 | 分隔
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

SCHEDULE_DIR = Path(__file__).resolve().parent.parent / "data" / "schedule"


def convert_year(year: int) -> tuple[str, str]:
    """返回 (subject, bbcode_body)。"""
    path = SCHEDULE_DIR / f"character-{year}.json"
    if not path.is_file():
        raise FileNotFoundError(f"找不到 {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    records = data.get("records", [])
    total = data.get("totalPools", len(records))
    up_count = data.get("limitedUpCount", sum(1 for r in records if r.get("poolType") == "限定UP"))

    subject = f"{year}年度卡池排期"
    lines = [
        f"卡池数量：{total}，UP池数量：{up_count}",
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
    return subject, "\n".join(lines)


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python scripts/nga_bbcode.py <年份> [输出文件]", file=sys.stderr)
        return 1
    year = int(sys.argv[1])
    subject, body = convert_year(year)
    if len(sys.argv) >= 3:
        out = Path(sys.argv[2])
        out.write_text(body, encoding="utf-8")
        print(f"标题: {subject}")
        print(f"已写入: {out} ({len(body)} chars)")
    else:
        print(f"标题: {subject}")
        print(body)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
