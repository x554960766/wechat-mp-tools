"""Validated, deterministic per-author selection. No network or application state."""
from datetime import datetime, timedelta
import math

METRICS = {"likes": "digg_count", "collect": "collect_count", "play": "play_count"}
LABELS = {"likes": "点赞", "collect": "收藏", "play": "播放"}


class RuleError(ValueError):
    pass


def integer(value, name, minimum=0, maximum=1000000000000):
    if isinstance(value, bool):
        raise RuleError(f"{name}须为整数")
    try:
        number = int(value)
    except (ValueError, TypeError, OverflowError):
        raise RuleError(f"{name}须为整数")
    if str(number) != str(value).strip() or not minimum <= number <= maximum:
        raise RuleError(f"{name}须为 {minimum} 至 {maximum} 的整数")
    return number


def normalize_rules(raw=None, now=None):
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise RuleError("下载规则格式错误")
    now = float(now if now is not None else datetime.now().timestamp())
    sort = raw.get("sort", "latest")
    if sort not in ("latest", *METRICS):
        raise RuleError("未知排序方式")
    limit = raw.get("limit")
    limit = None if limit in (None, "", "all") else integer(limit, "数量", 1, 100000)
    flags = {}
    for key in ("videos", "images", "text"):
        value = raw.get(key, key != "text")
        if not isinstance(value, bool):
            raise RuleError("保存内容须为勾选状态")
        flags[key] = value
    if not any(flags.values()):
        raise RuleError("请至少选择一种保存内容")
    days = raw.get("days")
    start, end = raw.get("start_date", ""), raw.get("end_date", "")
    after, before, before_exclusive = None, now, False
    if days not in (None, "", "all"):
        days = integer(days, "天数", 1, 36500)
        if days not in (7, 30, 365):
            raise RuleError("请选择近 7、30、365 天，或自定义日期")
        after = now - days * 86400
    else:
        days = None
    if start or end:
        if days:
            raise RuleError("相对时间和自定义日期不能同时设置")
        if not start or not end:
            raise RuleError("请填写完整的起止日期")
        try:
            first = datetime.strptime(start, "%Y-%m-%d")
            last = datetime.strptime(end, "%Y-%m-%d") + timedelta(days=1)
        except (ValueError, TypeError):
            raise RuleError("日期格式应为 YYYY-MM-DD")
        if first >= last:
            raise RuleError("开始日期不能晚于结束日期")
        after, before = first.timestamp(), min(last.timestamp(), now)
        before_exclusive = last.timestamp() <= now
        if after > before:
            raise RuleError("开始日期不能在未来")
    thresholds = raw.get("thresholds") or {}
    if not isinstance(thresholds, dict) or set(thresholds) - set(METRICS):
        raise RuleError("未知热门门槛")
    thresholds = {key: integer(value, LABELS[key] + "门槛") for key, value in thresholds.items()
                  if value not in (None, "")}
    folder_option = {}
    if "use_folders" in raw:
        if not isinstance(raw["use_folders"], bool):
            raise RuleError("文件夹选项须为勾选状态")
        folder_option["use_folders"] = raw["use_folders"]
    return {"sort": sort, "limit": limit, **flags, **folder_option, "days": days,
            "start_date": start or "", "end_date": end or "", "after": after,
            "before": before, "before_exclusive": before_exclusive, "thresholds": thresholds, "snapshot_at": now}


def content_kind(item):
    images = item.get("images") or item.get("imagesList") or item.get("imgList")
    post = item.get("image_post_info") or item.get("imagePostInfo") or {}
    if images or (isinstance(post, dict) and (post.get("images") or post.get("imagesList"))):
        return "image"
    # An inaccessible image list must not be misclassified as a video.
    if item.get("aweme_type", item.get("awemeType")) in (68, 150):
        return "image"
    return "video"


def metric_value(item, metric):
    stats = item.get("statistics") or {}
    field = METRICS[metric]
    camel = {"likes": "diggCount", "collect": "collectCount", "play": "playCount"}[metric]
    raw = stats.get(field, stats.get(camel)) if isinstance(stats, dict) else None
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(raw)
    except (ValueError, TypeError, OverflowError):
        return None
    if value < 0 or str(value) != str(raw).strip():
        return None
    # Public feeds often carry a placeholder 0 for private play statistics.
    if metric == "play" and value == 0:
        return None
    return value


def select_items(items, rules):
    """Fail closed if a requested ranking cannot cover the entire candidate set."""
    candidates, seen = [], set()
    for item in items:
        item_id = str(item.get("aweme_id") or item.get("awemeId") or "")
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        kind = content_kind(item)
        only_text = rules["text"] and not rules["videos"] and not rules["images"]
        if not only_text and not rules["images" if kind == "image" else "videos"]:
            continue
        raw_time = item.get("create_time", item.get("createTime"))
        try:
            published = float(raw_time)
            if not math.isfinite(published) or published <= 0:
                raise ValueError()
        except (ValueError, TypeError):
            raise RuleError("部分作品缺少有效发布时间，无法可靠限定范围或排名；未开始下载")
        if rules["after"] is not None and published < rules["after"]:
            continue
        if published > rules["before"] or (rules.get("before_exclusive") and published == rules["before"]):
            continue
        candidates.append((item, item_id, published))
    coverage = {}
    metric_values = {}
    for metric in METRICS:
        values = {item_id: metric_value(item, metric) for item, item_id, _ in candidates}
        # A collection field that is zero across an entire public response may be withheld.
        if metric == "collect" and values and not any(v is not None and v > 0 for v in values.values()):
            values = {key: None for key in values}
        available = sum(value is not None for value in values.values())
        coverage[metric] = {"available": available, "total": len(candidates)}
        metric_values[metric] = values
    required = set(rules["thresholds"])
    if rules["sort"] in METRICS:
        required.add(rules["sort"])
    for metric in sorted(required):
        c = coverage[metric]
        if c["available"] != c["total"]:
            error = RuleError(f"{LABELS[metric]}数据仅 {c['available']}/{c['total']} 条可用，无法完整筛选排名；请更换指标后重新添加任务")
            error.coverage = coverage
            raise error
    candidates = [(item, item_id, published) for item, item_id, published in candidates
                  if all(metric_values[m][item_id] >= minimum for m, minimum in rules["thresholds"].items())]
    metric = rules["sort"]
    candidates.sort(key=lambda entry: ((metric_values[metric][entry[1]] if metric in METRICS else entry[2]), entry[2], entry[1]), reverse=True)
    if rules["limit"] is not None:
        candidates = candidates[:rules["limit"]]
    return [item for item, _, _ in candidates], coverage
