"""Shared device metadata: plot groups, units, and allowed fault combinations."""

from .battery import BatterySource
from .sources import (AccelerometerSource, GyroscopeSource, MagnetometerSource,
                      StarTrackerSource, SunSensorSource)


def channels(ids, labels, unit, thresholds):
    return [{"id": name, "label": label, "unit": unit, "threshold": threshold}
            for name, label, threshold in zip(ids, labels, thresholds, strict=True)]


def fault(label, targets, strength=None, unit=None, *, maximum=1, duration=True):
    return {"label": label, "targets": list(targets), "strength": strength, "unit": unit,
            "maximum": maximum, "duration": duration}


def triad(source, label, axis_label, title, threshold, strength, max_amplitude, *, magnetic=False):
    axis = source.channels
    modes = {
        "spike": fault("尖峰", axis, strength, source.unit, maximum=max_amplitude, duration=False),
        "offset": fault("偏置", axis, strength, source.unit, maximum=max_amplitude),
        "stuck": fault("卡死", axis),
    }
    if magnetic:
        modes["interference"] = fault("短时磁干扰", axis, 2200, "nT", maximum=100_000)
    return {"label": label, "title": title, "default_rate_hz": 10, "groups": [
        {"label": title, "channels": channels(axis, [f"{a.upper()} 轴{axis_label}" for a in axis],
                                             source.unit, [threshold] * 3)}], "faults": modes}


SOURCES = {cls.name: cls for cls in (GyroscopeSource, AccelerometerSource, MagnetometerSource,
                                    StarTrackerSource, SunSensorSource, BatterySource)}
_sun = SunSensorSource.channels
_q = StarTrackerSource.channels
DEVICES = {
    "gyroscope": triad(GyroscopeSource, "陀螺仪", "角速度", "三轴角速度", .002, .006, 1),
    "accelerometer": triad(AccelerometerSource, "加速度计", "加速度", "三轴加速度", .012, .08, 20),
    "magnetometer": triad(MagnetometerSource, "磁力计", "磁场", "三轴磁场", 80, 1200, 100_000, magnetic=True),
    "star_tracker": {"label": "星敏感器", "title": "姿态四元数", "default_rate_hz": 5,
                     "groups": [{"label": "四元数向量分量", "channels": channels(_q[1:], _q[1:], "1", [.015] * 3)},
                                {"label": "四元数标量分量", "channels": channels(_q[:1], _q[:1], "1", [.015])}],
                     "faults": {"dropout": fault("非预期掉帧", ["attitude"]),
                                "attitude_jump": fault("姿态跳变", ["attitude"], 8, "°", maximum=180)}},
    "sun_sensor": {"label": "太阳敏感器", "title": "八路光电探测器电压", "default_rate_hz": 5,
                   "groups": [{"label": "探测器电压", "channels": channels(_sun, [f"第 {i + 1} 路" for i in range(8)], "V", [.06] * 8)}],
                   "faults": {"stuck_zero": fault("单路卡零", _sun),
                              "response_loss": fault("响应减弱", _sun, .6, "损失比例")}},
    "battery": {"parameters": {
                    "battery_initial_soc_pct": "初始 SOC（%）", "battery_capacity_ah": "电池容量（Ah）",
                    "battery_load_w": "用电负载（W）", "battery_solar_w": "光照段发电功率（W）",
                    "battery_speed": "电池模型时间倍率"},
                "label": "锂电池", "title": "电池工况", "default_rate_hz": 2,
                "groups": [{"label": label, "channels": channels([key], [label], unit, [threshold])}
                           for key, label, unit, threshold in (("soc", "荷电状态 SOC", "%", 1),
                                                               ("current", "电流", "A", .4),
                                                               ("power", "电池功率", "W", 10),
                                                               ("voltage", "估算包电压", "V", .1))],
                "faults": {"spike": fault("电流尖峰", ["current"], 3, "A", maximum=100, duration=False),
                           "stuck": fault("电流读数卡死", ["current"])}},
}


def device_channels(name):
    return [channel for group in DEVICES[name]["groups"] for channel in group["channels"]]
