"""Run the A1 manual pipeline: telemetry_monitor -> placeholder detector -> ESA_evaluate."""

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
DEFAULT_OUT = HERE / "out" / "acceptance"

import detector
import generate
from telemetry_monitor.devices import DEVICES, device_channels

EVIDENCE = ("meta.json", "telemetry.csv", "truth.json", "injections.json", "predictions.json", "request.json",
            "result.json", "evaluation.log")

INTERFACES = """## 三个接口

### 1. 数据生成器 — `generate.write_case(case, directory)`

| 参数 | 类型 | 含义 |
| --- | --- | --- |
| `case` | `str`：`normal` 或 `fault` | 同工况正常组，或注入 X 轴偏置的故障组。 |
| `directory` | `pathlib.Path` | 本轮数据的写入目录。 |

- **返回值**：`dict`，包含设备、采样率、种子、帧数、故障配置和 `evaluation`（运行 ID、评测窗口、通道及单位）。
- **遥测 CSV**：`channel`（通道名，字符串）、`t_s`（时间戳，Unix 秒）、`value`（数值，缺测留空）。
- **固定配置**：采样率和种子由 A1 脚本设定。

```powershell
uv run python -B a1/generate.py fault a1/out/manual/fault
```

在线发送入口为 `uv run -m telemetry_monitor --udp-host 192.168.5.8 --udp-port 18001`。`--udp-host`（字符串）为目标地址；`--udp-port`（整数，默认 `18001`）为目标 UDP 端口；`--port`（整数，默认 `8000`）为本地控制网页端口。启动设备后，生成器发送 UDP v1 JSON 数据报，包头为 `v`（整数）、`stream_id`（字符串）、`packet_seq`（整数），以及 `samples`（对象数组）。样本含 `sensor`、`device_id`、`run_id`、`session_id`、`unit`（字符串），`seq`（整数）、`t_s`（数值）、`values`（通道到数值或 `null` 的映射）和 `context`（对象）。UDP 不返回接收确认。下文的临时检测器使用文件复跑，不直接收 UDP。

### 2. 临时异常检测器 — `detector.detect(telemetry_path, predictions_path, sample_rate_hz, window)`

| 参数 | 类型 | 含义 |
| --- | --- | --- |
| `telemetry_path` | `str` 或 `Path` | 输入 CSV 路径，列为 `channel,t_s,value`。 |
| `predictions_path` | `str` 或 `Path` | 告警 JSON 的写入路径。 |
| `sample_rate_hz` | 正数 | 采样率（Hz），用于确定采样间隔。 |
| `window` | `dict[str, 数值]` | `start_s`、`end_s`，用来约束告警区间。 |

返回 `dict`：`channels`（字符串数组）、`prediction_count`（整数）、`detection_s`（浮点数，秒）、`algorithm`（字符串）。预测通过 `predictions_path` 写出为 JSON 数组，每项包含 `channel`（字符串）、`start_s` 和 `end_s`（Unix 秒数值）；无告警时为 `[]`。检测器只用读数和采样配置，不接收真值。

```powershell
uv run python -B a1/detector.py a1/out/manual/fault
```

### 3. ESA 评估器 — `POST /api/v1/evaluate`

**请求体采用 `schema_v0.1`**，即 JSON 中的 `"schema_version": "0.1"`。请求类型为 `application/json`。除 `run_id` 外，下列字段均必填；示例可组合成同一次陀螺仪评分请求。

| 参数 | 类型 | 含义 | 示例值 |
| --- | --- | --- | --- |
| `schema_version` | 字符串 | 请求数据契约版本，固定为 `"0.1"`。 | `"0.1"` |
| `time_unit` | 字符串 | 时间单位，固定为 `"unix_s"`。 | `"unix_s"` |
| `run_id` | 字符串（可选） | 运行标识，响应原样回传。 | `"gyro-fault-demo"` |
| `window` | 对象 | `start_s`、`end_s` 均为数值，指定评分窗口。 | `{"start_s":1764157800,"end_s":1764157820}` |
| `channels` | 非空对象数组 | 每项含 `id`、`unit`（均为字符串）；声明评分通道及其单位。 | `[{"id":"gyroscope_x","unit":"rad/s"}]` |
| `truth` | 对象数组 | 每项含 `event_id`、`channel`、`category`（字符串）和 `start_s`、`end_s`（数值）。A1 使用 `Anomaly`，无真值时传 `[]`。 | `[{"event_id":"f1","channel":"gyroscope_x","category":"Anomaly","start_s":1764157805,"end_s":1764157810}]` |
| `predictions` | 对象数组 | 每项含 `channel`（字符串）和 `start_s`、`end_s`（数值）。无告警时传 `[]`。 | `[{"channel":"gyroscope_x","start_s":1764157805.2,"end_s":1764157810}]` |

返回 HTTP `200` 与 JSON 对象：`status`（字符串，`ok` 或 `not_applicable`）、`metrics`（对象，包含数值或 `null` 的 F0.5、召回率，以及检出、漏报和误报计数）、`channel_results`（逐通道结果数组）、`events` 与 `predictions`（匹配详情数组）。错误时返回非 `200` 和 `{"error":"错误说明"}`。

启动 ESA 后，在仓库根目录运行以下命令，用已经生成的故障组请求示范直接调用：

```powershell
curl.exe -sS -H 'Content-Type: application/json' --data-binary '@a1/out/acceptance/evidence/fault/request.json' http://127.0.0.1:5000/api/v1/evaluate
```

## 对齐规则

- **时间统一**：生成器的 `t_s`、检测器的区间端点和评估器的窗口均使用 Unix 秒数值（可带小数，不需要转成 ISO 8601 字符串）。窗口、真值和预测统一用 `[start_s, end_s)`，仅接触端点不算命中。
- **通道和单位对齐**：用 `{sensor}_{本地通道名}` 作为评分 ID，例如 UDP `gyroscope` 的 `values.x` 对应 `gyroscope_x`。真值和预测都引用 `channels[].id`，单位从设备定义取值（如 `rad/s`）并在 `channels[].unit` 声明。无需重命名为 `channel_N`，评分器不做单位换算。仿真运行 UUID 对应在线样本的 `session_id`，也是 A1 评分请求的 `run_id`。
- **标签统一**：只把 `effective=true` 的样本按故障 ID 与通道合并为连续真值区间；单帧结束边界为下一采样时刻。同一故障分段或影响多通道时复用 `event_id`，类别统一为 `Anomaly`。未生效的注入只记在独立的注入记录中，不计真值；真值不传给检测器。

## 开发者接入速览

| 谁 | 需要提供什么 |
| --- | --- |
| 生成器 | 按 UDP v1 发送实时遥测；另向评估调用方提供同一轮的窗口、通道和真值。 |
| **检测器** | **接收 UDP v1 遥测，按 `session_id` 区分运行，输出该轮的告警区间 JSON 数组。** 从包的 `samples` 读取 `sensor`、`seq`、`t_s`、`values`；通道名用 `gyroscope_x` 这类评分 ID，起止时间沿用遥测的 Unix 秒时间轴。无告警输出 `[]`。 |
| 评估器 | 提供 `POST /api/v1/evaluate`：接收调用方组装的 `schema_v0.1` 请求，返回评分 JSON。 |

**检测器最小输出示例**（`gyroscope` 的 `values.x` 异常）：

```json
[{"channel":"gyroscope_x","start_s":1764157805.2,"end_s":1764157810}]
```

`detector.detect(...)` 是 A1 的本地文件自检入口，实际检测器可自行组织代码。检测器只提交预测；评估调用方负责把预测与同一轮的真值合起来，再提交给 ESA。
"""


def git_head(path):
    try:
        return subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def score(case_dir, esa_dir, esa_url):
    script = ["-B", str(HERE / "score.py"), str(case_dir)]
    if esa_url:
        command = [sys.executable, *script, "--esa-url", esa_url]
    else:
        command = ["uv", "run", "--directory", str(esa_dir), "python", *script, "--esa-dir", str(esa_dir)]
    completed = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=600)
    (case_dir / "evaluation.log").write_text(
        f"$ {' '.join(command)}\n\nSTDOUT\n{completed.stdout}\nSTDERR\n{completed.stderr}", encoding="utf-8")
    if completed.returncode != 0:
        raise RuntimeError(f"ESA_evaluate failed for {case_dir.name}:\n{completed.stderr}")
    return json.loads((case_dir / "result.json").read_text(encoding="utf-8"))


def main(out_dir, esa_dir, esa_url):
    out_dir, esa_dir = out_dir.resolve(), esa_dir.resolve()
    evidence_dir = out_dir / "evidence"
    cases = {}
    for case in ("normal", "fault"):
        directory = evidence_dir / case
        meta = generate.write_case(case, directory)
        detection = detector.detect(directory / "telemetry.csv", directory / "predictions.json",
                                    meta["sample_rate_hz"], meta["evaluation"]["window"])
        result = score(directory, esa_dir, esa_url)
        cases[case] = (meta, detection, result)

    report = build_report(cases, esa_dir, esa_url)
    (out_dir / "A1_report.md").write_text(report, encoding="utf-8")
    if out_dir == DEFAULT_OUT.resolve():
        (out_dir.parent / "A1_report.md").write_text(report, encoding="utf-8")
    with (evidence_dir / "devices.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["设备", "通道与单位", "可注入故障"])
        for name, device in DEVICES.items():
            channels = "; ".join(f"{c['id']} ({c['unit']})" for c in device_channels(name))
            writer.writerow([name, channels, "; ".join(device["faults"])])

    bundle = out_dir / "A1-验收包.zip"
    with ZipFile(bundle, "w", compression=ZIP_DEFLATED) as archive:
        for name in ("A1_report.md", "evidence/devices.csv"):
            archive.write(out_dir / name, name)
        for case in cases:
            for filename in EVIDENCE:
                name = f"evidence/{case}/{filename}"
                archive.write(out_dir / name, name)
    print(f"A1 pipeline evidence: {bundle}")


def build_report(cases, esa_dir, esa_url):
    created = datetime.now(timezone.utc).isoformat(timespec="seconds")
    meta, detection, scored = cases["fault"]
    fault = meta["fault"]
    start = fault["start_seq"] / meta["sample_rate_hz"]
    end = start + fault["duration_s"]
    evaluator = esa_url if esa_url else f"本地 `{git_head(esa_dir)}`（Flask 测试客户端）"
    lines = [
        "# A1 验收说明：正常与故障样例贯通", "",
        "本次用同工况正常组和故障组验证生成、检测、评分接口。检测阶段使用启动段 median/MAD 阈值脚本。", "",
        "## 样例与实测", "",
        f"两组均为陀螺仪 XYZ 三轴（rad/s）、{meta['sample_rate_hz']} Hz、{meta['samples']} 帧、种子 {meta['seed']}，关闭自动注入。"
        f"故障组在第 {start:g}–{end:g} 秒给 X 轴加 {fault['amplitude']:g} rad/s 偏置；正常组不注入。", "",
        "| 样例 | 真值 / 检出 | 漏报 | 误报（段 / 秒） | F0.5 | 生成 / 检测 / 评分（ms） |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for case, title in (("normal", "正常对照"), ("fault", "X 轴偏置")):
        case_meta, case_detection, result = cases[case]
        metrics = result["metrics"]
        f_score = "不适用" if metrics["f0_5"] is None else f"{metrics['f0_5']:.3f}"
        times = (case_meta["generation_s"], case_detection["detection_s"], result["a1"]["evaluation_s"])
        lines.append(
            f"| {title} | {metrics['event_count']} / {metrics['detected_count']} | {metrics['missed_count']} | "
            f"{metrics['false_positive_count']} / {metrics['false_positive_seconds']:.3f} | {f_score} | "
            f"{' / '.join(f'{t * 1000:.1f}' for t in times)} |")
    lines += [
        "", "正常组没有真值事件，F0.5 不适用；F0.5 越高越好。评分耗时为接口调用耗时。", "",
        f"仿真版本：`{git_head(REPO)}`（本地采样时钟和 Basilisk 运行桩）；检测参数：`{detection['algorithm']}`；"
        f"评测：`ESA_evaluate`（{evaluator}），协议 `{scored['config']['evaluation_protocol']}`。", "",
        f"运行记录：{created}", "", INTERFACES,
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--esa-dir", default=str(REPO.parent / "ESA_evaluate"))
    parser.add_argument("--esa-url", help="已启动的 ESA 服务地址，如 http://127.0.0.1:5000")
    args = parser.parse_args()
    main(Path(args.out), Path(args.esa_dir), args.esa_url)
