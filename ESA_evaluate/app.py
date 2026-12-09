"""Local Flask prototype. Every request carries its own Mission and protocol."""
import base64
import csv
import hashlib
import io
import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, Response, abort, render_template, request, send_file
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge
from werkzeug.utils import secure_filename

from datasets import BASE, CATEGORIES, DEFAULT_CATEGORY, MISSIONS, DataError, iso, load_config, load_dataset, read_csv, timestamp
from evaluator import PROTOCOL, evaluate
from evaluation_api import evaluate_request, unix_timestamp
from simulation_results import SENSOR_LABELS, SimulationTelemetry, chart_dataset, load_result, sensor_channel_groups, simulations
from chart_data import build_view, navigation_range
from telemetry import TelemetryStore
from validation import parse_csv, parse_json, validate_records
from leaderboard import IdentityError, LeaderboardError, LeaderboardStore, resolve_identity, upload_basename
from exports import result_csv_rows


class ScriptNameMiddleware:
    """Honour the URL prefix supplied by a reverse proxy such as Nginx."""

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        prefix = environ.get("HTTP_X_SCRIPT_NAME", "").strip()
        if prefix:
            environ["SCRIPT_NAME"] = prefix.rstrip("/")
        path = environ.get("PATH_INFO", "")
        if path.startswith("/projects/"):
            project, _, tail = path[len("/projects/"):].partition("/")
            environ["esa.project"] = project
            environ["PATH_INFO"] = "/" + tail
            environ["SCRIPT_NAME"] = environ.get("SCRIPT_NAME", "") + f"/projects/{project}"
        return self.app(environ, start_response)


def create_app(test_config=None):
    app = Flask(__name__)
    app.wsgi_app = ScriptNameMiddleware(app.wsgi_app)
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("ESA_SECRET_KEY") or secrets.token_hex(32),
        SETTINGS_FILE=BASE / "configs" / "settings.yaml", CONFIG_DIR=BASE / "configs",
        MAX_CSV_BYTES=int(os.environ.get("ESA_MAX_CSV_BYTES", 5 * 1024 * 1024)),
        MAX_RECORDS=int(os.environ.get("ESA_MAX_RECORDS", 100000)),
        MAX_EVALUATION_BYTES=int(os.environ.get("ESA_MAX_EVALUATION_BYTES", 5 * 1024 * 1024)),
        MAX_EVALUATION_RECORDS=int(os.environ.get("ESA_MAX_EVALUATION_RECORDS", 2000)),
        TOKEN_MAX_AGE=3600,
        CHART_MAX_POINTS=8000,
        CHART_CACHE_BYTES=int(os.environ.get("ESA_CHART_CACHE_BYTES", 512 * 1024 * 1024)),
        LEADERBOARD_DIR=BASE / "submission_data",
        SIMULATION_RESULTS_DIR=Path(os.environ.get("TELEMETRY_RESULTS_DIR", BASE.parent / "runs" / "results")),
        TELEMETRY_MONITOR_URL=os.environ.get("TELEMETRY_MONITOR_URL", "http://127.0.0.1:8000/"),
    )
    if test_config:
        app.config.update(test_config)
    app.register_blueprint(simulations)

    @app.before_request
    def restrict_project_workspace():
        if "esa.project" not in request.environ:
            return
        if request.endpoint == "static":
            return
        if request.endpoint == "index" and request.method == "GET" and request.args.get("evaluation_id"):
            return
        if request.endpoint in {"raw_series", "simulations.detail", "simulations.data"}:
            return
        abort(404)
    # Signed preview includes the complete CSV/JSON, not just the first 100 rows.
    app.config.setdefault("MAX_CONTENT_LENGTH", app.config["MAX_CSV_BYTES"] * 4 + 1024 * 1024)
    if app.config["MAX_CONTENT_LENGTH"] is None:
        app.config["MAX_CONTENT_LENGTH"] = app.config["MAX_CSV_BYTES"] * 4 + 1024 * 1024
    # Flask otherwise limits an individual non-file form field to 500 kB,
    # which would reject a valid large signed CSV preview on the second POST.
    app.config["MAX_FORM_MEMORY_SIZE"] = app.config["MAX_CONTENT_LENGTH"]
    signer = URLSafeTimedSerializer(app.config["SECRET_KEY"], salt="esa-evaluation-v1")
    telemetry = TelemetryStore(app.config["CHART_CACHE_BYTES"])
    rankings = LeaderboardStore(app.config["LEADERBOARD_DIR"])

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/api/v1/evaluate")
    def evaluate_json():
        if not request.is_json:
            return {"error": "请求必须使用 application/json"}, 415
        request.max_content_length = min(app.config["MAX_EVALUATION_BYTES"], app.config["MAX_CONTENT_LENGTH"])
        try:
            return evaluate_request(request.get_json(), app.config["MAX_EVALUATION_RECORDS"])
        except RequestEntityTooLarge:
            return {"error": "JSON 请求体超过大小上限"}, 413
        except BadRequest:
            return {"error": "请求不是有效 JSON"}, 400
        except DataError as exc:
            return {"error": str(exc)}, 422

    def config_for(mission, source, version=None):
        return load_config(mission, source, version, app.config["CONFIG_DIR"], app.config["SETTINGS_FILE"])

    def seal(kind, payload):
        return signer.dumps(dict(kind=kind, protocol=PROTOCOL, payload=payload))

    def unseal(token, kind):
        try:
            value = signer.loads(token, max_age=app.config["TOKEN_MAX_AGE"])
            if value["kind"] != kind:
                raise DataError("下载或预览数据类型不匹配")
            if value.get("protocol") != PROTOCOL:
                raise DataError("评分协议已变化，请刷新页面并重新校验、评测")
            return value["payload"]
        except (BadData, KeyError) as exc:
            raise DataError("预览或下载凭据已失效，请重新上传并评测（有效期 1 小时）") from exc

    def fingerprint(dataset, category):
        stamps = {k: (Path(v).stat().st_mtime_ns, Path(v).stat().st_size)
                  for k, v in dataset["config"]["paths"].items()}
        return hashlib.sha256(json.dumps([dataset["config"], category, CATEGORIES[category], PROTOCOL, stamps], sort_keys=True).encode()).hexdigest()

    @app.template_filter("score")
    def score_filter(value):
        return "不适用" if value is None else f"{value:.6f}"

    @app.template_filter("score_percent")
    def score_percent_filter(value):
        return "不适用" if value is None else f"{value * 100:.2f}%"

    @app.template_filter("interval_time")
    def interval_time(record, field):
        key = f"{field}_s"
        return iso(unix_timestamp(record[key], key)) if key in record else record[field]

    @app.route("/", methods=["GET", "POST"])
    def index():
        if request.method == "GET" and "evaluation_id" in request.args:
            evaluation_id = request.args["evaluation_id"]
            embedded = request.args.get("embed") == "1" or "esa.project" in request.environ
            try:
                saved = load_result(evaluation_id)
                dataset, _ = chart_dataset(evaluation_id, saved)
                result = saved["result"]
                channel_groups = sensor_channel_groups(saved["request"]["channels"])
                if not channel_groups:
                    raise DataError("仿真结果缺少通道")
                initial_channels = [row["id"] for row in channel_groups[0]["channels"]]
            except (DataError, KeyError, TypeError, ValueError, OverflowError):
                abort(422, "无法读取仿真结果的曲线或评分数据")
            start, end = map(iso, dataset["window"])
            active = "results" if request.args.get("module") == "results" else "curves"
            return render_template("index.html", dataset=dataset, cfg=dataset["config"], source="simulation",
                                   simulation=dict(id=evaluation_id, sensor=saved["sensor"], manifest=saved["manifest"],
                                                   sample_count=saved["sample_count"], window=list(map(iso, dataset["evaluation_window"]))),
                                   monitor_url=app.config["TELEMETRY_MONITOR_URL"], result=result,
                                   chart=dict(kind="simulation", token=seal("simulation", evaluation_id), start=start, end=end,
                                               channels=initial_channels),
                                     embedded=embedded, active_module=active, sensor_labels=SENSOR_LABELS,
                                     channel_groups=channel_groups,
                                    page_meta=dict(active_module=active, has_result=True))
        values = request.form if request.method == "POST" else request.args
        mission, source = values.get("mission", "Mission1"), values.get("source", "real")
        category, mode = DEFAULT_CATEGORY, values.get("mode", "csv")
        view = dict(missions=MISSIONS, mission=mission, source=source, category=category, mode=mode,
                    cfg=None, dataset=None, error=None, report=None, result=None, result_token=None,
                    upload_token="", errors_token=None, rows=[], chart=None,
                    user_id=values.get("user_id", ""), identity_error=None, board=None, leaderboard_error=None,
                    range_start=values.get("range_start", ""), range_end=values.get("range_end", ""),
                    range_confirmed=values.get("confirm_range") == "yes",
                    max_bytes=app.config["MAX_CSV_BYTES"], max_records=app.config["MAX_RECORDS"])
        error_module = "protocol"
        if request.method == "POST":
            channels = request.form.getlist("channel")
            starts, ends = request.form.getlist("starttime"), request.form.getlist("endtime")
            view["rows"] = [dict(channel=c, starttime=starts[i] if i < len(starts) else "",
                                 endtime=ends[i] if i < len(ends) else "") for i, c in enumerate(channels)]
        try:
            if mode not in ("manual", "csv", "json"):
                raise DataError("输入模式无效")
            if request.method == "POST" and not values.get("version"):
                raise DataError("缺少数据版本，请重新加载页面")
            cfg = config_for(mission, source, values.get("version") if request.method == "POST" else None)
            view["cfg"] = cfg
            if request.method == "GET":
                view["range_start"] = values.get("range_start", cfg.get("start") or "")
                view["range_end"] = values.get("range_end", cfg.get("end") or "")
            kwargs = {}
            if view["range_start"] or view["range_end"]:
                try:
                    uses_configured_range = bool(cfg.get("start") and cfg.get("end")) and (
                        timestamp(view["range_start"]) == timestamp(cfg["start"]) and
                        timestamp(view["range_end"]) == timestamp(cfg["end"]))
                except (ValueError, OverflowError):
                    uses_configured_range = False
                if not uses_configured_range:
                    kwargs = dict(start=view["range_start"], end=view["range_end"], confirmed=view["range_confirmed"])
            dataset = load_dataset(cfg, require_range=request.method == "POST", **kwargs)
            view.update(dataset=dataset, cfg=dataset["config"])
            error_module = "submit"
            if request.method == "GET":
                view["rows"] = [dict(channel=dataset["channels"][0], starttime="", endtime="")]
            elif values.get("action") != "leaderboard":
                context = fingerprint(dataset, category)
                if mode in ("csv", "json"):
                    upload = request.files.get(f"prediction_{mode}")
                    if upload and upload.filename:
                        content = upload.read(app.config["MAX_CSV_BYTES"] + 1)
                        filename = upload_basename(upload.filename) or f"predictions.{mode}"
                    elif values.get("upload_token"):
                        saved = unseal(values["upload_token"], "upload")
                        if saved["context"] != context:
                            raise DataError("Mission、版本、类别、窗口或标签已变化；旧预览失效，请重新上传校验")
                        if saved.get("format", "csv") != mode:
                            raise DataError("输入格式已变化，旧预览失效，请按当前 CSV／JSON 模式重新上传")
                        filename = saved["filename"]
                        content = base64.b64decode(saved["content"])
                    else:
                        raise DataError("请选择预测 CSV 文件（空预测可上传只有合法表头的文件）" if mode == "csv" else "请选择预测 JSON 文件（空预测可上传 []）")
                    parser = parse_csv if mode == "csv" else parse_json
                    report = parser(content, filename, dataset, app.config["MAX_CSV_BYTES"], app.config["MAX_RECORDS"])
                    if len(content) <= app.config["MAX_CSV_BYTES"]:
                        view["upload_token"] = seal("upload", dict(context=context, filename=filename, format=mode,
                                                                 content=base64.b64encode(content).decode("ascii")))
                else:
                    report = validate_records(view["rows"], dataset, app.config["MAX_RECORDS"])
                view["report"] = report
                if report["errors"]:
                    view["errors_token"] = seal("errors", report["errors"])
                elif values.get("action", "evaluate") == "evaluate":
                    user_id, id_source = resolve_identity(view["user_id"], mode, report["filename"])
                    result = evaluate(dataset, report["records"], category)
                    result["input_summary"] = {k: v for k, v in report.items() if k not in ("records", "preview")}
                    result["input_mode"] = mode
                    result["data_fingerprint"] = context
                    result["navigation_range"] = navigation_range(cfg, dataset["window"])
                    submitted_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
                    submission = dict(user_id=user_id, id_source=id_source, filename=report["filename"], input_mode=mode,
                                      submitted_at=submitted_at, persisted=False, eligible=result["metrics"]["f0_5"] is not None)
                    try:
                        submission = rankings.record(result, user_id, id_source, report["filename"], mode, submitted_at)
                    except (LeaderboardError, OSError) as exc:
                        view["leaderboard_error"] = f"本次分数已计算，但排行榜保存失败：{exc}"
                    result["submission"] = submission
                    view.update(result=result, result_token=seal("result", result),
                                result_channel_groups=sensor_channel_groups(
                                    [dict(id=channel, unit="") for channel in dataset["channels"]]))
        except IdentityError as exc:
            view["identity_error"] = str(exc)
        except (DataError, OSError) as exc:
            prefix = "真实数据未配置或配置不完整：" if source == "real" else "配置或输入错误："
            view["error"] = prefix + str(exc)
        if view["dataset"] and view["dataset"]["window"]:
            ds = view["dataset"]
            cfg = ds["config"]
            bounds = navigation_range(config_for(mission, source, cfg["version"]), ds["window"])
            chart_scope = dict(mission=mission, source=source, version=cfg["version"], category=category,
                                start=cfg["start"], end=cfg["end"], custom_range=cfg.get("custom_range", False),
                               fingerprint=fingerprint(ds, category), navigation_range=bounds)
            first = view["result"]["input_predictions"][0] if view["result"] and view["result"]["input_predictions"] else None
            view["chart"] = dict(token=seal("chart", chart_scope), start=cfg["start"], end=cfg["end"],
                                 navigation_start=bounds[0], navigation_end=bounds[1],
                                  channels=[first["channel"] if first else ds["channels"][0]],
                                 date=(first["start"] if first else cfg["start"])[:10])
        try:
            view["board"] = rankings.board()
        except (LeaderboardError, OSError) as exc:
            view["leaderboard_error"] = view["leaderboard_error"] or f"排行榜读取失败：{exc}"
        modules = ("protocol", "submit", "validation", "results", "curves", "leaderboard")
        action = values.get("action", "evaluate")
        if request.method == "POST":
            active = "leaderboard" if action == "leaderboard" else "results" if view["result"] else "submit" if view["identity_error"] else error_module if view["error"] else "validation" if view["report"] else "submit"
        else:
            active = values.get("module", "protocol")
        view["active_module"] = active if active in modules else "protocol"
        view["page_meta"] = dict(active_module=view["active_module"], is_post=request.method == "POST", action=action,
            has_result=view["result"] is not None, has_report=view["report"] is not None,
            report_has_errors=bool(view["report"] and view["report"]["errors"]),
            error=view["error"], identity_error=view["identity_error"], leaderboard_error=view["leaderboard_error"])
        return render_template("index.html", **view)

    @app.get("/leaderboard")
    def leaderboard_page():
        try:
            return render_template("leaderboard.html", board=rankings.board(), error=None)
        except (LeaderboardError, OSError) as exc:
            return render_template("leaderboard.html", board=None, error=f"排行榜读取失败：{exc}"), 503

    @app.route("/api/datasets/custom", methods=["GET", "POST"])
    def custom_dataset_interface():
        return dict(status="not_implemented", enabled=False,
                    message="自定义数据集接入接口已预留，当前尚未启用。",
                    required_config=["mission_id", "version", "labels", "Category/anomaly_types", "target_channels", "start", "end"]), 501

    @app.post("/api/series")
    def raw_series():
        """A read-only display request; signed scope never changes scoring settings."""
        try:
            values = request.get_json(silent=True)
            if not isinstance(values, dict):
                raise DataError("曲线请求必须为 JSON")
            kind = values.get("kind", "chart")
            if kind not in ("chart", "result", "simulation"):
                raise DataError("曲线凭据类型无效")
            payload = unseal(values.get("token", ""), kind)
            if kind == "simulation":
                saved = load_result(payload)
                dataset, predictions = chart_dataset(payload, saved)
                chart = build_view(SimulationTelemetry(saved["telemetry"]), dataset, values.get("channels"),
                                   values.get("view_start"), values.get("view_end"), predictions,
                                   values.get("display_mode", "auto"), values.get("bandwidth_seconds"),
                                   values.get("pixel_width", 1000), app.config["CHART_MAX_POINTS"], DEFAULT_CATEGORY,
                                   bool(values.get("include_checkpoints")))
                chart["has_scored_predictions"] = True
                return chart
            predictions = []
            if kind == "result":
                saved = payload["config"]
                scope = dict(mission=saved["mission_id"], source=saved["source"], version=saved["version"],
                             category=saved["category_mode"], start=saved["start"], end=saved["end"],
                             custom_range=saved.get("custom_range", False), fingerprint=payload.get("data_fingerprint"),
                             navigation_range=payload.get("navigation_range"))
                predictions = payload["input_predictions"]
            else:
                scope = payload
            if scope.get("category") != DEFAULT_CATEGORY:
                raise DataError("评分类别已更新为固定三类，请刷新页面并重新评测")
            cfg = config_for(scope["mission"], scope["source"], scope["version"])
            kwargs = dict(start=scope["start"], end=scope["end"], confirmed=True) if scope["custom_range"] else {}
            ds = load_dataset(cfg, require_range=False, **kwargs)
            if not ds["window"] or fingerprint(ds, scope["category"]) != scope["fingerprint"]:
                raise DataError("Mission、版本、标签或评测窗口已变化，请刷新页面并重新校验；旧图表已失效")
            if "channels" in values or "view_start" in values or "view_end" in values:
                bounds = navigation_range(cfg, ds["window"])
                if scope.get("navigation_range") and scope["navigation_range"] != bounds:
                    raise DataError("数据集完整观测范围已变化，请刷新图表")
                full_cfg = dict(cfg, start=bounds[0], end=bounds[1])
                full_ds = load_dataset(full_cfg, require_range=False)
                full_ds["evaluation_window"] = ds["window"]
                chart = build_view(telemetry, full_ds, values.get("channels"), values.get("view_start"), values.get("view_end"),
                    predictions, values.get("display_mode", "auto"), values.get("bandwidth_seconds"),
                    values.get("pixel_width", 1000), app.config["CHART_MAX_POINTS"], scope["category"],
                    bool(values.get("include_checkpoints")))
                chart["has_scored_predictions"] = kind == "result"
                return chart
            chart = telemetry.window(ds, values.get("channel"), values.get("date", scope["start"][:10]),
                                     values.get("scale", "day"), predictions, app.config["CHART_MAX_POINTS"], scope["category"])
            chart["has_scored_predictions"] = kind == "result"
            return chart
        except (DataError, OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
            return dict(error=str(exc)), 400

    @app.get("/example")
    def example():
        try:
            mission, source = request.args.get("mission"), request.args.get("source")
            cfg = config_for(mission, source, request.args.get("version"))
            if source != "demo":
                raise DataError("示例仅适用于对应的演示配置；真实数据请提交算法预测")
            _, rows = read_csv(BASE / "demo_data" / mission / "predictions.csv")
            return dict(rows=rows, version=cfg["version"], mission=mission)
        except DataError as exc:
            return dict(error=str(exc)), 400

    @app.get("/demo/<mission>/<kind>.csv")
    def demo_csv(mission, kind):
        if mission not in MISSIONS or kind not in ("template", "predictions"):
            return "示例文件不存在", 404
        return send_file(BASE / "demo_data" / mission / f"{kind}.csv", as_attachment=True,
                          download_name=f"DEMO-{mission}-{kind}.csv", mimetype="text/csv")

    @app.get("/demo/<mission>/<kind>.json")
    def demo_json(mission, kind):
        if mission not in MISSIONS or kind not in ("template", "predictions"):
            return "示例文件不存在", 404
        _, rows = read_csv(BASE / "demo_data" / mission / f"{kind}.csv")
        return Response(json.dumps(rows, ensure_ascii=False, indent=2), mimetype="application/json",
                        headers={"Content-Disposition": f'attachment; filename="DEMO-{mission}-{kind}.json"'})

    @app.get("/samples/<mission>/predictions.<format>")
    def real_sample(mission, format):
        if mission not in MISSIONS or format not in ("csv", "json"):
            return "样例文件不存在", 404
        path = BASE / "sample_predictions" / f"PIPELINE-CHECK-{mission}.csv"
        if format == "csv":
            return send_file(path, as_attachment=True, download_name=path.name, mimetype="text/csv")
        _, rows = read_csv(path)
        return Response(json.dumps(rows, ensure_ascii=False, indent=2), mimetype="application/json",
            headers={"Content-Disposition": f'attachment; filename="PIPELINE-CHECK-{mission}.json"'})

    @app.get("/samples/guide")
    def real_sample_guide():
        return send_file(BASE / "sample_predictions" / "README.md", as_attachment=True,
                         download_name="ESA-prediction-samples-README.md", mimetype="text/markdown")

    @app.post("/download/<kind>")
    def download(kind):
        try:
            if kind == "errors":
                errors = unseal(request.form.get("token", ""), "errors")
                return csv_response("validation-errors.csv", ["line_or_record", "message"],
                                    [[e["line"], e["message"]] for e in errors])
            if kind != "csv":
                raise DataError("评测结果统一使用 CSV 导出")
            result = unseal(request.form.get("token", ""), "result")
            cfg = result["config"]
            filename = f"{cfg['mission_id']}-{cfg['version']}-{cfg['source']}"
            rows = result_csv_rows(result)
            return csv_response(filename + "-results.csv", rows[0], rows[1:])
        except DataError as exc:
            return render_template("error.html", message=str(exc)), 400

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_):
        return render_template("error.html", message=f"请求体超过上限。CSV／JSON 文件上限 {app.config['MAX_CSV_BYTES']} 字节，记录上限 {app.config['MAX_RECORDS']}；请缩小文件后重试。"), 413

    @app.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    return app


def csv_response(filename, header, rows):
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(header)
    for row in rows:
        # Avoid spreadsheet formula interpretation in downloadable user-derived text.
        writer.writerow(["'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v for v in row])
    return Response("\ufeff" + text.getvalue(), mimetype="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{secure_filename(filename)}"'})


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False)
