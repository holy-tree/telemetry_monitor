"""Named workspaces. Each project owns its simulator, database and archive directory."""

import asyncio
from contextlib import asynccontextmanager, closing
import json
import logging
from pathlib import Path
import re
import shutil
import sqlite3
import time
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette._utils import get_route_path

from .detectors import DetectorConfig
from .experiments import Experiments
from .server import ROOT, STATIC, create_app

LOGGER = logging.getLogger(__name__)
PROJECT_ID = re.compile(r"[0-9a-f]{32}")
LOCAL = DetectorConfig(adapter="local", algorithm="startup-mad")
SMED = DetectorConfig(adapter="agent", algorithm="smed")


class ProjectEdit(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    detector: DetectorConfig | None = None


class Workspaces:
    def __init__(self, legacy, *, agent=None, **options):
        self.legacy, self.agent, self.options = legacy, agent, options
        self.root = legacy.directory
        self.lock = asyncio.Lock()
        self.opened = {}
        self.deleting = set()
        self.in_flight = {}

    @asynccontextmanager
    async def lifespan(self, _app):
        self.root.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.root / "projects.sqlite3", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("CREATE TABLE IF NOT EXISTS projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, "
                        "detector TEXT NOT NULL, created REAL NOT NULL)")
        self.db.execute("INSERT OR IGNORE INTO projects VALUES (?, ?, ?, ?)",
                        ("legacy", "历史实验", (SMED if self.agent else LOCAL).model_dump_json(), time.time()))
        # Keep the original database and result URLs in place. Only their workspace alias is new.
        try:
            for trash in (self.root / "projects").glob(".deleted-*"):
                project_id = trash.name.removeprefix(".deleted-")
                if not PROJECT_ID.fullmatch(project_id):
                    continue
                try:
                    if self.db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone():
                        if not self.store_path(project_id).exists():
                            trash.rename(self.store_path(project_id))
                    else:
                        await asyncio.to_thread(shutil.rmtree, trash)
                except OSError:
                    LOGGER.exception("Could not reconcile deleted project directory %s", trash)
            await self.runtime("legacy")
            yield
        finally:
            try:
                for _, context in reversed(list(self.opened.values())):
                    await context.__aexit__(None, None, None)
            finally:
                self.opened.clear()
                self.db.close()

    def row(self, project_id):
        if project_id in self.deleting or (project_id != "legacy" and not PROJECT_ID.fullmatch(project_id)):
            raise HTTPException(404, "实验不存在")
        row = self.db.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "实验不存在")
        return row

    def options_for(self, project_id):
        options = dict(self.options)
        if project_id != "legacy":
            options.pop("udp_target", None)
        if project_id != "legacy" and (callback := options.get("agent_callback_url")):
            url = urlsplit(callback)
            options["agent_callback_url"] = urlunsplit(url._replace(path=f"/projects/{project_id}{url.path}"))
        return options

    def store_path(self, project_id):
        return self.root if project_id == "legacy" else self.root / "projects" / project_id

    def detector(self, project_id):
        return DetectorConfig.model_validate_json(self.row(project_id)["detector"])

    def reserve(self, owner):
        for project_id, (app, _) in self.opened.items():
            if project_id != owner and app.state.running():
                raise HTTPException(409, f"实验「{self.row(project_id)['name']}」正在运行，请先结束该实验")

    async def runtime(self, project_id):
        async with self.lock:
            self.row(project_id)
            if project_id not in self.opened:
                directory = self.store_path(project_id)
                if project_id != "legacy" and not directory.is_dir():
                    raise HTTPException(404, "实验数据目录不存在")
                store = self.legacy if project_id == "legacy" else Experiments(
                    directory, self.legacy.esa_url, local_detector=True, report_seconds=self.legacy.report_seconds,
                    esa_view_url=f"{self.legacy.esa_view_url}/projects/{project_id}")
                app = create_app(recordings=ROOT / "recordings" if project_id == "legacy" else directory / "recordings",
                                 experiments=store, agent=self.agent, project_id=project_id,
                                 detector_config=lambda: self.detector(project_id), reserve=lambda: self.reserve(project_id),
                                 **self.options_for(project_id))
                context = app.router.lifespan_context(app)
                await context.__aenter__()
                self.opened[project_id] = app, context
            return self.opened[project_id][0]

    def describe(self, row):
        project_id = row["id"]
        active = project_id in self.opened and self.opened[project_id][0].state.running()
        latest, trial = None, None
        db_path = self.store_path(project_id) / "telemetry.sqlite3"
        if db_path.is_file():
            with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as db:
                tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if "reports" in tables:
                    latest = db.execute("SELECT MAX(submitted) FROM reports WHERE status='completed'").fetchone()[0]
                if "trials" in tables:
                    trial = db.execute("SELECT json_extract(payload, '$.phase') FROM trials ORDER BY created DESC LIMIT 1").fetchone()
        return dict(id=project_id, name=row["name"], detector=json.loads(row["detector"]),
                    active=active, last_evaluation_s=latest, last_phase=trial[0] if trial else None,
                    deletable=project_id != "legacy")

    def validate_detector(self, edit):
        if edit.detector and edit.detector.adapter == "agent" and self.agent is None:
            raise HTTPException(422, "启用 Agent 检测器前，请为服务设置 --agent-url")

    async def delete(self, project_id):
        async with self.lock:
            self.row(project_id)
            if project_id == "legacy":
                raise HTTPException(409, "历史实验保留旧接口，可以在评估器清理其记录")
            runtime = self.opened.get(project_id)
            if runtime and runtime[0].state.busy():
                raise HTTPException(409, "实验仍在运行或评估，请等待结束后删除")
            if self.in_flight.get(project_id):
                raise HTTPException(409, "实验仍在处理请求，请稍后删除")
            self.deleting.add(project_id)
            folder = self.store_path(project_id)
            trash = folder.with_name(f".deleted-{project_id}")
            try:
                if runtime:
                    self.opened.pop(project_id)
                    await runtime[1].__aexit__(None, None, None)
                if folder.exists():
                    folder.rename(trash)
                try:
                    self.db.execute("DELETE FROM projects WHERE id=?", (project_id,))
                except sqlite3.Error:
                    if trash.exists():
                        trash.rename(folder)
                    raise
            except (OSError, sqlite3.Error) as exc:
                raise HTTPException(503, f"无法删除实验数据：{exc}") from exc
            finally:
                self.deleting.discard(project_id)
        if trash.exists():
            try:
                await asyncio.to_thread(shutil.rmtree, trash)
            except OSError:
                LOGGER.exception("Could not remove deleted project's directory %s", trash)


class ProjectRouter:
    def __init__(self, workspaces):
        self.workspaces = workspaces

    async def __call__(self, scope, receive, send):
        project_id, slash, tail = get_route_path(scope).removeprefix("/").partition("/")
        try:
            project = await self.workspaces.runtime(project_id)
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(scope, receive, send)
            return
        if not slash:
            await RedirectResponse(f"/projects/{project_id}/", status_code=302)(scope, receive, send)
            return
        path = "/" + tail
        child_scope = {**scope, "path": path, "root_path": "", "app_root_path": ""}
        if path in {"/api/stream", "/api/board/stream"}:
            # Live read-only streams don't hold an experiment open when it is deleted.
            await project(child_scope, receive, send)
            return
        counts = self.workspaces.in_flight
        counts[project_id] = counts.get(project_id, 0) + 1
        try:
            await project(child_scope, receive, send)
        finally:
            counts[project_id] -= 1
            if not counts[project_id]:
                del counts[project_id]


def create_workspace_app(legacy, *, agent=None, **options):
    catalog = Workspaces(legacy, agent=agent, **options)
    app = FastAPI(title="遥测实验控制台", lifespan=catalog.lifespan)

    @app.get("/", include_in_schema=False)
    def home():
        return HTMLResponse((STATIC / "projects.html").read_text(encoding="utf-8"),
                            headers={"Cache-Control": "no-cache"})

    @app.get("/api/projects")
    async def list_projects():
        rows = catalog.db.execute("SELECT * FROM projects ORDER BY created DESC").fetchall()
        return {"projects": [catalog.describe(row) for row in rows if row["id"] not in catalog.deleting],
                "agent_available": bool(agent)}

    @app.post("/api/projects", status_code=201)
    async def add_project(edit: ProjectEdit):
        catalog.validate_detector(edit)
        project_id = uuid4().hex
        folder = catalog.store_path(project_id)
        (folder / "results").mkdir(parents=True)
        config = edit.detector or (SMED if agent else LOCAL)
        catalog.db.execute("INSERT INTO projects VALUES (?, ?, ?, ?)", (project_id, edit.name, config.model_dump_json(), time.time()))
        return catalog.describe(catalog.row(project_id))

    @app.get("/api/projects/{project_id}")
    async def get_project(project_id: str):
        return catalog.describe(catalog.row(project_id))

    @app.put("/api/projects/{project_id}")
    async def edit_project(project_id: str, edit: ProjectEdit):
        prior = catalog.row(project_id)
        catalog.validate_detector(edit)
        detector = edit.detector.model_dump_json() if edit.detector else prior["detector"]
        catalog.db.execute("UPDATE projects SET name=?, detector=? WHERE id=?", (edit.name, detector, project_id))
        return catalog.describe(catalog.row(project_id))

    @app.delete("/api/projects/{project_id}", status_code=204)
    async def delete_project(project_id: str):
        await catalog.delete(project_id)
        return Response(status_code=204)

    app.mount("/projects", ProjectRouter(catalog))

    async def legacy_routes(scope, receive, send):
        child = await catalog.runtime("legacy")
        await child(scope, receive, send)

    app.mount("/", legacy_routes)
    return app
