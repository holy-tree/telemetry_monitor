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

import detector
import generate
from telemetry_monitor.devices import DEVICES, device_channels

EVIDENCE = ("meta.json", "telemetry.csv", "truth.json", "injections.json", "predictions.json", "request.json",
            "result.json", "evaluation.log")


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

    (out_dir / "A1_report.md").write_text(build_report(cases, esa_dir, esa_url), encoding="utf-8")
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
        "**流程自检已跑通；原版检测器验收待补。** 本次检测使用临时阈值脚本，分数仅用于验证流程。", "",
        "## 怎么验", "",
        "模拟器出两份遥测 → 检测器只看读数、提交告警区间 → 评测器与独立真值对照。", "",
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
        "## 工具与口径", "",
        f"- 仿真：`telemetry_monitor`（`{git_head(REPO)}`，Python/uv、NumPy、Pydantic；服务入口 `uv run -m telemetry_monitor`）。",
        f"- 检测：`a1/detector.py`（Python 标准库，`{detection['algorithm']}`）。输出 `channel,start_s,end_s`。",
        f"- 评测：`ESA_evaluate`（{evaluator}）。调用 `POST /api/v1/evaluate`，协议：`{scored['config']['evaluation_protocol']}`。", "",
        "Schema v0.1：统一使用 Unix 秒，声明原始通道名和单位；窗口、真值与预测均使用左闭右开区间。"
        "真值只取 `effective=true` 的连续样本，使用注入 ID 作为事件 ID；注入计划另存 `injections.json`。", "",
        "## 证据与复跑", "",
        "- [设备清单](evidence/devices.csv)；[正常组结果](evidence/normal/result.json)；[故障组结果](evidence/fault/result.json)。"
        "两组目录各含配置、遥测、独立真值、预测、可直接提交的 `request.json` 与评分日志。",
        "- 两仓库放同级，在 `telemetry_monitor` 根目录执行 `uv run python -B a1/run_a1.py`。", "",
        "**正式验收待补：** 用 C 组原版检测器及其配置重跑两组，保留原始告警和评分；"
        "由验收方确认现有 Basilisk 运行桩是否可用，以及 `ESA_evaluate` 是否为指定评测工具。", "",
        f"运行记录：{created}", "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(HERE / "out" / "acceptance"))
    parser.add_argument("--esa-dir", default=str(REPO.parent / "ESA_evaluate"))
    parser.add_argument("--esa-url", help="已启动的 ESA 服务地址，如 http://127.0.0.1:5000")
    args = parser.parse_args()
    main(Path(args.out), Path(args.esa_dir), args.esa_url)
