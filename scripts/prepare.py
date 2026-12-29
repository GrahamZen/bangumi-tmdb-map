"""从 Bangumi 官方数据导出挑出本轮要匹配的动画条目, 生成匹配器 (runner/BgmTmdbMapRunner.kt) 的输入.

输出到 --work 目录:
  anime.jsonl      全部动画条目的概要 (合成关联接口时给出关联条目的名字; 核对页面展示的 Bangumi 信息)
  relations.jsonl  动画条目之间的关联, 每条目一行, 按 (order, id) 排好 (与接口顺序一致)
  jobs.jsonl       本轮任务, 按优先级排序; 每行自带匹配所需的全部输入与输入指纹
  plan.json        本轮各类任务的数量
"""
import argparse
import datetime
import glob
import hashlib
import io
import json
import os
import re
import sys
import zipfile

from common import ANIME, PLATFORMS, gone_refs, load_logos, load_overrides, load_state, parse_infobox, popularity

EPISODE_CAP = 3000  # 与 app 取分集的上限一致 (EpisodeService.MAX_EPISODES)
# app 的分集列表 (详情页、hero 对剧照用的就是它) 只有这几种 Bangumi 分集类型: 本篇 0、特别篇 1.
# GetEpisodeTypeFiltersUseCaseImpl 默认只给 MainStory / SP / OVA / OAD, Bangumi 的类型只映射得出前两种;
# 「其他」(6) 在 app 里没有类型, 按类型筛选时也不在内. OP / ED / 预告 / MAD 交给匹配器会和 app 对出不同的结果:
# 全季同一天上线的作品按「当天第几集」对位, 它们占掉位置, 正片整体后移.
APP_EPISODE_TYPES = {0, 1}
RECENT_EPISODE_DAYS = 30  # 播出多少天内的集还没对上 TMDB 就每天重跑
CONTINUATION_RE = re.compile(r"^S\d+E\d+$")
MAIN_TOKEN_RE = re.compile(r"^(\d+(?:\.\d+)?)(?:-(\d+))?:S\d+E\d+$")
HASH_KEYS = {"别名", "上映年度", "上映日期", "其他上映日期", "其他上映年度", "放送开始"}


def open_member(zf, name):
    return io.TextIOWrapper(zf.open(name), encoding="utf-8")


def input_hash(subject, infobox, episodes, today):
    """影响匹配结果的 Bangumi 侧输入. 变了就重跑 (连载中的番每播一集, 最新已播日期都会变)."""
    relevant = [item for item in infobox if item["key"] in HASH_KEYS]
    aired = [e["airdate"] for e in episodes if e["airdate"] and e["airdate"] <= today]
    payload = json.dumps(
        [subject["name"], subject["name_cn"], subject.get("date") or "", relevant,
         [e["name"] for e in episodes], max(aired) if aired else ""],
        ensure_ascii=False, sort_keys=True,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:12]


def app_episodes(raw):
    """一个条目交给匹配器的分集: 只留 app 列得出来的类型 (见 APP_EPISODE_TYPES), 按 (类型, 集号, id) 排, 至多 EPISODE_CAP 集.

    raw 是 (type, sort, id, name, airdate, name_cn) 元组的列表."""
    return [{"id": eid, "type": etype, "sort": esort, "name": name, "nameCN": name_cn, "airdate": airdate}
            for etype, esort, eid, name, airdate, name_cn in sorted(raw) if etype in APP_EPISODE_TYPES][:EPISODE_CAP]


def days_between(a, b):
    return (datetime.date.fromisoformat(b) - datetime.date.fromisoformat(a)).days


def episode_specs(map_path) -> dict:
    """对应表里自动匹配、有逐集编码的条目 → 编码. 没有编码的由 app 自己按日期对集, 不用管."""
    result = {}
    if not os.path.isfile(map_path):
        return result
    with open(map_path, encoding="utf-8") as f:
        for line in f:
            cols = line.rstrip("\n").split("\t")
            if len(cols) > 5 and cols[0].isdigit() and cols[4] == "auto" and cols[5]:
                result[int(cols[0])] = cols[5]
    return result


def has_unmapped_recent_episode(spec, episodes, today) -> bool:
    """最近 RECENT_EPISODE_DAYS 天播出的本篇里, 有没有逐集编码 (写法见 runner 的 encodeEpisodeMap) 没写到的.

    匹配多半在播出当天就跑, 那时 TMDB 常常还没登这一集; 之后 Bangumi 这边不再变 (完结的最后一集、一次放出很多集的),
    只看指纹就等不到重跑. 编码是一对一接续 (`S3E1`) 时后面的集都算写到了.
    """
    covered = set()
    for token in spec.split():
        if CONTINUATION_RE.match(token):
            return False
        m = MAIN_TOKEN_RE.match(token)
        if m:
            first, last = m.groups()
            covered.update([float(first)] if last is None else map(float, range(int(first), int(last) + 1)))
    since = (datetime.date.fromisoformat(today) - datetime.timedelta(days=RECENT_EPISODE_DAYS)).isoformat()
    return any(e["type"] == 0 and since <= e["airdate"] <= today and e["sort"] not in covered for e in episodes)


def due_bucket(state_row, new_hash, subject_date, today, subject_id, unmapped=False):
    """返回优先级 (越小越先), 不到期返回 None. unmapped 见 [has_unmapped_recent_episode]."""
    if state_row is None:
        return 0
    # status 为 manual 却走到这里 = 人工修正刚被撤掉, 按输入变了重跑
    if state_row["hash"] != new_hash or state_row["status"] == "manual":
        return 1
    since = days_between(state_row["checked"], today)
    status = state_row["status"]
    if status == "err":
        return 3 if state_row["fails"] < 3 or since >= 28 else None
    if status == "miss":
        recent = not subject_date or days_between(subject_date, today) <= 548
        return 4 if since >= (7 if recent else 91) else None
    if unmapped:
        return 2
    # hit: TMDB 条款要求缓存不超过 6 个月; 按 id 错开, 免得同一周集中重验
    return 5 if since >= 120 + subject_id % 45 else None


def outdated_records(site):
    """自动结果还是旧格式的条目要重跑: 没有 stillsSource 字段 (那时对应表的分集数据列另有含义),
    或没有 episodes 字段 (还没算每一集对应 TMDB 第几季第几集)."""
    ids = set()
    for path in glob.glob(os.path.join(site, "data", "s", "*.json")):
        with open(path, encoding="utf-8") as f:
            for sid, rec in json.load(f).items():
                auto = rec.get("auto")
                if auto is not None and ("stillsSource" not in auto or "episodes" not in auto):
                    ids.add(int(sid))
    return ids


def gone_backdrop_subjects(map_path, logos, state) -> set:
    """背景图条目在 TMDB 上已经没了 (logos.py 查到 404, 见 [gone_refs]) 的条目, 且是上次匹配之后才发现的 —— 要重新匹配.

    重新匹配后 checked 晚于发现的日期, 不再算; 匹配器仍落在同一个条目 (TMDB 搜索还没下架它) 也不会天天重跑, 等 logos.py 14 天后再查.
    """
    gone = gone_refs(logos)
    if not gone or not os.path.isfile(map_path):
        return set()
    subjects = set()
    with open(map_path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("#") or not line.strip():
                continue
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 2 or cols[1] not in gone or not cols[0].isdigit():
                continue
            sid = int(cols[0])
            row = state.get(sid)
            if row is None or row["checked"] <= gone[cols[1]]:
                subjects.add(sid)
    return subjects


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dump", required=True, help="Bangumi Archive 的 zip")
    ap.add_argument("--state", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--overrides", default="overrides", help="人工修正目录; 有修正的条目不跑")
    ap.add_argument("--site", default="docs", help="核对页面目录 (读条目记录, 找出旧格式的结果)")
    ap.add_argument("--map", default="map/bgm-tmdb.tsv", help="对应表 (找背景图条目已经没了的)")
    ap.add_argument("--logos", default="state/logos.tsv", help="logos.py 的结果 (哪些 TMDB 条目已经没了)")
    ap.add_argument("--today", default=datetime.datetime.now(datetime.timezone.utc).date().isoformat())
    ap.add_argument("--max-jobs", type=int, default=20000)
    ap.add_argument("--ids", help="只跑这些条目 (逗号分隔), 忽略到期规则; 调试用")
    ap.add_argument("--force", action="store_true", help="全部 (人工修正的除外) 都算到期; 匹配器或表的格式变了时整体重跑")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    only = {int(x) for x in args.ids.split(",")} if args.ids else None
    os.makedirs(args.work, exist_ok=True)

    state = load_state(args.state)
    manual = set(load_overrides(args.overrides)[0])
    outdated = outdated_records(args.site)
    gone = gone_backdrop_subjects(args.map, load_logos(args.logos), state)
    specs = episode_specs(args.map)
    if gone:
        print(f"背景图条目在 TMDB 上已经没了, 重新匹配: {len(gone)} 条")
    subjects = {}
    with zipfile.ZipFile(args.dump) as zf:
        with open_member(zf, "subject.jsonlines") as f:
            for line in f:
                s = json.loads(line)
                if s["type"] == ANIME:
                    subjects[s["id"]] = s
        relations = {}
        with open_member(zf, "subject-relations.jsonlines") as f:
            for line in f:
                r = json.loads(line)
                if r["subject_id"] in subjects and r["related_subject_id"] in subjects:
                    relations.setdefault(r["subject_id"], []).append(
                        (r["order"], r["related_subject_id"], r["relation_type"]))
        episodes = {}
        with open_member(zf, "episode.jsonlines") as f:
            for line in f:
                e = json.loads(line)
                if e["subject_id"] in subjects:
                    episodes.setdefault(e["subject_id"], []).append(
                        (e.get("type", 0), float(e.get("sort") or 0), e["id"], e.get("name") or "", e.get("airdate") or "",
                         e.get("name_cn") or ""))

    candidates = []
    for sid, s in subjects.items():
        infobox = parse_infobox(s.get("infobox") or "")
        eps = app_episodes(episodes.get(sid, []))
        h = input_hash(s, infobox, eps, args.today)
        if sid in manual:
            continue
        if only is not None:
            if sid not in only:
                continue
            bucket = 0
        elif args.force:
            bucket = 0
        elif sid in outdated or sid in gone:
            bucket = 1
        else:
            unmapped = sid in specs and has_unmapped_recent_episode(specs[sid], eps, args.today)
            bucket = due_bucket(state.get(sid), h, s.get("date") or "", args.today, sid, unmapped)
            if bucket is None:
                continue
        candidates.append((bucket, -popularity(s), sid, infobox, eps, h))
    candidates.sort(key=lambda c: (c[0], c[1], c[2]))
    candidates = candidates[:args.max_jobs]

    with open(f"{args.work}/anime.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for sid, s in subjects.items():
            infobox = parse_infobox(s.get("infobox") or "")
            aliases = [v["v"] for item in infobox if item["key"] == "别名" for v in item["values"] if v["v"].strip()]
            f.write(json.dumps({
                "id": sid, "name": s["name"], "nameCN": s["name_cn"], "date": s.get("date") or "",
                "eps": sum(1 for e in episodes.get(sid, []) if e[0] == 0),
                "nsfw": bool(s.get("nsfw")), "pop": popularity(s),
                "platform": PLATFORMS.get(s.get("platform"), str(s.get("platform"))),
                "aliases": aliases[:10],
                "score": s.get("score") or None, "rank": s.get("rank") or None,
                "tags": [t["name"] for t in (s.get("tags") or [])[:8]],
                "meta": s.get("meta_tags") or [],
            }, ensure_ascii=False) + "\n")
    with open(f"{args.work}/relations.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for sid, rows in relations.items():
            rows.sort()
            f.write(json.dumps({"id": sid, "rel": [[rid, rtype, order] for order, rid, rtype in rows]}) + "\n")
    buckets = {}
    with open(f"{args.work}/jobs.jsonl", "w", encoding="utf-8", newline="\n") as f:
        for bucket, _, sid, infobox, eps, h in candidates:
            s = subjects[sid]
            buckets[bucket] = buckets.get(bucket, 0) + 1
            f.write(json.dumps({"id": sid, "name": s["name"], "nameCN": s["name_cn"], "date": s.get("date") or "",
                                "nsfw": bool(s.get("nsfw")), "infobox": infobox, "episodes": eps, "hash": h},
                               ensure_ascii=False) + "\n")
    names = {0: "new", 1: "changed", 2: "unmapped_episode", 3: "retry_error", 4: "retry_miss", 5: "reverify"}
    plan = {"today": args.today, "anime": len(subjects), "jobs": len(candidates),
            "by_reason": {names[b]: n for b, n in sorted(buckets.items())}}
    with open(f"{args.work}/plan.json", "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False, indent=2)
    print(json.dumps(plan, ensure_ascii=False))


if __name__ == "__main__":
    main()
