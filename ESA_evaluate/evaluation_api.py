"""Validate and score a caller-supplied dataset using the v0.1 JSON contract."""

from decimal import Decimal, InvalidOperation

import pandas as pd

from datasets import CATEGORIES, DEFAULT_CATEGORY, DataError
from evaluator import evaluate

SCHEMA_VERSION = "0.1"
TIME_UNIT = "unix_s"
MAX_UNIX_S = Decimal("9223372036.854775807")


def object_fields(value, path, required, optional=()):
    if not isinstance(value, dict):
        raise DataError(f"{path} 必须是对象")
    missing = set(required) - value.keys()
    if missing:
        raise DataError(f"{path} 缺少字段：{', '.join(sorted(missing))}")
    extra = value.keys() - set(required) - set(optional)
    if extra:
        raise DataError(f"{path} 未知字段：{', '.join(sorted(extra))}")


def identifier(value, path):
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 128:
        raise DataError(f"{path} 必须是非空字符串，无首尾空白，最多 128 字符")
    return value


def unix_timestamp(value, path):
    if type(value) in (int, float):
        try:
            seconds = Decimal(str(value))
            if seconds.is_finite() and 0 <= seconds <= MAX_UNIX_S:
                ns = int((seconds * 1_000_000_000).to_integral_value())
                return pd.Timestamp(ns, unit="ns", tz="UTC")
        except (InvalidOperation, ValueError, OverflowError):
            pass
    raise DataError(f"{path} 必须是有效的 Unix 秒数（JSON 数值，不能是毫秒）")


def interval(value, path):
    start = unix_timestamp(value["start_s"], f"{path}.start_s")
    end = unix_timestamp(value["end_s"], f"{path}.end_s")
    if start >= end:
        raise DataError(f"{path} 必须满足 start_s < end_s")
    return start, end


def evaluate_request(payload, max_records=2000):
    object_fields(payload, "请求", ("schema_version", "time_unit", "window", "channels", "truth", "predictions"),
                  ("run_id",))
    if payload["schema_version"] != SCHEMA_VERSION:
        raise DataError(f"schema_version 必须是 {SCHEMA_VERSION}")
    if payload["time_unit"] != TIME_UNIT:
        raise DataError(f"time_unit 必须是 {TIME_UNIT}")
    run = {"run_id": identifier(payload["run_id"], "run_id")} if "run_id" in payload else {}
    object_fields(payload["window"], "window", ("start_s", "end_s"))
    window = interval(payload["window"], "window")
    for key in ("channels", "truth", "predictions"):
        if not isinstance(payload[key], list):
            raise DataError(f"{key} 必须是数组")
    if sum(len(payload[key]) for key in ("channels", "truth", "predictions")) > max_records:
        raise DataError(f"channels、truth、predictions 总记录数不能超过 {max_records}")

    units = {}
    for index, row in enumerate(payload["channels"]):
        path = f"channels[{index}]"
        object_fields(row, path, ("id", "unit"))
        channel = identifier(row["id"], f"{path}.id")
        if channel in units:
            raise DataError(f"{path}.id 重复：{channel}")
        units[channel] = identifier(row["unit"], f"{path}.unit")
    if not units:
        raise DataError("channels 至少声明一个目标通道")

    labels, predictions, categories = [], [], {}
    for key, target in (("truth", labels), ("predictions", predictions)):
        is_truth = key == "truth"
        fields = ("channel", "start_s", "end_s") + (("event_id", "category") if is_truth else ())
        for index, row in enumerate(payload[key]):
            path = f"{key}[{index}]"
            object_fields(row, path, fields)
            channel = identifier(row["channel"], f"{path}.channel")
            if channel not in units:
                raise DataError(f"{path}.channel 未在 channels 声明：{channel}")
            start, end = interval(row, path)
            if not window[0] <= start < end <= window[1]:
                raise DataError(f"{path} 超出评测窗口")
            record = dict(channel=channel, start=start, end=end)
            if is_truth:
                event_id = identifier(row["event_id"], f"{path}.event_id")
                category = row["category"]
                if category not in CATEGORIES[DEFAULT_CATEGORY]:
                    raise DataError(f"{path}.category 必须是 Anomaly、Rare Event 或 Communication Gap")
                if categories.setdefault(event_id, category) != category:
                    raise DataError(f"{path}.category 与同一 event_id 的其他记录不一致")
                record.update(id=event_id, category=category)
            target.append(record)

    dataset = dict(window=window, channels=list(units), labels=labels,
                   config=dict(source="custom", channel_units=units))
    result = evaluate(dataset, predictions, half_open=True)
    return dict(schema_version=SCHEMA_VERSION, time_unit=TIME_UNIT, **run,
                window=payload["window"], channels=payload["channels"], **result)
