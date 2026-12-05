from __future__ import annotations

from fastapi import APIRouter, Query, Request

from app.modules.analytics.dto import (
    AnalyticsOverviewDto,
    DeleteTrinkowUserDto,
    KocumBenimAnalyticsOverviewDto,
    KocumBenimConfigDto,
    KocumBenimUsersListDto,
    PostHogConfigDto,
    TrinkowUsersListDto,
    UpdateKocumBenimConfigDto,
    UpdatePostHogConfigDto,
    UpdateTrinkowUserStatusDto,
)

router = APIRouter(prefix="/v1/analytics", tags=["analytics"])


@router.get("/trinkow", response_model=AnalyticsOverviewDto)
async def get_trinkow_analytics(
    request: Request,
    time_range: str = Query(default="7d", pattern="^(24h|7d|30d)$"),
) -> AnalyticsOverviewDto:
    service = request.app.state.analytics_service
    return await service.get_overview(time_range=time_range)


@router.get("/trinkow/export")
async def export_trinkow_analytics_json(
    request: Request,
    time_range: str = Query(default="7d", pattern="^(24h|7d|14d|30d|90d|custom)$"),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    include_summary: bool = Query(default=True),
    include_paywall: bool = Query(default=True),
    include_screens_and_events: bool = Query(default=True),
    include_event_stream: bool = Query(default=True),
    include_users_summary: bool = Query(default=True),
    event_filter: str = Query(default="all", pattern="^(all|paywall|errors|core)$"),
    event_limit: int = Query(default=300, ge=10, le=1000),
) -> dict[str, object]:
    service = request.app.state.analytics_service
    admin_service = request.app.state.trinkow_admin_service
    return await service.export_ai_json(
        time_range=time_range,
        start_date=start_date,
        end_date=end_date,
        include_summary=include_summary,
        include_paywall=include_paywall,
        include_screens_and_events=include_screens_and_events,
        include_event_stream=include_event_stream,
        include_users_summary=include_users_summary,
        event_filter=event_filter,
        event_limit=event_limit,
        trinkow_admin_service=admin_service,
    )


@router.get("/config", response_model=PostHogConfigDto)
async def get_analytics_config(request: Request) -> PostHogConfigDto:
    service = request.app.state.analytics_service
    return service.config_status()


@router.post("/config", response_model=PostHogConfigDto)
async def update_analytics_config(
    payload: UpdatePostHogConfigDto, request: Request
) -> PostHogConfigDto:
    service = request.app.state.analytics_service
    service.update_key(payload.personal_api_key, payload.project_id)
    return service.config_status()


@router.get("/trinkow/users", response_model=TrinkowUsersListDto)
async def get_trinkow_users(
    request: Request,
    q: str | None = Query(default=None),
    filter: str | None = Query(default=None, pattern="^(all|today|premium|suspended)?$"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
) -> TrinkowUsersListDto:
    service = request.app.state.trinkow_admin_service
    return await service.list_users(search=q, filter_type=filter, page=page, limit=limit)


@router.patch("/trinkow/users/{user_id}/status")
async def update_trinkow_user_status(
    user_id: str,
    payload: UpdateTrinkowUserStatusDto,
    request: Request,
) -> dict[str, object]:
    service = request.app.state.trinkow_admin_service
    return await service.update_user_status(user_id=user_id, askida=payload.askida)


@router.delete("/trinkow/users/{user_id}")
async def delete_trinkow_user(
    user_id: str,
    payload: DeleteTrinkowUserDto,
    request: Request,
) -> dict[str, str]:
    service = request.app.state.trinkow_admin_service
    return await service.delete_user(user_id=user_id, admin_password=payload.admin_password)


# ==============================================================================
# KOÇUM BENİM ANALİTİK & KULLANICI UÇ NOKTALARI
# ==============================================================================


@router.get("/kocum-benim", response_model=KocumBenimAnalyticsOverviewDto)
async def get_kocum_benim_analytics(
    request: Request,
    time_range: str = Query(default="7d", pattern="^(24h|7d|30d)$"),
) -> KocumBenimAnalyticsOverviewDto:
    service = request.app.state.kocum_benim_analytics_service
    return await service.get_overview(time_range=time_range)


@router.get("/kocum-benim/config", response_model=KocumBenimConfigDto)
async def get_kocum_benim_config(request: Request) -> KocumBenimConfigDto:
    service = request.app.state.kocum_benim_analytics_service
    return service.config_status()


@router.post("/kocum-benim/config", response_model=KocumBenimConfigDto)
async def update_kocum_benim_config(
    payload: UpdateKocumBenimConfigDto,
    request: Request,
    verify: bool = Query(default=False),
) -> KocumBenimConfigDto:
    service = request.app.state.kocum_benim_analytics_service
    status = service.update_config(payload)
    if verify:
        return await service.test_connections()
    return status


@router.post("/kocum-benim/test", response_model=KocumBenimConfigDto)
async def test_kocum_benim_connections(request: Request) -> KocumBenimConfigDto:
    service = request.app.state.kocum_benim_analytics_service
    return await service.test_connections()


@router.get("/kocum-benim/users", response_model=KocumBenimUsersListDto)
async def get_kocum_benim_users(
    request: Request,
    q: str | None = Query(default=None),
    filter: str | None = Query(
        default=None,
        pattern="^(all|today|active_7d|premium|onboarding_done|onboarding_pending|with_coach|teachers)?$",
    ),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=100),
) -> KocumBenimUsersListDto:
    service = request.app.state.kocum_benim_analytics_service
    return await service.list_users(search=q, filter_type=filter, page=page, limit=limit)


@router.get("/kocum-benim/export")
async def export_kocum_benim_analytics_json(
    request: Request,
    time_range: str = Query(default="7d", pattern="^(24h|7d|14d|30d|90d|custom)$"),
    start_date: str | None = Query(default=None),
    end_date: str | None = Query(default=None),
    include_summary: bool = Query(default=True),
    include_premium: bool = Query(default=True),
    include_screens_and_events: bool = Query(default=True),
    include_event_stream: bool = Query(default=True),
    include_users_summary: bool = Query(default=False),
    event_filter: str = Query(default="all", pattern="^(all|paywall|errors|core)$"),
    event_limit: int = Query(default=300, ge=10, le=1000),
) -> dict[str, object]:
    service = request.app.state.kocum_benim_analytics_service
    return await service.export_ai_json(
        time_range=time_range,
        start_date=start_date,
        end_date=end_date,
        include_summary=include_summary,
        include_premium=include_premium,
        include_screens_and_events=include_screens_and_events,
        include_event_stream=include_event_stream,
        include_users_summary=include_users_summary,
        event_filter=event_filter,
        event_limit=event_limit,
    )
