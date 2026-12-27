#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""基于本地 md 数据源重新生成按年份分组的角色卡池排期 JSON。

数据来源（均在本地，无需网络）：
  - data/专栏详情/*版本更新公告.md   版本日期、新增角色、定向采购（识别新卡池）
  - data/schedule/character-{年份}.json  已有排期（权威，含手工维护的链接）
  - data/视频.md                      角色PV / 北兰岛广播 / 前瞻特别节目录像
  - data/动态.md                      角色情报回顾定向采购动态

职责：
  1. 从版本公告识别所有卡池（复用 sync_schedule 的推导规则），
     与现有年份文件合并——已有记录保留链接，新卡池自动追加；
  2. 用最新动态/视频 md 补齐缺失的链接（预告视频/角色PV/B站动态）；
  3. 按年份写回 character-{年份}.json。

输出：
  - data/schedule/character-{年份}.json  按开始日期年份拆分（周年下半角色归到周年举办年份）

用法：
  python scripts/build_character.py            # 全量重建所有年份文件
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import sync_schedule  # noqa: E402

DATA = ROOT / "data"
SCHEDULE = DATA / "schedule"

TZ = timezone(timedelta(hours=8))
MAX_GAP_DAYS = 14
# 常规限定UP衔接规则：上一个限定UP的结束日期 = 下一个限定UP的开始日期
# （历史验证 49 对中 48 对完全同日衔接，仅威玛西娜->刘易斯有版本空窗）

# 周年版本下半角色：实装在下一年 1 月，归到周年举办年份
# (开始日期, 角色名) -> 归属年份
ANNIVERSARY_LATE = {
    ("2027-01-05", "江小爱"): "2026",  # 三周年下篇
}

# 开服首两条（2023-12）归入 2024 年文件（无 2023 文件）
EARLY_MERGE_YEAR = "2024"


# --------------------------------------------------------------------------- #
# 解析本地 md 表
# --------------------------------------------------------------------------- #
def parse_video_table() -> list[dict]:
    out = []
    path = DATA / "视频.md"
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| BV"):
            continue
        cells = [c.strip() for c in line.split("|")]
        if len(cells) < 7:
            continue
        bv = cells[1]
        if not re.fullmatch(r"BV[0-9A-Za-z]+", bv):
            continue
        out.append({"bv": bv, "title": cells[2], "time": cells[3][:10],
                    "link": f"https://www.bilibili.com/video/{bv}", "type": cells[5]})
    return out


def parse_dynamic_table() -> list[dict]:
    out = []
    path = DATA / "动态.md"
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| ") or "| [打开动态](" not in line:
            continue
        cells = [c.strip() for c in line.split("|")]
        if len(cells) < 7:
            continue
        m = re.search(r"https://www\.bilibili\.com/opus/\d+", cells[3])
        out.append({"text": cells[2].replace("<br>", "\n"),
                    "link": m.group(0) if m else "", "reg": cells[6][:10]})
    return out


# --------------------------------------------------------------------------- #
# 链接匹配
# --------------------------------------------------------------------------- #
def days_between(video_date: str, start_date: str) -> int:
    a = datetime.strptime(video_date, "%Y-%m-%d").replace(tzinfo=TZ)
    b = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=TZ)
    return (b - a).days


def find_char_pv(videos: list[dict], name: str) -> str:
    for v in videos:
        if v["type"] == "角色PV" and name and name in v["title"]:
            return v["link"]
    return ""


def find_event_previews(videos: list[dict]) -> list[dict]:
    """扫描所有大活动「前瞻特别节目录像」，返回前瞻视频列表。

    特征：标题含「前瞻特别节目」（排除角色实机前瞻）。
    返回 [{time, link, event}]，按时间升序。
    """
    out = []
    for v in videos:
        if "前瞻特别节目" not in v["title"]:
            continue
        if "角色实机" in v["title"]:
            continue
        m = re.search(r"【(.+?)】", v["title"])
        event = m.group(1) if m else v["title"][:20]
        out.append({"time": v["time"], "link": v["link"], "event": event})
    out.sort(key=lambda x: x["time"])
    return out


def build_preview_map(videos: list[dict], pools: list[dict]) -> dict[str, str]:
    """预构建大活动上下篇映射：{startDate -> 前瞻节目链接}。

    对每个前瞻节目录像：
    1. 找发布日后30天内开池的限定UP（最近的一个）作为上篇
    2. 找上篇endDate衔接的下一个限定UP作为下篇
    3. 上下篇共用该前瞻节目链接
    """
    previews = find_event_previews(videos)
    mapping: dict[str, str] = {}
    used: set[str] = set()
    for ep in previews:
        best = None
        for p in pools:
            if p.get("poolType") != "限定UP" or not p.get("startDate"):
                continue
            if p["startDate"] in used:
                continue
            gap = days_between(ep["time"], p["startDate"])
            if 0 <= gap <= 30:
                if best is None or gap < best[0]:
                    best = (gap, p)
        if best:
            upper = best[1]
            mapping[upper["startDate"]] = ep["link"]
            used.add(upper["startDate"])
            # 找衔接下篇
            for p in pools:
                if p.get("poolType") != "限定UP" or not p.get("endDate"):
                    continue
                if p["startDate"] in used:
                    continue
                if p["startDate"] == upper.get("endDate"):
                    mapping[p["startDate"]] = ep["link"]
                    used.add(p["startDate"])
                    break
    return mapping


def find_preview(videos: list[dict], start: str, preview_map: dict[str, str] | None = None) -> str:
    """匹配限定UP的预告视频。

    优先级：
    1. 大活动前瞻（preview_map 预构建映射）
    2. 14天内的「活动PV/宣传PV/介绍PV」
    3. 兜底：14天内的北兰岛广播
    """
    # ① 大活动前瞻节目
    if preview_map and start in preview_map:
        return preview_map[start]

    # ② 14天内活动PV
    best = None
    for v in videos:
        if v["time"] > start:
            continue
        is_event_pv = (
            v["type"] == "活动PV"
            or "宣传PV" in v["title"]
            or "介绍PV" in v["title"]
        )
        if not is_event_pv:
            continue
        gap = days_between(v["time"], start)
        if gap < 0 or gap > MAX_GAP_DAYS:
            continue
        if best is None or gap < best[0]:
            best = (gap, v)
    if best:
        return best[1]["link"]

    # ③ 兜底：14天内北兰岛广播
    best = None
    for v in videos:
        if "北兰岛" not in v["title"]:
            continue
        gap = days_between(v["time"], start)
        if gap < 0 or gap > MAX_GAP_DAYS:
            continue
        if best is None or gap < best[0]:
            best = (gap, v)
    return best[1]["link"] if best else ""


def find_rerun_dynamic(dyns: list[dict], name: str, start: str) -> str:
    for d in dyns:
        if d["reg"] < start:
            continue
        if f"精英人形【{name}】情报回顾" in d["text"] and "定向采购" in d["text"]:
            return d["link"]
    return ""


def extract_char_pv_name(title: str) -> str:
    """从角色PV标题提取角色名。
    形如：「...」——《少女前线2：追放》XXX角色PV公开
    """
    m = re.search(r"《少女前线2：追放》(.+?)角色PV公开", title)
    if m:
        return m[1].strip()
    return ""


def collect_dynamic_known(dyns: list[dict]) -> dict[str, str]:
    """从动态收集「角色名 -> 情报回顾动态链接」。"""
    known: dict[str, str] = {}
    for d in dyns:
        m = re.search(r"精英人形【(.+?)】情报回顾", d["text"])
        if m and "定向采购" in d["text"]:
            known.setdefault(m[1].strip(), d["link"])
    return known


# --------------------------------------------------------------------------- #
# 年份分组
# --------------------------------------------------------------------------- #
def group_year(start: str, names: list[str]) -> str:
    for name in names:
        key = (start, name)
        if key in ANNIVERSARY_LATE:
            return ANNIVERSARY_LATE[key]
    y = start[:4]
    if y == "2023":
        return EARLY_MERGE_YEAR
    return y


def rec_key(start: str, ctype: str, names: list[str]) -> str:
    return f"{start}|{ctype}|{','.join(names)}"


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
# 字段名映射：中文 -> 英文
FIELD_MAP = {
    "卡池角色": "characters",
    "开始日期": "startDate",
    "结束日期": "endDate",
    "卡池类型": "poolType",
    "B站动态": "bilibiliPost",
    "预告视频": "previewVideo",
    "角色PV": "characterPV",
}


def to_en(rec: dict) -> dict:
    """把一条记录的中文字段名转为英文。"""
    out = {}
    for k, v in rec.items():
        out[FIELD_MAP.get(k, k)] = v
    return out


def load_existing() -> dict[str, dict]:
    """读现有年份文件，返回 {rec_key: record}（英文字段）。"""
    existing: dict[str, dict] = {}
    for path in sorted(SCHEDULE.glob("character-*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"跳过 {path.name}: {e}", file=sys.stderr)
            continue
        for rec in data.get("records", []):
            rec = to_en(rec)
            key = rec_key(rec.get("startDate", ""), rec.get("poolType", ""),
                          rec.get("characters", []))
            existing[key] = rec
    return existing


def derive_pools() -> list[dict]:
    """从版本公告推导全部卡池（sync_schedule.build），统一为英文字段结构。"""
    pools, _events = sync_schedule.build()
    out = []
    for p in pools:
        out.append({
            "characters": p.get("卡池角色", []),
            "startDate": p.get("开始日期", ""),
            "endDate": "",  # 由公式/规则算，下面补
            "poolType": p.get("卡池类型", ""),
            "bilibiliPost": p.get("B站动态", ""),
            "previewVideo": p.get("预告视频", ""),
            "characterPV": p.get("角色PV", ""),
        })
    return out


def expected_end(start: str, ctype: str) -> str:
    base = datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=TZ)
    if ctype == "自选UP":
        days = 42
    elif ctype == "特别复刻":
        days = 14
    else:
        days = 21
    return (base + timedelta(days=days)).strftime("%Y-%m-%d")


def build() -> dict:
    existing = load_existing()
    print(f"现有年份文件记录 {len(existing)} 条", flush=True)

    derived = derive_pools()
    print(f"版本公告推导卡池 {len(derived)} 条", flush=True)

    videos = parse_video_table()
    dyns = parse_dynamic_table()
    print(f"视频 {len(videos)} 条，动态 {len(dyns)} 条", flush=True)

    merged: list[dict] = []
    seen_keys: set[str] = set()
    added = 0
    corrected = 0

    # 先构建「角色名 -> 现有记录列表」索引，用于匹配公告未到时建的占位记录。
    # 绝不能用不同年份/不同类型的历史正式记录充当占位记录（例如 2024 绛雨被 2025 特别复刻覆盖）。
    by_name: dict[str, list[dict]] = {}
    for key, r in existing.items():
        for n in r.get("characters", []):
            by_name.setdefault(n, []).append(r)

    consumed_keys: set[str] = set()
    for d in derived:
        key = rec_key(d["startDate"], d["poolType"], d["characters"])
        seen_keys.add(key)
        if key in existing:
            # 已有：保留现有链接（人工维护），仅补结束日期
            r = dict(existing[key])
            if not r.get("endDate"):
                r["endDate"] = expected_end(r["startDate"], r["poolType"])
        else:
            # 新卡池：先看是否有同角色名、同卡池类型且日期相近的占位记录
            name = d["characters"][0] if d["characters"] else ""
            placeholder = None
            for cand in by_name.get(name, []):
                if cand.get("poolType") != d.get("poolType"):
                    continue
                old_start = cand.get("startDate", "")
                if not old_start or not d.get("startDate"):
                    continue
                if old_start[:4] != d["startDate"][:4]:
                    continue
                try:
                    gap = abs((datetime.strptime(d["startDate"], "%Y-%m-%d")
                               - datetime.strptime(old_start, "%Y-%m-%d")).days)
                except ValueError:
                    continue
                if gap <= 60:
                    placeholder = cand
                    break
            if placeholder:
                # 复核：用公告真实日期替换推断日期，保留占位时已填的链接
                r = dict(placeholder)
                old_start = r["startDate"]
                consumed_keys.add(rec_key(old_start, r.get("poolType", ""), r.get("characters", [])))
                by_name[name] = [x for x in by_name[name] if x is not placeholder]
                r["startDate"] = d["startDate"]
                r["poolType"] = d["poolType"]
                r["endDate"] = expected_end(d["startDate"], d["poolType"])
                corrected += 1
                print(f"  [复核] {name}: {old_start} → {d['startDate']}（公告确认）", flush=True)
            else:
                r = d
                r["endDate"] = expected_end(d["startDate"], d["poolType"])
                added += 1
                print(f"  [新增] {d['startDate']} {d['poolType']} {','.join(d['characters'])}", flush=True)
        merged.append(r)

    # 现有文件里有、但版本公告已推导不出、也未被复核或占位替换的记录，原样保留
    for key, r in existing.items():
        if key in seen_keys or key in consumed_keys:
            continue
        if not r.get("endDate"):
            r = dict(r)
            r["endDate"] = expected_end(r["startDate"], r["poolType"])
        merged.append(dict(r))
        print(f"  [保留] {r['startDate']} {r['poolType']} {','.join(r['characters'])}（版本公告未覆盖）", flush=True)

    # ------------------------------------------------------------------ #
    # 从动态/视频识别「未收录新角色」（动态/视频先于版本公告发出）
    # 公告未到前先建占位记录：填好已知的角色PV/情报回顾动态，日期留空
    # ------------------------------------------------------------------ #
    known_names: set[str] = set()
    for r in merged:
        for n in r.get("characters", []):
            known_names.add(n)

    dyn_known = collect_dynamic_known(dyns)   # 角色名 -> 情报回顾动态链接
    pv_known: dict[str, str] = {}             # 角色名 -> 角色PV链接
    pv_date: dict[str, str] = {}              # 角色名 -> 角色PV发布日期
    for v in videos:
        if v["type"] != "角色PV":
            continue
        cn = extract_char_pv_name(v["title"])
        if cn:
            pv_known.setdefault(cn, v["link"])
            pv_date.setdefault(cn, v["time"])

    # 推断锚点：最新一个「已确定」限定UP的结束日期（新UP开始日 = 该结束日）
    latest_limited_end = ""
    for r in merged:
        if r["poolType"] == "限定UP" and r["startDate"] and r["endDate"]:
            if r["endDate"] > latest_limited_end:
                latest_limited_end = r["endDate"]

    pre_added = 0
    for name in sorted(set(list(dyn_known.keys()) + list(pv_known.keys()))):
        if name in known_names:
            continue
        # 该角色的PV/动态已发，但年份文件尚未收录（公告未到）
        # 按衔接规则推断：开始日 = 最新限定UP结束日；结束日 = 开始日+21天
        est_start = latest_limited_end
        est_end = expected_end(est_start, "限定UP") if est_start else ""
        placeholder = {
            "characters": [name],
            "startDate": est_start,
            "endDate": est_end,
            "poolType": "限定UP",   # 占位默认值，公告到后复核修正
            "bilibiliPost": dyn_known.get(name, ""),
            "previewVideo": "",
            "characterPV": pv_known.get(name, ""),
        }
        merged.append(placeholder)
        pre_added += 1
        print(f"  [占位] {name}（推断开始日={est_start or '?'}，等待版本公告复核）", flush=True)

    # 补齐链接
    filled = 0
    preview_map = build_preview_map(videos, merged)  # 预构建大活动上下篇映射
    for r in merged:
        start = r["startDate"]
        ctype = r["poolType"]
        names = r["characters"]
        name = names[0] if names else ""
        # 仅限定UP补齐活动预告/角色PV；常驻UP不能套用限定UP的版本活动PV匹配
        is_up = ctype == "限定UP"

        if not is_up and not r.get("bilibiliPost") and name:
            link = find_rerun_dynamic(dyns, name, start)
            if link:
                r["bilibiliPost"] = link
                filled += 1

        if is_up:
            pv = find_preview(videos, start, preview_map)
            if pv and not r.get("previewVideo"):
                r["previewVideo"] = pv
                filled += 1
            if name and not r.get("characterPV"):
                cpv = find_char_pv(videos, name)
                if cpv:
                    r["characterPV"] = cpv
                    filled += 1

    # 排序：日期为空的占位记录排最后
    type_order = {"限定UP": 0, "限定复刻A": 1, "限定复刻B": 2, "常驻UP": 3, "自选UP": 4, "特别复刻": 5}
    merged.sort(key=lambda r: (
        r["startDate"] or "9999-99-99",
        type_order.get(r["poolType"], 99),
    ))

    # 按年份分组：日期为空的占位记录归入「待定」桶（不写入年份文件，等公告补日期）
    groups: dict[str, list[dict]] = {}
    pending: list[dict] = []
    for r in merged:
        if not r["startDate"]:
            pending.append(r)
            continue
        gy = group_year(r["startDate"], r["characters"])
        groups.setdefault(gy, []).append(r)

    if pending:
        print(f"待公告补日期的占位记录 {len(pending)} 条：",
              ", ".join(r["characters"][0] for r in pending), flush=True)

    print(f"新增卡池 {added} 条，复核修正 {corrected} 条，提前占位 {pre_added} 条，补齐链接 {filled} 处", flush=True)
    return {"groups": groups, "total": len(merged)}


def main():
    result = build()
    now = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")

    years = sorted(y for y in result["groups"] if y >= "2024")
    written = []
    for y in years:
        recs = result["groups"][y]
        limited_up = sum(1 for r in recs if r.get("poolType") == "限定UP")
        payload = {
            "year": int(y),
            "totalPools": len(recs),
            "limitedUpCount": limited_up,
            "records": recs,
        }
        path = SCHEDULE / f"character-{y}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(f"{path.name} ({len(recs)}条)")

    print("已生成:", ", ".join(written), flush=True)
    print(f"总记录 {result['total']} 条", flush=True)


if __name__ == "__main__":
    main()
