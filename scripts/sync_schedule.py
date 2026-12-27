#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从本仓库抓取的数据中解析《少女前线2：追放》版本排期，生成与腾讯文档
智能表格【追放相关表格】中【角色卡池排期】【活动排期】字段一致的 JSON。

数据来源：
  - data/专栏详情/*版本更新公告.md   版本更新正文（新增角色 / 定向采购 / 主题活动）
  - data/动态.md                    角色情报回顾、活动已开放、签到等预告动态
  - data/视频.md                    活动PV / 角色PV / 北兰岛前瞻广播

用法：
  python scripts/sync_schedule.py                 # 解析全部版本公告，写入 data/schedule/
  python scripts/sync_schedule.py --versions 2026-11-03,2026-11-24
  python scripts/sync_schedule.py --out /tmp/x
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DETAIL_DIR = DATA / "专栏详情"
DEFAULT_OUT = DATA / "schedule"

TZ = timezone(timedelta(hours=8))

FILE_ID = "JGCZDIxsgfzW"
SHEET_POOL = "to9JuP"   # 角色卡池排期
SHEET_EVENT = "tZ81aT"  # 活动排期

# 表格中已存在的选项（写入时按文本匹配，选项不存在时由服务端按 quick-add 规则处理）
GAME_OPTIONS = [
    "妄想大冒险", "同调演练", "记忆拼图", "观光火车", "方糖喵咖馆", "抢购战略",
    "火线突围(吸血鬼Like)", "逃离废墟(是男上)", "开拓之路(大富翁)", "超心选速递",
    "遗珍回收(肉鸽)", "强袭演绎(妮姬Like)", "异维探渊(云图)", "水花擂台(竞女)",
    "极速闪击(暴力摩托)", "律动节拍", "燃力运动",
]
SUB_EVENT_OPTIONS = [
    "迭代回廊", "拓界征途", "织愿之扉", "无尽映射", "险境挖掘", "格林喵的委托",
    "艾莫号许愿池", "闪耀星愿", "模拟习练", "暗香赠礼", "悖论操演",
]
SIGNIN_OPTIONS = ["星曜计划", "春节十连", "特许十连", "战前补给", "专票十连", "普票十连"]

# 原文与表格选项用字不一致时的别名
OPTION_ALIAS = {
    "格琳喵的委托": "格林喵的委托",
    "格琳喵": "格林喵的委托",
}

# 异位属性 -> 卡池角色选项颜色（smartsheet option style）
ATTRIBUTE_STYLE = {
    "物理": 9,
    "浊刻": 13,
    "冷凝": 14,
    "燃烧": 18,
    "电导": 23,
    "酸蚀": 25,
    "源谐": 27,
}

# 已知人形 -> 异位属性；新增角色必须补全，否则选项颜色无法确定
CHARACTER_ATTRIBUTE = {
    "针": "物理", "代理人": "浊刻", "阿斯缇亚": "物理", "克莱妲": "浊刻",
    "芙铃": "酸蚀", "米蒂尔": "浊刻", "索普": "燃烧", "OTs-14": "源谐",
    "六分仪": "电导", "夏安": "物理", "罗蕾莱": "燃烧", "樱花": "燃烧",
    "海伦": "冷凝", "托洛洛": "浊刻", "黛烟": "物理", "塞布丽娜": "浊刻",
    "桑朵莱希": "燃烧", "琼玖": "燃烧", "莱娜": "电导", "莫辛纳甘": "电导",
    "绛雨": "电导", "佩里缇亚": "酸蚀", "玛绮朵": "冷凝", "乌尔丽德": "物理",
    "索米": "冷凝", "杜莎妮": "冷凝", "朝晖": "浊刻", "可露凯": "酸蚀",
    "米什缇": "酸蚀", "维克托": "燃烧", "比悠卡": "电导", "安朵丝": "电导",
    "春田": "浊刻", "佩莉": "燃烧", "秋桦": "燃烧", "幼熙": "物理",
    "妮基塔": "浊刻", "莱娅": "电导", "洛贝拉": "冷凝", "莱妮": "物理",
    "芙洛伦": "浊刻", "琳德": "酸蚀", "埃芙": "冷凝", "威玛西娜": "物理",
    "刘易斯": "燃烧", "翡图萨": "酸蚀", "贝丝蒂": "酸蚀", "刘莳": "浊刻",
    "维尔德": "酸蚀", "伊格蕾塔": "冷凝", "希丽雅": "燃烧", "卡萝": "电导",
    "破坏者": "冷凝", "莉丝贝特": "物理", "江小爱": "电导",
}

# 复刻A规则从该日期起生效：固定为「往前数第3个有限定UP的版本」的限定UP角色
A_RULE_START = "2024-08-06"


def attributes_of(names: list[str]) -> list[str]:
    out = []
    for name in names:
        attr = CHARACTER_ATTRIBUTE.get(name, "")
        if attr and attr not in out:
            out.append(attr)
    return out


# --------------------------------------------------------------------------- #
# 通用解析
# --------------------------------------------------------------------------- #
def parse_iso_date(text: str) -> datetime | None:
    m = re.search(r"计划于\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s*进行.*?维护", text)
    if not m:
        return None
    y, mo, d = map(int, m.groups())
    return datetime(y, mo, d, tzinfo=TZ)


def version_articles() -> list[tuple[datetime, Path, str]]:
    """返回 [(版本日期, 文件, 正文)]，仅版本更新公告。"""
    items = []
    for path in DETAIL_DIR.glob("*.md"):
        if "版本更新公告" not in path.name and "停机维护公告" not in path.name:
            continue
        text = path.read_text(encoding="utf-8")
        date = parse_iso_date(text)
        if not date:
            continue
        items.append((date, path, text))
    items.sort(key=lambda x: x[0])
    return items


def source_link(text: str) -> str:
    m = re.search(r"原文链接：(\S+)", text)
    return m.group(1).strip() if m else ""


def section(text: str, *names: str) -> str:
    """截取“新增角色/全新角色”等小节正文（到下一个 ■ 小节标题或空行标题）。
    这里简单截取从标题后到下一个“新增/全新/调整/修复/注意”字样之间。"""
    pattern = "|".join(re.escape(n) for n in names)
    m = re.search(rf"(?:{pattern})\s*\n", text)
    if not m:
        return ""
    rest = text[m.end():]
    stop = re.search(r"\n\s*(?:新增|全新|调整|修复|注意|本次|■[^\n]*\n?\s*(?:新增|全新))", rest)
    return rest[: stop.start()] if stop else rest


def new_characters(text: str) -> list[str]:
    body = section(text, "新增角色", "全新角色")
    chars = []
    for m in re.finditer(r"^(.*?)(■精英人形「([^」]+)」.*)$", body, re.M):
        prefix, line, name = m.groups()
        # 升格获得的人形不是本期卡池 UP
        if "升格" in prefix or "升格" in line:
            continue
        chars.append(name)
    if not chars:  # 兜底：全文第一个精英人形
        m = re.search(r"■精英人形「([^」]+)」", text)
        if m:
            chars = [m.group(1)]
    return chars


def banner_characters(text: str) -> list[str]:
    """解析【定向采购】一行的精英人形顺序：UP, 复刻A, 复刻B..."""
    for line in text.splitlines():
        if "【定向采购】" not in line:
            continue
        if "自选采购" in line and "定向采购" not in line:
            continue
        names = re.findall(r"精英人形「([^」]+)」", line)
        if names:
            return names
    return []


def activity_name(text: str) -> str:
    body = section(text, "新增内容", "全新内容")
    for pat in (r"(?:全新|新增)?(?:限时)?主题活动【([^】]+)】",
                r"(?:全新|新增)限时活动【([^】]+)】",
                r"(?:全新|新增)活动【([^】]+)】"):
        m = re.search(pat, body) or re.search(pat, text)
        if m:
            name = m.group(1).strip()
            # 公告写成「【天命终轨】上篇」时，活动名需带章节后缀
            if not name.endswith(("上篇", "下篇")):
                tail = (re.search(re.escape(f"【{name}】") + r"\s*(上|下)篇", body)
                        or re.search(re.escape(f"【{name}】") + r"\s*(上|下)篇", text))
                if tail:
                    name = f"{name}-{tail.group(1)}篇"
            return name
    return ""


def article_minigames(text: str) -> list[str]:
    return re.findall(r"(?:限时玩法|活动玩法)【([^】]+)】", text)


def pick_option(raw: str, options: list[str]) -> str | None:
    raw = raw.strip()
    raw = OPTION_ALIAS.get(raw, raw)
    if raw in options:
        return raw
    for opt in options:
        base = re.sub(r"\(.*?\)", "", opt)
        if raw == base or raw in opt or base in raw:
            return opt
    return None


# --------------------------------------------------------------------------- #
# Markdown 数据表
# --------------------------------------------------------------------------- #
def parse_table(path: Path, min_cols: int) -> list[list[str]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= min_cols:
            rows.append(cells)
    return rows


def load_dynamics() -> list[dict]:
    out = []
    for cells in parse_table(DATA / "动态.md", 6):
        if not cells[0].isdigit():
            continue
        out.append({
            "opus_id": cells[0],
            "text": cells[1].replace("<br>", "\n").replace("\\~", "~"),
            "link": f"https://www.bilibili.com/opus/{cells[0]}",
            "tags": cells[3],
            "type": cells[4],
            "reg": cells[5],
        })
    return out


def load_videos() -> list[dict]:
    out = []
    for cells in parse_table(DATA / "视频.md", 6):
        if not re.fullmatch(r"BV[0-9A-Za-z]+", cells[0]):
            continue
        out.append({
            "bv": cells[0],
            "title": cells[1],
            "time": cells[2],
            "link": f"https://www.bilibili.com/video/{cells[0]}",
            "type": cells[4],
        })
    return out


# --------------------------------------------------------------------------- #
# 组装
# --------------------------------------------------------------------------- #
def in_window(reg: str, lo: datetime, hi: datetime) -> bool:
    """动态登记时间是否落在版本窗口 [lo, hi) 内（字符串可按字典序比较）。"""
    return lo.strftime("%Y-%m-%d %H:%M") <= reg < hi.strftime("%Y-%m-%d %H:%M")


def find_rerun_link(dyns: list[dict], name: str, lo: datetime, hi: datetime) -> str:
    for d in sorted(dyns, key=lambda x: x["reg"], reverse=True):
        if not in_window(d["reg"], lo, hi):
            continue
        if f"精英人形【{name}】情报回顾" in d["text"] and "定向采购" in d["text"]:
            return d["link"]
    return ""


def find_pool_overview(dyns: list[dict], names: list[str], lo: datetime, hi: datetime) -> str:
    for d in sorted(dyns, key=lambda x: x["reg"], reverse=True):
        if not in_window(d["reg"], lo, hi):
            continue
        if "【定向采购】" in d["text"] and all(n in d["text"] for n in names):
            return d["link"]
    return ""


def find_activity_pv(videos: list[dict], activity: str) -> str:
    base = re.sub(r"[-·]?(?:上|下|初|承)篇.*$", "", activity)
    m = re.search(r"[-·]?(上|下|初|承)篇", activity)
    chapter = m.group(1) if m else ""

    cands = [
        v for v in videos
        if v["type"] == "活动PV" and (activity in v["title"] or (base and base in v["title"]))
    ]
    # 1) 活动全名精确命中
    for v in cands:
        if activity in v["title"]:
            return v["link"]
    # 2) 同名多章节：优先匹配同章节（上篇PV通常标题不带章节后缀）
    if chapter:
        for v in cands:
            if f"{chapter}篇" in v["title"]:
                return v["link"]
        if chapter == "上":
            for v in cands:
                if not re.search(r"[上下初承]篇", v["title"]):
                    return v["link"]
    return cands[0]["link"] if cands else ""


def find_char_pv(videos: list[dict], name: str) -> str:
    for v in videos:
        if v["type"] == "角色PV" and name in v["title"]:
            return v["link"]
    return ""


def find_preview_video(videos: list[dict], version: datetime) -> str:
    """版本前最近一期北兰岛避难所广播（版本前瞻）。"""
    best = None
    for v in videos:
        if "北兰岛" not in v["title"]:
            continue
        try:
            t = datetime.strptime(v["time"][:10], "%Y-%m-%d").replace(tzinfo=TZ)
        except ValueError:
            continue
        if t >= version:
            continue
        if best is None or t > best[0]:
            best = (t, v["link"])
    return best[1] if best else ""


def find_unlock_dynamic(dyns: list[dict], version: datetime) -> str:
    """版本开启后 1~2 天内“版本活动已正式开放”动态，内含本期小活动列表。"""
    lo = version - timedelta(hours=2)
    hi = version + timedelta(days=2)
    for d in sorted(dyns, key=lambda x: x["reg"]):
        if in_window(d["reg"], lo, hi) and "已正式开放" in d["text"]:
            return d["text"]
    return ""


def find_preview_dynamic(dyns: list[dict], version: datetime) -> str:
    """版本开启前的「主题活动开启预告」动态，含本期限时玩法清单。"""
    lo = version - timedelta(days=7)
    hi = version + timedelta(days=1)
    for d in sorted(dyns, key=lambda x: x["reg"], reverse=True):
        if in_window(d["reg"], lo, hi) and d["type"] == "主题活动开启预告":
            return d["text"]
    return ""


def preview_play_items(text: str) -> list[str]:
    """取「✦限时玩法」之后本期的玩法名（忽略后续版本才开放的部分）。"""
    m = re.search(r"✦限时玩法\s*\n(.*?)(?:\n\s*\n|\Z)", text, re.S)
    return re.findall(r"【([^】]+)】", m.group(1)) if m else []


def activity_subitems(text: str) -> tuple[list[str], list[str], list[str]]:
    games, subs, signs = [], [], []
    if not text:
        return games, subs, signs
    for line in text.splitlines():
        if "限时玩法" in line or "小游戏" in line:
            for raw in re.findall(r"【([^】]+)】", line):
                opt = pick_option(raw, GAME_OPTIONS)
                if opt and opt not in games:
                    games.append(opt)
        if "限时活动" in line:
            for raw in re.findall(r"【([^】]+)】", line):
                opt = pick_option(raw, SUB_EVENT_OPTIONS)
                if opt and opt not in subs:
                    subs.append(opt)
        if "签到" in line:
            sig = signin_from_text(line)
            if sig and sig not in signs:
                signs.append(sig)
    return games, subs, signs


def signin_from_text(text: str) -> str | None:
    if "春节" in text:
        return "春节十连"
    if "特许" in text:
        return "特许十连"
    if "专票" in text or "专访许可" in text:
        return "专票十连"
    if "普票" in text:
        return "普票十连"
    if "星曜" in text:
        return "星曜计划"
    if "累计签到" in text or "签到" in text:
        return "战前补给"
    return None


def build(only_versions: set[str] | None = None):
    dyns = load_dynamics()
    videos = load_videos()
    articles = version_articles()

    # 预先求出每个版本的限定UP角色，用于复刻A规则。
    # 只有确实包含新角色/定向采购UP的版本才算“有限定UP的版本”，
    # 纯维护公告、自选采购、特别复刻不能计入，否则会把复刻A回溯算错。
    limited_up_by_idx: list[str] = []
    for _, _, text in articles:
        banners = banner_characters(text)
        chars = new_characters(text)
        if chars:
            limited_up_by_idx.append(banners[0] if banners else chars[0])
        else:
            limited_up_by_idx.append("")

    pool_records, event_records = [], []

    for idx, (date, path, text) in enumerate(articles):
        ds = date.strftime("%Y-%m-%d")
        if only_versions and ds not in only_versions:
            continue
        # 版本窗口：预告动态可能早于版本 1~2 天，角色情报回顾通常在版本后 1 周内
        lo = date - timedelta(days=2)
        hi = (articles[idx + 1][0] if idx + 1 < len(articles) else date + timedelta(days=60))

        link = source_link(text)
        up = new_characters(text)
        banners = banner_characters(text)
        special_reruns = banners if banners and not up else []
        if banners and not special_reruns:
            up_name = banners[0]
            reruns = banners[1:]
        else:
            up_name = "" if special_reruns else (up[0] if up else "")
            reruns = []

        # 复刻A固定为「往前数第3个有限定UP的版本」的限定UP角色；其余复刻为B
        expected_a = ""
        if ds >= A_RULE_START:
            previous_limited = [n for n in limited_up_by_idx[:idx] if n]
            if len(previous_limited) >= 3:
                expected_a = previous_limited[-3]
        a_name = expected_a if expected_a in reruns else (reruns[0] if reruns else "")

        if special_reruns:
            # 有定向采购但本期没有新角色：属于特别复刻/重制复刻，不能当限定UP
            for name in special_reruns:
                pool_records.append({
                    "开始日期": ds,
                    "卡池类型": "特别复刻",
                    "卡池角色": [name],
                    "角色属性": attributes_of([name]),
                    "B站动态": find_rerun_link(dyns, name, lo, hi) or link,
                    "预告视频": "",
                    "角色PV": "",
                    "备注": "",
                })
        elif up_name:
            overview = (find_pool_overview(dyns, banners, lo, hi) if banners else "") or link
            pool_records.append({
                "开始日期": ds,
                "卡池类型": "限定UP",
                "卡池角色": [up_name],
                "角色属性": attributes_of([up_name]),
                "B站动态": overview,
                "预告视频": find_preview_video(videos, date),
                "角色PV": find_char_pv(videos, up_name),
                "备注": "",
            })
            for name in reruns:
                pool_records.append({
                    "开始日期": ds,
                    "卡池类型": "限定复刻A" if name == a_name else "限定复刻B",
                    "卡池角色": [name],
                    "角色属性": attributes_of([name]),
                    "B站动态": find_rerun_link(dyns, name, lo, hi) or overview,
                    "预告视频": "",
                    "角色PV": "",
                    "备注": "",
                })
        # 无定向采购、无新角色的公告（纯停机维护、版本内更新、仅自选采购等）
        # 不生成卡池记录；自选UP由年度 JSON 中的人工维护数据保留。

        # 活动排期
        act = activity_name(text)
        if not act:
            continue
        is_main = bool(re.search(r"[-·]?\s*(?:上|下|初|承)篇", act))
        unlock = find_unlock_dynamic(dyns, date)
        games, subs, signs = activity_subitems(unlock)
        for raw in article_minigames(text):
            opt = pick_option(raw, GAME_OPTIONS)
            if opt and opt not in games:
                games.append(opt)
        # 开启预告里的「✦限时玩法」清单（部分玩法只在预告里出现）
        for raw in preview_play_items(find_preview_dynamic(dyns, date)):
            opt = pick_option(raw, GAME_OPTIONS)
            if opt and opt not in games:
                games.append(opt)
                continue
            opt = pick_option(raw, SUB_EVENT_OPTIONS)
            if opt and opt not in subs:
                subs.append(opt)
        if not signs:
            # 版本公告/说明里的签到信息兜底
            if "累计签到" in text or "签到活动" in text:
                opt = signin_from_text(text)
                if opt:
                    signs.append(opt)

        event_records.append({
            "开始日期": ds,
            "活动名称": act,
            "类型": "主线活动" if is_main else "个人本",
            "维护公告": link,
            "活动PV": find_activity_pv(videos, act),
            "小游戏": games,
            "小活动": subs,
            "签到活动": signs,
            "备注": "",
        })

    return pool_records, event_records


def fix_chapter_pairs(events: list[dict]) -> None:
    """相邻版本出现同名活动时，按惯例补全为 -上篇 / -下篇 并归为主线活动。"""
    for i in range(len(events) - 1):
        a, b = events[i], events[i + 1]
        name = a.get("活动名称", "")
        if not name or name != b.get("活动名称", ""):
            continue
        if name.endswith(("篇", "篇延长")):
            continue
        a["活动名称"] = f"{name}-上篇"
        b["活动名称"] = f"{name}-下篇"
        a["类型"] = b["类型"] = "主线活动"


def write_json(path: Path, sheet: str, sheet_id: str, records: list[dict]):
    payload = {
        "sheet": sheet,
        "file_id": FILE_ID,
        "sheet_id": sheet_id,
        "generated_at": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "records": records,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="生成追放排期 JSON")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--versions", default="", help="只处理指定版本日期，逗号分隔，如 2026-11-03,2026-11-24")
    args = ap.parse_args()

    only = {v.strip() for v in args.versions.split(",") if v.strip()} or None
    pools, events = build(only)
    fix_chapter_pairs(events)
    # 章节后缀是事后补的，活动PV需要按补全后的名称重新匹配
    videos = load_videos()
    for event in events:
        event["活动PV"] = find_activity_pv(videos, event["活动名称"])

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "角色卡池排期.json", "角色卡池排期", SHEET_POOL, pools)
    write_json(out / "活动排期.json", "活动排期", SHEET_EVENT, events)

    attrs = {
        "generated_at": datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "attribute_style": ATTRIBUTE_STYLE,
        "characters": {
            name: {"attribute": attr, "style": ATTRIBUTE_STYLE[attr]}
            for name, attr in sorted(CHARACTER_ATTRIBUTE.items())
        },
    }
    (out / "角色属性.json").write_text(
        json.dumps(attrs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print(f"已生成 {out/'角色卡池排期.json'}（{len(pools)} 条）")
    print(f"已生成 {out/'活动排期.json'}（{len(events)} 条）")
    print(f"已生成 {out/'角色属性.json'}（{len(CHARACTER_ATTRIBUTE)} 个角色）")


if __name__ == "__main__":
    sys.exit(main())
