"""ESA corrected event-wise core, adapted from ESAScores (MIT).

Reference: kplabs-pl/ESA-ADB commit 27ecde187aa631512cf38a4508474b01ebeb1eda.
See THIRD_PARTY_LICENSES.md. No time-grid expansion or one-to-one matching.
"""
from collections import defaultdict
from statistics import fmean

import portion as P

from datasets import CATEGORIES, DEFAULT_CATEGORY, DataError, iso

REFERENCE = "kplabs-pl/ESA-ADB@27ecde187aa631512cf38a4508474b01ebeb1eda"
PROTOCOL = "channel-macro-corrected-eventwise-f0.5/v2"
HALF_OPEN_PROTOCOL = "channel-macro-corrected-eventwise-f0.5/half-open-v1"


def union(intervals):
    return P.Interval(*intervals)


def duration(intervals):
    return sum((i.upper.value - i.lower.value) / 1e9 for i in intervals)


def time_fields(start, end, unix_seconds):
    if unix_seconds:
        return dict(start_s=start.value / 1_000_000_000, end_s=end.value / 1_000_000_000)
    return dict(start=iso(start), end=iso(end))


def serialize_intervals(intervals, unix_seconds=False):
    return [dict(**time_fields(i.lower, i.upper, unix_seconds), left_closed=i.left == P.CLOSED,
                 right_closed=i.right == P.CLOSED, point=i.lower == i.upper) for i in intervals]


def prediction_interval(record, window):
    a, b = record["start"], record["end"]
    # Official binary series is [on, off), except final alarm extends to closed full_range end.
    return P.closed(a, b) if a == b or b == window[1] else P.closedopen(a, b)


def evaluate_eventwise(dataset, predictions, category_mode=DEFAULT_CATEGORY, *, half_open=False):
    """Reference EW interval core. Public app aggregation is in evaluate()."""
    if category_mode not in CATEGORIES:
        raise DataError("事件类别选择无效")
    window = dataset["window"]
    if not window:
        raise DataError("评分需要固定评测窗口")
    if dataset["config"].get("label_errors"):
        raise DataError("当前窗口包含无效真实标签，无法评分：" + dataset["config"]["label_errors"][0])
    for p in predictions:
        if p["channel"] not in dataset["channels"] or not window[0] <= p["start"] <= p["end"] <= window[1]:
            raise DataError("预测未通过当前 Mission 通道与时间范围校验")
    labels = dataset["labels"]
    events = defaultdict(list)
    for row in labels:
        if row["category"] in CATEGORIES[category_mode]:
            events[row["id"]].append(row)
    truth_interval = P.closedopen if half_open else P.closed
    pred_union = union(P.closedopen(p["start"], p["end"]) if half_open else prediction_interval(p, window)
                       for p in predictions)
    pred_atoms = list(pred_union)
    matched = [False] * len(pred_atoms)
    details, detected, redundant = [], 0, 0
    for event_id, rows in events.items():
        gt = union(truth_interval(r["start"], r["end"]) for r in rows)
        hits = [n for n, p in enumerate(pred_atoms) if not (p & gt).empty]
        for n in hits:
            matched[n] = True
        for segment in gt:
            redundant += max(0, sum(not (p & segment).empty for p in pred_atoms) - 1)
        detected += bool(hits)
        details.append(dict(id=event_id, category=rows[0]["category"],
                            channels=sorted({r["channel"] for r in rows}), detected=bool(hits),
                             prediction_indices=hits, intervals=serialize_intervals(gt, half_open)))
    all_gt = union(truth_interval(r["start"], r["end"]) for r in labels)
    false_flags = [not match and (p & all_gt).empty for p, match in zip(pred_atoms, matched)]
    fp = sum(false_flags)
    nominal = truth_interval(*window) - all_gt
    nominal_seconds = duration(nominal)
    fp_seconds = duration(nominal & pred_union)
    tnr = max(0.0, min(1.0, 1 - fp_seconds / nominal_seconds)) if nominal_seconds > 0 else None
    p_event = detected / (detected + fp) if detected + fp else 0.0
    recall = detected / len(events) if events else None
    corrected = p_event * tnr if tnr is not None else None
    reasons = []
    if not events:
        reasons.append("没有可评测真实事件，Recall 与 F0.5 不适用")
    if nominal_seconds == 0:
        reasons.append("正常时长为 0，TNR、修正精确率与 F0.5 不适用")
    f_score = None
    if not reasons:
        divider = .25 * corrected + recall
        f_score = 1.25 * corrected * recall / divider if divider else 0.0
    config = {k: v for k, v in dataset["config"].items() if k != "paths"}
    config.update(category_mode=category_mode, selected_categories=CATEGORIES[category_mode],
                  beta=0.5, timezone="UTC", reference=REFERENCE,
                   **endpoint_rules(half_open), scope="event discovery, not channel localization")
    return dict(status="not_applicable" if reasons else "ok", reasons=reasons, config=config,
                metrics=dict(f0_5=f_score, p_event=p_event, tnr=tnr, p_corrected=corrected, recall=recall,
                             event_count=len(events), detected_count=detected, missed_count=len(events)-detected,
                             false_positive_count=fp, nominal_seconds=nominal_seconds,
                             false_positive_seconds=fp_seconds, redundant_detections=redundant),
                events=details,
                 predictions=[dict(interval=serialize_intervals(p, half_open)[0], matched_selected=matched[n],
                                  false_positive=false_flags[n],
                                  ignored_only=not matched[n] and not false_flags[n]) for n, p in enumerate(pred_atoms)],
                 input_predictions=[dict(channel=p["channel"], **time_fields(p["start"], p["end"], half_open)) for p in predictions],
                 label_fragments=[dict(id=r["id"], channel=r["channel"], category=r["category"],
                                       **time_fields(r["start"], r["end"], half_open),
                                       selected=r["category"] in CATEGORIES[category_mode]) for r in labels])


RATE_FIELDS = ("f0_5", "p_event", "tnr", "p_corrected", "recall")
SUM_FIELDS = ("event_count", "detected_count", "missed_count", "false_positive_count",
              "nominal_seconds", "false_positive_seconds", "redundant_detections")


def endpoint_rules(half_open):
    return dict(prediction_endpoints="[start,end)" if half_open else "[start,end); point closed; full_range end closed",
                ground_truth_endpoints="[start,end)" if half_open else "closed")


def evaluate(dataset, predictions, category_mode=DEFAULT_CATEGORY, *, half_open=False):
    """Score each target channel independently, then macro-average defined rates.

    The same event ID on two channels represents two channel-event pairs.
    Means are per metric, excluding only null values and reporting denominators.
    Counts/durations are explicitly totals, not event-ID-deduplicated metrics.
    """
    channels = list(dict.fromkeys(dataset["channels"]))
    if not channels:
        raise DataError("逐通道评分需要非空目标通道列表")
    if category_mode not in CATEGORIES:
        raise DataError("事件类别选择无效")
    if not dataset["window"]:
        raise DataError("评分需要固定评测窗口")
    if dataset["config"].get("label_errors"):
        raise DataError("当前窗口包含无效真实标签，无法评分：" + dataset["config"]["label_errors"][0])
    labels_by_channel, predictions_by_channel = defaultdict(list), defaultdict(list)
    for row in dataset["labels"]:
        if row["channel"] in channels:
            labels_by_channel[row["channel"]].append(row)
    for row in predictions:
        if row["channel"] not in channels or not dataset["window"][0] <= row["start"] <= row["end"] <= dataset["window"][1]:
            raise DataError("预测未通过当前 Mission 通道与时间范围校验")
        predictions_by_channel[row["channel"]].append(row)
    results, event_details, prediction_details = [], [], []
    for channel in channels:
        scope = dict(dataset, channels=[channel], labels=labels_by_channel[channel],
                     config=dict(dataset["config"], target_channels=[channel]))
        row = evaluate_eventwise(scope, predictions_by_channel[channel], category_mode, half_open=half_open)
        results.append(dict(channel=channel, status=row["status"], reasons=row["reasons"],
                            metrics=row["metrics"], events=row["events"], predictions=row["predictions"]))
        event_details.extend(dict(event, channel=channel) for event in row["events"])
        prediction_details.extend(dict(prediction, channel=channel) for prediction in row["predictions"])
    metrics, valid_counts, excluded = {}, {}, {}
    for field in RATE_FIELDS:
        defined = [row["metrics"][field] for row in results if row["metrics"][field] is not None]
        metrics[field] = fmean(defined) if defined else None
        valid_counts[field] = len(defined)
        excluded[field] = [row["channel"] for row in results if row["metrics"][field] is None]
    metrics.update({field: sum(row["metrics"][field] for row in results) for field in SUM_FIELDS})
    metrics["unique_event_count"] = len({e["id"] for e in event_details})
    metrics["unique_detected_event_count"] = len({e["id"] for e in event_details if e["detected"]})
    warnings = []
    if excluded["f0_5"]:
        warnings.append(f"{len(excluded['f0_5'])} 个通道的 F0.5 不适用，未参与 F0.5 宏平均；各指标按自身非 null 通道取均值，分母可能不同。详见逐通道表。")
    config = {k: v for k,v in dataset["config"].items() if k != "paths"}
    config.update(target_channels=channels, category_mode=category_mode, selected_categories=CATEGORIES[category_mode],
        beta=0.5, timezone="UTC", reference=REFERENCE,
         evaluation_protocol=HALF_OPEN_PROTOCOL if half_open else PROTOCOL,
         aggregation="channel_macro_mean", scope="same-channel event detection, then arithmetic mean across channels",
         **endpoint_rules(half_open))
    return dict(status="ok" if metrics["f0_5"] is not None else "not_applicable",
        reasons=[] if metrics["f0_5"] is not None else ["所有目标通道的 F0.5 均不适用；请查看逐通道原因。"],
        warnings=warnings, config=config, metrics=metrics,
        aggregation=dict(method="channel_macro_mean", total_channels=len(channels), valid_channel_counts=valid_counts,
            excluded_channels=excluded, null_policy="exclude_null_per_metric",
            score_formula="overall metric = arithmetic mean of each channel's defined metric; F is averaged directly",
            count_scope="sum of channel-event pairs / channel-local prediction intervals; durations in channel-seconds"),
        channel_results=results, events=event_details, predictions=prediction_details,
         input_predictions=[dict(channel=p["channel"], **time_fields(p["start"], p["end"], half_open)) for p in predictions],
         label_fragments=[dict(id=r["id"], channel=r["channel"], category=r["category"],
             **time_fields(r["start"], r["end"], half_open), selected=r["category"] in CATEGORIES[category_mode])
             for r in dataset["labels"] if r["channel"] in channels])
