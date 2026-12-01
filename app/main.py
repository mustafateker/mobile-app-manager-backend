from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from starlette.middleware.sessions import SessionMiddleware

from app.config import Settings, read_settings
from app.database import Database
from app.modules.apps.controller import router as apps_router
from app.modules.apps.service import AppService
from app.modules.aso.controller import router as aso_router
from app.modules.aso.service import AsoBeastError, AsoBeastService
from app.modules.auth.controller import router as auth_router
from app.modules.auth.service import AuthService, LoginRateLimiter
from app.modules.dashboard.controller import router as dashboard_router
from app.modules.dashboard.service import DashboardService
from app.modules.maps.controller import router as maps_router
from app.modules.maps.service import MapsService, MapsServiceError
from app.modules.analytics.controller import router as analytics_router
from app.modules.analytics.kocum_benim_service import KocumBenimAnalyticsService
from app.modules.analytics.service import AnalyticsService
from app.modules.analytics.trinkow_admin_service import (
    TrinkowAdminAuthError,
    TrinkowAdminError,
    TrinkowAdminService,
)


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or read_settings()
    database = Database(config.database_path)
    app_service = AppService(database)
    aso_service = AsoBeastService(str(config.asobeast_base_url), config.asobeast_api_token)
    maps_service = MapsService(str(config.maps_base_url), config.maps_api_key)
    analytics_service = AnalyticsService(
        str(config.posthog_host),
        config.posthog_project_id,
        config.posthog_personal_api_key,
    )
    trinkow_admin_service = TrinkowAdminService(
        str(config.trinkow_api_base_url),
        config.trinkow_admin_token,
        config.admin_password,
    )
    kocumbenim_analytics_service = KocumBenimAnalyticsService(
        database=database,
        posthog_host=str(config.kocumbenim_posthog_host),
        posthog_project_id=config.kocumbenim_posthog_project_id,
        posthog_personal_api_key=config.kocumbenim_posthog_personal_api_key,
        mongodb_uri=config.kocumbenim_mongodb_uri,
        mongodb_db=config.kocumbenim_mongodb_db,
        revenuecat_secret_key=config.kocumbenim_revenuecat_secret_key,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        database.close()

    app = FastAPI(title="Mobile App Manager Backend", version="1.0.0", lifespan=lifespan)
    app.state.settings = config
    app.state.database = database
    app.state.app_service = app_service
    app.state.aso_service = aso_service
    app.state.maps_service = maps_service
    app.state.analytics_service = analytics_service
    app.state.trinkow_admin_service = trinkow_admin_service
    app.state.kocum_benim_analytics_service = kocumbenim_analytics_service
    app.state.auth_service = AuthService(config)
    app.state.login_rate_limiter = LoginRateLimiter()
    app.state.dashboard_service = DashboardService(app_service, aso_service)

    @app.middleware("http")
    async def security_and_auth(request: Request, call_next):
        if (
            request.url.path.startswith("/v1/")
            and request.url.path.rstrip("/") not in ("/v1/auth/login", "/v1/auth/logout")
            and request.method != "OPTIONS"
            and request.session.get("user") != "admin"
        ):
            return JSONResponse(status_code=401, content={"message": "Oturum gerekli."})
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=400,
            content={
                "message": "Gönderilen alanları kontrol edin.",
                "issues": jsonable_encoder(error.errors()),
            },
        )

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, error: HTTPException) -> JSONResponse:
        detail = error.detail if isinstance(error.detail, str) else "İstek başarısız oldu."
        return JSONResponse(status_code=error.status_code, content={"message": detail})

    @app.exception_handler(AsoBeastError)
    async def asobeast_error(_: Request, error: AsoBeastError) -> JSONResponse:
        if error.status_code is None:
            status_code = 503
        elif 400 <= error.status_code < 500:
            status_code = 422
        else:
            status_code = 502
        return JSONResponse(status_code=status_code, content={"message": str(error)})

    @app.exception_handler(MapsServiceError)
    async def maps_error(_: Request, error: MapsServiceError) -> JSONResponse:
        if error.status_code is None:
            status_code = 503
        elif 400 <= error.status_code < 500:
            status_code = error.status_code
        else:
            status_code = 502
        return JSONResponse(status_code=status_code, content={"message": str(error)})

    @app.exception_handler(TrinkowAdminAuthError)
    async def trinkow_admin_auth_error(_: Request, error: TrinkowAdminAuthError) -> JSONResponse:
        return JSONResponse(status_code=401, content={"message": str(error)})

    @app.exception_handler(TrinkowAdminError)
    async def trinkow_admin_error(_: Request, error: TrinkowAdminError) -> JSONResponse:
        return JSONResponse(status_code=error.status_code, content={"message": str(error)})

    @app.exception_handler(sqlite3.IntegrityError)
    async def database_conflict(_: Request, __: sqlite3.IntegrityError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"message": "Bu slug zaten kullanılıyor."})

    @app.get("/health")
    async def health() -> dict[str, object]:
        return {
            "status": "ok",
            "asobeastConfigured": aso_service.configured,
            "mapsConfigured": maps_service.configured,
        }

    web_origin_str = str(config.web_origin).rstrip("/")
    cors_origins = [web_origin_str]
    if "localhost" in web_origin_str:
        alt_origin = web_origin_str.replace("localhost", "127.0.0.1")
        if alt_origin not in cors_origins:
            cors_origins.append(alt_origin)
    elif "127.0.0.1" in web_origin_str:
        alt_origin = web_origin_str.replace("127.0.0.1", "localhost")
        if alt_origin not in cors_origins:
            cors_origins.append(alt_origin)

    allow_origin_regex = (
        r"^https?://(localhost|127\.0\.0\.1|0\.0\.0\.0)(:\d+)?$"
        if config.node_env == "development"
        else None
    )

    app.add_middleware(
        SessionMiddleware,
        secret_key=config.session_secret,
        session_cookie="mam_session",
        max_age=60 * 60 * 12,
        same_site=config.session_same_site,
        https_only=config.node_env == "production",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_origin_regex=allow_origin_regex,
        allow_credentials=True,
        allow_methods=["GET", "HEAD", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    app.include_router(auth_router)
    app.include_router(apps_router)
    app.include_router(dashboard_router)
    app.include_router(aso_router)
    app.include_router(maps_router)
    app.include_router(analytics_router)
    return app
