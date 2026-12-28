import json
from datetime import date

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .ai import DeepSeek
from . import contributions, enterprise, experience_context, operations, pilot_trials, smart
from .weather import Weather
from .db import CURRENT_ROWS, ROOT, Database, ProjectError, database_path, experience_row, get_experience, region_progress
from .models import Category, Confirm, DraftRevision, Experience, Interview, LABELS, Scope, StartDraft
from .service import confirm_draft, interview_step, make_draft, resume_draft, transition_draft


def create_app(path: Optional[Path] = None, provider=None, weather=None):
    database = Database(path or database_path())
    model = provider if provider is not None else DeepSeek(ROOT)

    @asynccontextmanager
    async def lifespan(_app):
        database.initialize()
        yield

    app = FastAPI(title="平行门店", version="5.1.0", description="AI 经验中心、平行门店推演与贡献复核", lifespan=lifespan)

    @app.exception_handler(ProjectError)
    async def project_error(_request: Request, error: ProjectError):
        return JSONResponse(status_code=error.status, content={"detail": str(error)})

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, error: RequestValidationError):
        fields = []
        for item in error.errors()[:5]:
            loc = item["loc"]
            field = next((LABELS[k] for k in reversed(loc) if k in LABELS), None)
            if field:
                fields.append(field)
        detail = "请检查必填项、字段格式及价格参数范围。"
        if fields:
            detail = "请检查以下字段的内容或取值范围：" + "、".join(dict.fromkeys(fields)) + "。"
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.get("/api/config")
    def config():
        with database.connect() as db:
            regions = [dict(row) for row in db.execute("SELECT * FROM regions ORDER BY rowid")]
            for region in regions:
                region["stores"] = [dict(row) for row in db.execute(
                    "SELECT * FROM stores WHERE region_id=? ORDER BY rowid", (region["id"],),
                )]
        return {"regions": regions, "model_configured": model.configured}

    @app.get("/api/products")
    def products():
        with database.connect() as db:
            return enterprise.product_catalog(db)

    @app.get("/api/regions/{region}/progress")
    def progress(region: str, as_of: Optional[date] = None):
        with database.connect() as db:
            return region_progress(db, region, as_of)

    @app.get("/api/regions/{region}/simulation")
    def simulation(region: str):
        with database.connect() as db:
            status = region_progress(db, region)
        if not status["open"]:
            return JSONResponse(status_code=409, content={"detail": "当前区域尚未满足开放条件。", **status})
        return {**status, "message": "区域已开放平行门店经营推演。"}

    @app.get("/api/regions/{region}/experiences")
    def experiences(region: str, store: Optional[str] = None, category: Optional[Category] = None,
                    q: str = Query(default="", max_length=100)):
        with database.connect() as db:
            if not db.execute("SELECT 1 FROM regions WHERE id=?", (region,)).fetchone():
                raise ProjectError(404, "区域不存在。")
            params = [region]
            query = CURRENT_ROWS + " WHERE e.region_id=? AND v.version=e.current_version"
            if store:
                query += " AND e.store_id=?"
                params.append(store)
            if category:
                query += " AND v.category=?"
                params.append(category)
            rows = db.execute(query + " ORDER BY v.updated_at DESC, e.id", params)
            needle = q.strip().casefold()
            items = []
            for row in rows:
                if needle:
                    values = json.loads(row["data"])
                    searchable = [row[key] for key in ("id", "store_name", "manager_name")]
                    searchable.extend(str(value) for key, value in values.items() if key in LABELS and value is not None)
                    if not any(needle in value.casefold() for value in searchable):
                        continue
                items.append(experience_row(row))
            return items

    @app.get("/api/regions/{region}/experiences/{experience_id}")
    def detail(region: str, experience_id: str, version: Optional[int] = Query(default=None, ge=1)):
        with database.connect() as db:
            row = get_experience(db, region, experience_id, version)
            result = experience_row(row, detail=True)
            result.update(experience_context.version_details(db, experience_id, row["version"],
                                                                   Experience.model_validate_json(row["data"]), row["store_id"]))
            result["reliability"] = pilot_trials.reliability(db,experience_id,row["version"])
            result["versions"] = [dict(item) for item in db.execute(
                "SELECT version, updated_at FROM experience_versions WHERE experience_id=? ORDER BY version DESC",
                (experience_id,),
            )]
        return result

    @app.post("/api/experiences/{experience_id}/edit", status_code=201)
    def edit_experience(experience_id: str, scope: Scope):
        return make_draft(database, scope, "manual", experience_id)

    @app.post("/api/drafts", status_code=201)
    def start_draft(request: StartDraft):
        if request.mode == "interview" and not model.configured:
            raise ProjectError(503, "DeepSeek 尚未配置。请使用手工录入。")
        return make_draft(database, request.scope, request.mode)

    @app.post("/api/drafts/{draft_id}/resume")
    def resume(draft_id: str, scope: Scope):
        return resume_draft(database, draft_id, scope)

    @app.post("/api/drafts/{draft_id}/interview")
    def interview(draft_id: str, request: Interview):
        result, failure = interview_step(database, model, draft_id, request)
        if failure:
            return JSONResponse(status_code=failure.status, content={"detail": str(failure), "draft": result})
        return result

    @app.post("/api/drafts/{draft_id}/manual")
    def manual(draft_id: str, request: DraftRevision):
        return transition_draft(database, draft_id, request)

    @app.post("/api/drafts/{draft_id}/cancel")
    def cancel(draft_id: str, request: DraftRevision):
        return transition_draft(database, draft_id, request, discard=True)

    @app.post("/api/drafts/{draft_id}/confirm", status_code=201)
    def confirm(draft_id: str, request: Confirm):
        row = confirm_draft(database, draft_id, request)
        result = experience_row(row, detail=True)
        with database.connect() as db:
            result.update(experience_context.version_details(db, row["id"], row["version"],
                                                                   Experience.model_validate_json(row["data"]), row["store_id"]))
        return result

    app.include_router(operations.router(database, model))
    app.include_router(contributions.router(database))
    weather_tool = weather if weather is not None else Weather()
    app.include_router(pilot_trials.router(database,weather_tool.clock))
    app.include_router(enterprise.router(database))
    app.include_router(smart.router(database, model, weather_tool))
    app.include_router(experience_context.router(database))

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(str(ROOT / "frontend" / "index.html"))

    app.mount("/assets", StaticFiles(directory=str(ROOT / "frontend")), name="assets")
    return app


app = create_app()
