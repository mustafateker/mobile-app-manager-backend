from __future__ import annotations

from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field


def to_camel(value: str) -> str:
    head, *tail = value.split("_")
    return head + "".join(word.title() for word in tail)


class ScreenViewDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    screen: str
    screen_title: str
    views: int
    unique_visitors: int
    percentage: float


class FunnelStepDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    step_id: str
    title: str
    count: int
    conversion_rate: float
    dropoff_rate: float
    dropoff_count: int


class PaywallAnalysisDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    steps: List[FunnelStepDto]
    dismissed_count: int
    cancelled_count: int
    failed_count: int
    dismiss_reasons: dict[str, int]
    selected_packages: dict[str, int]
    overall_conversion: float


class LiveEventDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    id: str
    event: str
    event_display: str
    timestamp: str
    screen_name: Optional[str] = None
    city: Optional[str] = None
    country: Optional[str] = None
    os: Optional[str] = None
    device_type: Optional[str] = None


class PostHogConfigDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    configured: bool
    connected: bool
    project_id: str
    host: str
    has_api_key: bool


class UpdatePostHogConfigDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    personal_api_key: str
    project_id: Optional[str] = None


class TrinkowDailyPointDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    date: str
    events: int
    active_users: int


class AnalyticsOverviewDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    config: PostHogConfigDto
    total_events: int
    active_users: int
    dau: int = 0
    wau: int = 0
    mau: int = 0
    stickiness_pct: float = 0.0
    top_screen: str
    screens: List[ScreenViewDto]
    paywall: PaywallAnalysisDto
    recent_events: List[LiveEventDto]
    top_events: List["KocumBenimEventStatDto"] = Field(default_factory=list)
    daily_trend: List[TrinkowDailyPointDto] = Field(default_factory=list)
    os_breakdown: List["KocumBenimPlatformStatDto"] = Field(default_factory=list)
    city_breakdown: List["KocumBenimPlatformStatDto"] = Field(default_factory=list)
    app_versions: List["KocumBenimPlatformStatDto"] = Field(default_factory=list)
    behavior_summary: str
    time_range: str


class TrinkowUserPremiumDto(BaseModel):
    active: bool
    lifetime: bool = False
    expires_at: Optional[str] = None
    product: Optional[str] = None
    store: Optional[str] = None
    environment: Optional[str] = None


class TrinkowUserDto(BaseModel):
    id: str
    email: str
    provider: str
    created_at: Optional[str] = None
    is_today: bool = False
    suspended: bool = False
    premium: TrinkowUserPremiumDto


class TrinkowUsersListDto(BaseModel):
    items: List[TrinkowUserDto]
    total_users: int
    today_users: int
    premium_users: int
    suspended_users: int
    page: int
    limit: int
    total_pages: int


class UpdateTrinkowUserStatusDto(BaseModel):
    askida: bool


class DeleteTrinkowUserDto(BaseModel):
    admin_password: str = Field(alias="adminPassword")


# ==============================================================================
# KOÇUM BENİM ANALİTİK & KULLANICI YÖNETİMİ DTO'LARI
# ==============================================================================


class KocumBenimConfigDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    posthog_configured: bool
    posthog_connected: bool
    posthog_project_id: str
    posthog_host: str
    has_posthog_api_key: bool
    posthog_error: Optional[str] = None
    posthog_hint: Optional[str] = None
    mongodb_configured: bool
    mongodb_connected: bool
    mongodb_db: str
    mongodb_error: Optional[str] = None
    mongodb_hint: Optional[str] = None
    revenuecat_configured: bool
    revenuecat_connected: bool
    revenuecat_error: Optional[str] = None
    revenuecat_hint: Optional[str] = None


class UpdateKocumBenimConfigDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    posthog_personal_api_key: Optional[str] = None
    posthog_project_id: Optional[str] = None
    posthog_host: Optional[str] = None
    mongodb_uri: Optional[str] = None
    mongodb_db: Optional[str] = None
    revenuecat_secret_key: Optional[str] = None


class KocumBenimDailyPointDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    date: str
    new_users: int
    active_users: int
    focus_minutes: int
    focus_sessions: int
    tasks_completed: int
    questions_asked: int
    posthog_events: int


class KocumBenimGradeStatDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    grade: str
    student_count: int
    percentage: float
    avg_xp: int
    avg_streak: float
    onboarding_rate: float


class KocumBenimEventStatDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    event: str
    label: str
    count: int
    unique_users: int


class KocumBenimPlatformStatDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    name: str
    count: int
    percentage: float


class KocumBenimPremiumSummaryDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    pro_students_active: int
    pro_monthly_count: int
    pro_yearly_count: int
    pro_lifetime_count: int
    pro_trial_count: int
    pro_app_store_count: int
    pro_play_store_count: int
    pro_sandbox_count: int
    estimated_mrr_try: float
    estimated_arr_try: float
    student_pro_conversion_rate: float
    revenuecat_source: str
    total_teachers: int
    active_premium_teachers: int
    lifetime_premium_teachers: int
    expired_premium_teachers: int
    free_teachers: int
    paywall_opened: int
    paywall_purchased: int
    paywall_restored: int
    paywall_dismissed: int
    paywall_errors: int
    purchases_restored: int
    paywall_conversion_rate: float
    steps: List[FunnelStepDto]


class KocumBenimEngagementDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    dau: int
    wau: int
    mau: int
    stickiness_pct: float
    new_today: int
    new_last_7d: int
    new_last_30d: int
    total_students: int
    total_teachers: int
    total_admins: int
    onboarding_completed: int
    onboarding_pending: int
    onboarding_rate: float
    students_with_coach: int
    independent_students: int
    push_token_users: int
    push_coverage_rate: float
    active_streak_users: int
    avg_streak: float
    max_streak: int
    total_xp: int
    focus_sessions_total: int
    focus_sessions_period: int
    focus_minutes_total: int
    focus_minutes_period: int
    focus_avg_minutes: float
    focus_completion_rate: float
    tasks_total: int
    tasks_completed: int
    tasks_completion_rate: float
    tasks_period_completed: int
    questions_total: int
    questions_answered: int
    questions_resolution_rate: float
    questions_period: int
    lessons_total: int
    lessons_upcoming: int
    notifications_total: int
    notifications_read: int
    notifications_read_rate: float
    auth_providers: dict[str, int]


class KocumBenimAnalyticsOverviewDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    config: KocumBenimConfigDto
    time_range: str
    behavior_summary: str
    engagement: KocumBenimEngagementDto
    premium: KocumBenimPremiumSummaryDto
    activation_funnel: List[FunnelStepDto]
    daily_trend: List[KocumBenimDailyPointDto]
    grade_distribution: List[KocumBenimGradeStatDto]
    posthog_total_events: int
    posthog_active_users: int
    posthog_top_screen: str
    screens: List[ScreenViewDto]
    top_events: List[KocumBenimEventStatDto]
    os_breakdown: List[KocumBenimPlatformStatDto]
    city_breakdown: List[KocumBenimPlatformStatDto]
    app_versions: List[KocumBenimPlatformStatDto]
    recent_events: List[LiveEventDto]


class KocumBenimUserPremiumDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    active: bool
    source: str
    plan: Optional[str] = None
    store: Optional[str] = None
    expires_at: Optional[str] = None
    lifetime: bool = False
    environment: Optional[str] = None


class KocumBenimUserDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    id: int
    name: str
    email: str
    role: str
    grade: Optional[str] = None
    provider: str
    created_at: Optional[str] = None
    is_today: bool = False
    last_active_date: Optional[str] = None
    is_active_today: bool = False
    is_active_7d: bool = False
    onboarding_completed: bool = False
    has_push_token: bool = False
    teacher_name: Optional[str] = None
    streak: int = 0
    xp: int = 0
    focus_minutes: int = 0
    focus_sessions: int = 0
    tasks_completed: int = 0
    tasks_total: int = 0
    questions_count: int = 0
    premium: KocumBenimUserPremiumDto


class KocumBenimUsersListDto(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)

    items: List[KocumBenimUserDto]
    total_users: int
    total_students: int
    total_teachers: int
    today_users: int
    active_7d_users: int
    premium_users: int
    onboarding_done_users: int
    page: int
    limit: int
    total_pages: int
    mongodb_connected: bool
    revenuecat_connected: bool


AnalyticsOverviewDto.model_rebuild()
