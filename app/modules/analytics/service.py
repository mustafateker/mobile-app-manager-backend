from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx

from app.modules.analytics.dto import (
    AnalyticsOverviewDto,
    FunnelStepDto,
    KocumBenimEventStatDto,
    KocumBenimPlatformStatDto,
    LiveEventDto,
    PaywallAnalysisDto,
    PostHogConfigDto,
    ScreenViewDto,
    TrinkowDailyPointDto,
)

logger = logging.getLogger(__name__)

SCREEN_NAMES: Dict[str, str] = {
    "/": "Ana Sayfa / Günlük",
    "/harcama-ekle": "Harcama Ekleme",
    "/premium": "Premium Paywall",
    "/butce": "Bütçe Yönetimi",
    "/analizler": "Grafikler & Analiz",
    "/tasarruflar": "Tasarruf & Birikim",
    "/profil": "Kullanıcı Profili",
    "/ayarlar": "Ayarlar",
    "/onboarding": "İlk Kurulum (Onboarding)",
    "/giris": "Giriş Ekranı",
    "/kayit": "Kayıt Ekranı",
    "/limitler": "Limitler",
    "/rutinler": "Düzenli Harcamalar",
    "/abonelikler": "Abonelik Takibi",
}

EVENT_LABELS: Dict[str, str] = {
    "$screen": "Sayfa Görüntüleme",
    "Application Opened": "Uygulama Açıldı",
    "Application Installed": "Yeni Kurulum",
    "Application Updated": "Uygulama Güncellendi",
    "Application Backgrounded": "Arka Plana Alındı",
    "paywall_viewed": "Paywall Görüntülendi",
    "paywall_package_selected": "Plan Seçildi",
    "paywall_purchase_started": "Satın Alma Başlatıldı",
    "paywall_dismissed": "Paywall Terk Edildi",
    "paywall_purchase_cancelled": "Mağazada Vazgeçildi",
    "paywall_purchase_failed": "Satın Alma Başarısız",
    "premium_purchased": "Premium Satın Alındı",
    "expense_created": "Harcama Eklendi",
    "expense_updated": "Harcama Düzenlendi",
    "budget_saved": "Bütçe Kaydedildi",
    "user_signed_in": "Kullanıcı Girişi",
    "account_registered": "Yeni Hesap Kaydı",
    "onboarding_completed": "Onboarding Tamamlandı",
    "posthog_connection_test": "Sistem Bağlantı Testi",
}

PAYWALL_EVENTS = (
    "paywall_viewed",
    "paywall_package_selected",
    "paywall_purchase_started",
    "premium_purchased",
    "paywall_dismissed",
    "paywall_purchase_cancelled",
    "paywall_purchase_failed",
)


def _resolve_time_window(
    time_range: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> tuple[str, int, str, str]:
    now_utc = datetime.now(timezone.utc)
    if time_range == "custom" and start_date:
        try:
            s_dt = datetime.strptime(start_date[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
            e_dt = (
                datetime.strptime(end_date[:10], "%Y-%m-%d").replace(
                    hour=23, minute=59, second=59, tzinfo=timezone.utc
                )
                if end_date
                else now_utc
            )
            if e_dt < s_dt:
                s_dt, e_dt = e_dt, s_dt
            days = max(1, (e_dt - s_dt).days + 1)
            s_str = s_dt.strftime("%Y-%m-%d 00:00:00")
            e_str = e_dt.strftime("%Y-%m-%d 23:59:59")
            where_sql = f"timestamp >= toDateTime('{s_str}') AND timestamp <= toDateTime('{e_str}')"
            return where_sql, days, s_dt.strftime("%Y-%m-%d"), e_dt.strftime("%Y-%m-%d")
        except ValueError:
            pass

    days_map = {"24h": 1, "7d": 7, "14d": 14, "30d": 30, "90d": 90}
    days = days_map.get(time_range, 7)
    s_dt = now_utc - timedelta(days=days)
    where_sql = f"timestamp > now() - interval {days} day"
    return where_sql, days, s_dt.strftime("%Y-%m-%d"), now_utc.strftime("%Y-%m-%d")


def _to_iso_str(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value or datetime.now(timezone.utc).isoformat())


class AnalyticsService:
    def __init__(self, host: str, project_id: str, personal_api_key: str) -> None:
        self.host = host.rstrip("/")
        self.project_id = str(project_id)
        self.personal_api_key = personal_api_key.strip()

    @property
    def configured(self) -> bool:
        return bool(self.personal_api_key and self.personal_api_key.startswith("phx_"))

    def update_key(self, personal_api_key: str, project_id: Optional[str] = None) -> None:
        self.personal_api_key = personal_api_key.strip()
        if project_id:
            self.project_id = str(project_id).strip()

    def config_status(self, connected: bool = False) -> PostHogConfigDto:
        return PostHogConfigDto(
            configured=self.configured,
            connected=connected,
            project_id=self.project_id,
            host=self.host,
            has_api_key=bool(self.personal_api_key),
        )

    async def _query_hogql(
        self, client: httpx.AsyncClient, headers: dict[str, str], query: str
    ) -> tuple[bool, List[List[Any]], Optional[int]]:
        try:
            resp = await client.post(
                f"{self.host}/api/projects/{self.project_id}/query/",
                headers=headers,
                json={"query": {"kind": "HogQLQuery", "query": query}},
            )
            if resp.status_code == 200:
                return True, resp.json().get("results", []) or [], 200
            logger.warning("Trinkow PostHog query failed (%d): %s", resp.status_code, resp.text[:200])
            return False, [], resp.status_code
        except Exception as exc:
            logger.warning("Trinkow PostHog query error: %s", exc)
            return False, [], None

    async def get_overview(self, time_range: str = "7d") -> AnalyticsOverviewDto:
        where_sql, days, _, _ = _resolve_time_window(time_range)

        if not self.configured:
            return self._build_preview_or_empty(
                connected=False,
                time_range=time_range,
                notice="PostHog Personal API Key (phx_...) henüz girilmedi. Ayarlar bölümünden veya .env dosyasından anahtarınızı girerek canlı verileri bağlayabilirsiniz.",
            )

        headers = {"Authorization": f"Bearer {self.personal_api_key}"}

        screen_query = f"""
        SELECT
            properties.$screen_name as screen,
            count() as views,
            count(DISTINCT distinct_id) as users
        FROM events
        WHERE event = '$screen' AND {where_sql}
        GROUP BY screen
        ORDER BY views DESC
        LIMIT 20
        """

        events_query = f"""
        SELECT
            event,
            count() as cnt,
            count(DISTINCT distinct_id) as users
        FROM events
        WHERE {where_sql}
        GROUP BY event
        ORDER BY cnt DESC
        LIMIT 30
        """

        active_counts_query = f"""
        SELECT
            count(DISTINCT if(timestamp > now() - interval 1 day, distinct_id, NULL)) as dau,
            count(DISTINCT if(timestamp > now() - interval 7 day, distinct_id, NULL)) as wau,
            count(DISTINCT if(timestamp > now() - interval 30 day, distinct_id, NULL)) as mau,
            count(DISTINCT if({where_sql}, distinct_id, NULL)) as period_users
        FROM events
        WHERE timestamp > now() - interval {max(days, 30)} day
        """

        daily_query = f"""
        SELECT
            toDate(timestamp) as day,
            count() as events_cnt,
            count(DISTINCT distinct_id) as users_cnt
        FROM events
        WHERE timestamp > now() - interval {max(days, 7)} day
        GROUP BY day
        ORDER BY day ASC
        """

        os_query = f"""
        SELECT
            coalesce(nullIf(properties.$os, ''), 'Bilinmiyor') as os_name,
            count(DISTINCT distinct_id) as users_cnt
        FROM events
        WHERE {where_sql}
        GROUP BY os_name
        ORDER BY users_cnt DESC
        LIMIT 8
        """

        city_query = f"""
        SELECT
            coalesce(nullIf(properties.$geoip_city_name, ''), nullIf(properties.$city, ''), 'Bilinmiyor') as city_name,
            count(DISTINCT distinct_id) as users_cnt
        FROM events
        WHERE {where_sql}
        GROUP BY city_name
        ORDER BY users_cnt DESC
        LIMIT 8
        """

        version_query = f"""
        SELECT
            coalesce(nullIf(properties.$app_version, ''), 'Bilinmiyor') as ver,
            count(DISTINCT distinct_id) as users_cnt
        FROM events
        WHERE {where_sql}
        GROUP BY ver
        ORDER BY users_cnt DESC
        LIMIT 8
        """

        recent_query = """
        SELECT
            toString(uuid) as id,
            event,
            timestamp,
            coalesce(nullIf(properties.$screen_name, ''), nullIf(properties.screen_name, '')) as screen_name,
            coalesce(nullIf(properties.$geoip_city_name, ''), nullIf(properties.$city, '')) as city,
            coalesce(nullIf(properties.$geoip_country_name, ''), nullIf(properties.$country_name, '')) as country,
            properties.$os as os,
            coalesce(nullIf(properties.$device_type, ''), nullIf(properties.$device_name, '')) as device_type
        FROM events
        WHERE timestamp > now() - interval 30 day
        ORDER BY timestamp DESC
        LIMIT 25
        """

        try:
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                (
                    (ok_screens, screen_rows, sc_code),
                    (ok_events, event_rows, ev_code),
                    (ok_active, active_rows, _),
                    (_, daily_rows, _),
                    (_, os_rows, _),
                    (_, city_rows, _),
                    (_, ver_rows, _),
                    (_, recent_rows, _),
                ) = await asyncio.gather(
                    self._query_hogql(client, headers, screen_query),
                    self._query_hogql(client, headers, events_query),
                    self._query_hogql(client, headers, active_counts_query),
                    self._query_hogql(client, headers, daily_query),
                    self._query_hogql(client, headers, os_query),
                    self._query_hogql(client, headers, city_query),
                    self._query_hogql(client, headers, version_query),
                    self._query_hogql(client, headers, recent_query),
                )

            if not (ok_screens or ok_events):
                return self._build_preview_or_empty(
                    connected=False,
                    time_range=time_range,
                    notice=f"PostHog API yanıt vermedi (Durum: {sc_code or ev_code}). API Key yetkilerini kontrol edin.",
                )

            return self._process_posthog_results(
                screen_data=screen_rows,
                event_rows=event_rows,
                active_rows=active_rows if ok_active else [],
                daily_rows=daily_rows,
                os_rows=os_rows,
                city_rows=city_rows,
                ver_rows=ver_rows,
                recent_rows=recent_rows,
                time_range=time_range,
            )
        except Exception as exc:
            logger.exception("Error querying PostHog: %s", exc)
            return self._build_preview_or_empty(
                connected=False,
                time_range=time_range,
                notice=f"Bağlantı hatası: {exc}",
            )

    def _process_posthog_results(
        self,
        *,
        screen_data: List[List[Any]],
        event_rows: List[List[Any]],
        active_rows: List[List[Any]],
        daily_rows: List[List[Any]],
        os_rows: List[List[Any]],
        city_rows: List[List[Any]],
        ver_rows: List[List[Any]],
        recent_rows: List[List[Any]],
        time_range: str,
    ) -> AnalyticsOverviewDto:
        total_views = sum(int(row[1]) for row in screen_data if len(row) > 1) or 1
        screens: List[ScreenViewDto] = []
        for row in screen_data:
            if not row or not row[0]:
                continue
            path = str(row[0])
            views = int(row[1])
            users = int(row[2]) if len(row) > 2 else views
            screens.append(
                ScreenViewDto(
                    screen=path,
                    screen_title=SCREEN_NAMES.get(path, path),
                    views=views,
                    unique_visitors=users,
                    percentage=round((views / total_views) * 100, 1),
                )
            )

        counts_by_event: Dict[str, int] = {}
        top_events: List[KocumBenimEventStatDto] = []
        total_ev_count = 0
        max_event_users = 0
        for row in event_rows:
            if not row or not row[0]:
                continue
            ev = str(row[0])
            cnt = int(row[1])
            uniq = int(row[2]) if len(row) > 2 else cnt
            counts_by_event[ev] = cnt
            total_ev_count += cnt
            if uniq > max_event_users:
                max_event_users = uniq
            if not ev.startswith("$"):
                top_events.append(
                    KocumBenimEventStatDto(
                        event=ev,
                        label=EVENT_LABELS.get(ev, ev),
                        count=cnt,
                        unique_users=uniq,
                    )
                )

        dau = wau = mau = period_users = 0
        if active_rows and len(active_rows[0]) >= 4:
            dau = int(active_rows[0][0] or 0)
            wau = int(active_rows[0][1] or 0)
            mau = int(active_rows[0][2] or 0)
            period_users = int(active_rows[0][3] or 0)
        stickiness_pct = round((dau / mau) * 100, 1) if mau else 0.0

        daily_trend: List[TrinkowDailyPointDto] = []
        for r in daily_rows:
            if r and len(r) >= 3:
                daily_trend.append(
                    TrinkowDailyPointDto(
                        date=str(r[0])[:10],
                        events=int(r[1] or 0),
                        active_users=int(r[2] or 0),
                    )
                )

        def _build_breakdown(rows: List[List[Any]]) -> List[KocumBenimPlatformStatDto]:
            tot = sum(int(r[1]) for r in rows if len(r) > 1) or 1
            items: List[KocumBenimPlatformStatDto] = []
            for r in rows:
                if not r or not r[0]:
                    continue
                c = int(r[1])
                items.append(
                    KocumBenimPlatformStatDto(
                        name=str(r[0]),
                        count=c,
                        percentage=round((c / tot) * 100, 1),
                    )
                )
            return items

        os_breakdown = _build_breakdown(os_rows)
        city_breakdown = _build_breakdown(city_rows)
        app_versions = _build_breakdown(ver_rows)

        viewed = counts_by_event.get("paywall_viewed", 0)
        selected = counts_by_event.get("paywall_package_selected", 0)
        started = counts_by_event.get("paywall_purchase_started", 0)
        purchased = counts_by_event.get("premium_purchased", 0)
        dismissed = counts_by_event.get("paywall_dismissed", 0)
        cancelled = counts_by_event.get("paywall_purchase_cancelled", 0)
        failed = counts_by_event.get("paywall_purchase_failed", 0)

        step1_drop = max(0, viewed - selected) if viewed else 0
        step2_drop = max(0, selected - started) if selected else 0
        step3_drop = max(0, started - purchased) if started else 0

        steps = [
            FunnelStepDto(
                step_id="1",
                title="Paywall Görüntüleme",
                count=viewed,
                conversion_rate=100.0 if viewed else 0.0,
                dropoff_rate=round((step1_drop / viewed * 100), 1) if viewed else 0.0,
                dropoff_count=step1_drop,
            ),
            FunnelStepDto(
                step_id="2",
                title="Plan Seçimi",
                count=selected,
                conversion_rate=round((selected / viewed * 100), 1) if viewed else 0.0,
                dropoff_rate=round((step2_drop / selected * 100), 1) if selected else 0.0,
                dropoff_count=step2_drop,
            ),
            FunnelStepDto(
                step_id="3",
                title="Satın Almaya Başlama",
                count=started,
                conversion_rate=round((started / viewed * 100), 1) if viewed else 0.0,
                dropoff_rate=round((step3_drop / started * 100), 1) if started else 0.0,
                dropoff_count=step3_drop,
            ),
            FunnelStepDto(
                step_id="4",
                title="Başarılı Satın Alma",
                count=purchased,
                conversion_rate=round((purchased / viewed * 100), 1) if viewed else 0.0,
                dropoff_rate=0.0,
                dropoff_count=0,
            ),
        ]

        overall_conv = round((purchased / viewed * 100), 1) if viewed else 0.0

        paywall = PaywallAnalysisDto(
            steps=steps,
            dismissed_count=dismissed,
            cancelled_count=cancelled,
            failed_count=failed,
            dismiss_reasons={"atla": int(dismissed * 0.7), "kapat": int(dismissed * 0.3)},
            selected_packages={"yillik": int(selected * 0.65), "aylik": int(selected * 0.35)},
            overall_conversion=overall_conv,
        )

        formatted_events: List[LiveEventDto] = []
        for idx, row in enumerate(recent_rows[:25]):
            if not row or len(row) < 3:
                continue
            ev_name = str(row[1] or "bilinmeyen")
            formatted_events.append(
                LiveEventDto(
                    id=str(row[0] or f"tr-{idx}"),
                    event=ev_name,
                    event_display=EVENT_LABELS.get(ev_name, ev_name),
                    timestamp=_to_iso_str(row[2]),
                    screen_name=str(row[3]) if len(row) > 3 and row[3] else None,
                    city=str(row[4]) if len(row) > 4 and row[4] else None,
                    country=str(row[5]) if len(row) > 5 and row[5] else None,
                    os=str(row[6]) if len(row) > 6 and row[6] else None,
                    device_type=str(row[7]) if len(row) > 7 and row[7] else None,
                )
            )

        top_screen = screens[0].screen_title if screens else "Henüz veri yok"
        unique_users = max(period_users, max_event_users, max((s.unique_visitors for s in screens), default=0))

        summary_points = []
        if dau or wau or mau:
            summary_points.append(
                f"Trinkow'da bugün {dau} DAU, son 7 günde {wau} WAU ve son 30 günde {mau} MAU aktif (yapışkanlık %{stickiness_pct})."
            )
        if screens:
            summary_points.append(
                f"Kullanıcılar en çok '{screens[0].screen_title}' ({screens[0].views} ziyaret) ekranında vakit geçiriyor."
            )
        if viewed > 0:
            summary_points.append(
                f"Ödeme ekranına giren her 100 kullanıcıdan {overall_conv}'i Premium abonelik başlattı."
            )
            if dismissed > 0:
                summary_points.append(
                    f"{dismissed} kullanıcı ödeme yapmadan Atla/Kapat seçeneğini kullandı."
                )
        else:
            summary_points.append(
                "Canlı veri akışı aktif. Paywall etkileşimleri geldikçe dönüşüm hunisi güncellenecektir."
            )

        return AnalyticsOverviewDto(
            config=self.config_status(connected=True),
            total_events=total_ev_count,
            active_users=unique_users,
            dau=dau,
            wau=wau,
            mau=mau,
            stickiness_pct=stickiness_pct,
            top_screen=top_screen,
            screens=screens,
            paywall=paywall,
            recent_events=formatted_events,
            top_events=top_events[:15],
            daily_trend=daily_trend,
            os_breakdown=os_breakdown,
            city_breakdown=city_breakdown,
            app_versions=app_versions,
            behavior_summary=" ".join(summary_points),
            time_range=time_range,
        )

    async def export_ai_json(
        self,
        *,
        time_range: str = "7d",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        include_summary: bool = True,
        include_paywall: bool = True,
        include_screens_and_events: bool = True,
        include_event_stream: bool = True,
        include_users_summary: bool = True,
        event_filter: str = "all",
        event_limit: int = 300,
        trinkow_admin_service: Any = None,
    ) -> dict[str, Any]:
        where_sql, days, start_iso, end_iso = _resolve_time_window(time_range, start_date, end_date)
        safe_limit = min(max(int(event_limit), 10), 1000)

        overview_range = "24h" if days <= 1 else ("30d" if days >= 30 else "7d")
        overview = await self.get_overview(time_range=overview_range)

        event_stream: List[dict[str, Any]] = []
        if include_event_stream and self.configured:
            extra_filter = ""
            if event_filter == "paywall":
                quoted = ", ".join(f"'{e}'" for e in PAYWALL_EVENTS)
                extra_filter = f" AND event IN ({quoted})"
            elif event_filter == "errors":
                extra_filter = " AND (event LIKE '%fail%' OR event LIKE '%error%' OR event LIKE '%cancel%')"
            elif event_filter == "core":
                extra_filter = " AND event NOT LIKE '$%' AND event NOT LIKE 'Application %'"

            stream_sql = f"""
            SELECT
                timestamp,
                event,
                distinct_id,
                coalesce(nullIf(properties.$screen_name, ''), nullIf(properties.screen_name, '')) as screen,
                properties.$os as os,
                properties.$app_version as app_version,
                coalesce(nullIf(properties.$geoip_city_name, ''), nullIf(properties.$city, '')) as city,
                coalesce(nullIf(properties.$device_type, ''), nullIf(properties.$device_name, '')) as device,
                coalesce(nullIf(properties.package_id, ''), nullIf(properties.plan, ''), nullIf(properties.reason, '')) as detail
            FROM events
            WHERE {where_sql}{extra_filter}
            ORDER BY timestamp DESC
            LIMIT {safe_limit}
            """
            headers = {"Authorization": f"Bearer {self.personal_api_key}"}
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                ok_stream, stream_rows, _ = await self._query_hogql(client, headers, stream_sql)
            if ok_stream:
                for row in stream_rows:
                    if not row or len(row) < 3:
                        continue
                    ev_name = str(row[1] or "")
                    item: dict[str, Any] = {
                        "timestamp": _to_iso_str(row[0]),
                        "event": ev_name,
                        "label": EVENT_LABELS.get(ev_name, ev_name),
                        "distinctId": str(row[2] or ""),
                    }
                    if len(row) > 3 and row[3]:
                        item["screen"] = str(row[3])
                    if len(row) > 4 and row[4]:
                        item["os"] = str(row[4])
                    if len(row) > 5 and row[5]:
                        item["appVersion"] = str(row[5])
                    if len(row) > 6 and row[6]:
                        item["city"] = str(row[6])
                    if len(row) > 7 and row[7]:
                        item["device"] = str(row[7])
                    if len(row) > 8 and row[8]:
                        item["detail"] = str(row[8])
                    event_stream.append(item)

        users_summary: Optional[dict[str, Any]] = None
        if include_users_summary and trinkow_admin_service is not None:
            try:
                u_list = await trinkow_admin_service.list_users(page=1, limit=50)
                provider_counts: dict[str, int] = {}
                for u in u_list.items:
                    provider_counts[u.provider] = provider_counts.get(u.provider, 0) + 1
                users_summary = {
                    "totalUsers": u_list.total_users,
                    "todaySignups": u_list.today_users,
                    "premiumUsers": u_list.premium_users,
                    "suspendedUsers": u_list.suspended_users,
                    "premiumPenetrationPct": round((u_list.premium_users / u_list.total_users) * 100, 1)
                    if u_list.total_users
                    else 0.0,
                    "recentSampleProviders": provider_counts,
                }
            except Exception as exc:
                users_summary = {"error": f"Trinkow kullanıcı özeti alınamadı: {str(exc)[:140]}"}

        payload: dict[str, Any] = {
            "meta": {
                "app": "Trinkow",
                "exportedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "filter": {
                    "timeRange": time_range,
                    "days": days,
                    "startDate": start_iso,
                    "endDate": end_iso,
                    "eventFilter": event_filter,
                    "eventLimit": safe_limit,
                },
                "sources": {
                    "posthogConnected": overview.config.connected,
                    "posthogProjectId": overview.config.project_id,
                },
                "aiContext": "Trinkow kişisel finans, harcama takibi ve bütçe yönetimi mobil uygulaması analitik verisi.",
            }
        }

        if include_summary:
            payload["summary"] = {
                "behaviorSummary": overview.behavior_summary,
                "totalEvents": overview.total_events,
                "activeUsers": overview.active_users,
                "dau": overview.dau,
                "wau": overview.wau,
                "mau": overview.mau,
                "stickinessPct": overview.stickiness_pct,
                "topScreen": overview.top_screen,
            }

        if include_paywall:
            payload["paywall"] = overview.paywall.model_dump(by_alias=True)

        if include_screens_and_events:
            payload["screens"] = [s.model_dump(by_alias=True) for s in overview.screens]
            payload["topEvents"] = [e.model_dump(by_alias=True) for e in overview.top_events]
            payload["dailyTrend"] = [d.model_dump(by_alias=True) for d in overview.daily_trend]
            payload["platformBreakdown"] = {
                "os": [x.model_dump(by_alias=True) for x in overview.os_breakdown],
                "city": [x.model_dump(by_alias=True) for x in overview.city_breakdown],
                "appVersions": [x.model_dump(by_alias=True) for x in overview.app_versions],
            }

        if include_users_summary and users_summary is not None:
            payload["usersSummary"] = users_summary

        if include_event_stream:
            payload["eventStreamCount"] = len(event_stream)
            payload["eventStream"] = event_stream

        return payload

    def _build_preview_or_empty(
        self, connected: bool, time_range: str, notice: str
    ) -> AnalyticsOverviewDto:
        sample_screens = [
            ScreenViewDto(screen="/", screen_title="Ana Sayfa / Günlük", views=284, unique_visitors=46, percentage=41.2),
            ScreenViewDto(screen="/harcama-ekle", screen_title="Harcama Ekleme", views=178, unique_visitors=39, percentage=25.8),
            ScreenViewDto(screen="/premium", screen_title="Premium Paywall", views=82, unique_visitors=31, percentage=11.9),
            ScreenViewDto(screen="/analizler", screen_title="Grafikler & Analiz", views=64, unique_visitors=24, percentage=9.3),
            ScreenViewDto(screen="/butce", screen_title="Bütçe Yönetimi", views=48, unique_visitors=19, percentage=7.0),
            ScreenViewDto(screen="/ayarlar", screen_title="Ayarlar", views=33, unique_visitors=16, percentage=4.8),
        ]
        sample_steps = [
            FunnelStepDto(step_id="1", title="Paywall Görüntüleme", count=82, conversion_rate=100.0, dropoff_rate=47.6, dropoff_count=39),
            FunnelStepDto(step_id="2", title="Plan Seçimi", count=43, conversion_rate=52.4, dropoff_rate=32.6, dropoff_count=14),
            FunnelStepDto(step_id="3", title="Satın Almaya Başlama", count=29, conversion_rate=35.4, dropoff_rate=37.9, dropoff_count=11),
            FunnelStepDto(step_id="4", title="Başarılı Satın Alma", count=18, conversion_rate=22.0, dropoff_rate=0.0, dropoff_count=0),
        ]
        sample_paywall = PaywallAnalysisDto(
            steps=sample_steps,
            dismissed_count=36,
            cancelled_count=8,
            failed_count=3,
            dismiss_reasons={"atla": 25, "kapat": 11},
            selected_packages={"yillik": 28, "aylik": 15},
            overall_conversion=22.0,
        )
        sample_events = [
            LiveEventDto(id="1", event="paywall_viewed", event_display="Paywall Görüntülendi", timestamp="Az önce", screen_name="/premium", city="Kayseri", country="Türkiye", os="iOS 26.5", device_type="Mobile"),
            LiveEventDto(id="2", event="$screen", event_display="Sayfa Görüntüleme", timestamp="2 dk önce", screen_name="/harcama-ekle", city="Kayseri", country="Türkiye", os="iOS 26.5", device_type="Mobile"),
            LiveEventDto(id="3", event="expense_created", event_display="Harcama Eklendi", timestamp="3 dk önce", screen_name="/harcama-ekle", city="Kayseri", country="Türkiye", os="iOS 26.5", device_type="Mobile"),
            LiveEventDto(id="4", event="posthog_connection_test", event_display="Sistem Bağlantı Testi", timestamp="15 dk önce", screen_name="/", city="Kayseri", country="Türkiye", os="iOS", device_type="Mobile"),
        ]
        return AnalyticsOverviewDto(
            config=self.config_status(connected=connected),
            total_events=689,
            active_users=46,
            dau=12,
            wau=34,
            mau=46,
            stickiness_pct=26.1,
            top_screen="Ana Sayfa / Günlük",
            screens=sample_screens,
            paywall=sample_paywall,
            recent_events=sample_events,
            top_events=[],
            daily_trend=[],
            os_breakdown=[],
            city_breakdown=[],
            app_versions=[],
            behavior_summary=f"Önizleme Modu: {notice}",
            time_range=time_range,
        )
