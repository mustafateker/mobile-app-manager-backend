from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx
from pymongo import MongoClient

from app.database import Database
from app.modules.analytics.dto import (
    FunnelStepDto,
    KocumBenimAnalyticsOverviewDto,
    KocumBenimConfigDto,
    KocumBenimDailyPointDto,
    KocumBenimEngagementDto,
    KocumBenimEventStatDto,
    KocumBenimGradeStatDto,
    KocumBenimPlatformStatDto,
    KocumBenimPremiumSummaryDto,
    KocumBenimUserDto,
    KocumBenimUserPremiumDto,
    KocumBenimUsersListDto,
    LiveEventDto,
    ScreenViewDto,
    UpdateKocumBenimConfigDto,
)

logger = logging.getLogger(__name__)

TR_TZ = timezone(timedelta(hours=3))
MONTHLY_PRICE_TRY = 149.0
YEARLY_PRICE_TRY = 1249.99

KB_SCREEN_NAMES: Dict[str, str] = {
    "/": "Açılış / Yönlendirme",
    "/student": "Öğrenci Ana Sayfa",
    "/student/index": "Öğrenci Ana Sayfa",
    "/student/tasks": "Ödevlerim",
    "/student/ai-coach": "AI Koçum (Rakun)",
    "/student/questions": "Sorularım",
    "/student/profile": "Profil",
    "/focus": "Pomodoro Odak Modu",
    "/onboarding": "İlk Kurulum (Onboarding)",
    "/curriculum-onboarding": "Müfredat Seçimi",
    "/annotate": "Soru Çek & İşaretle",
    "/stats": "İstatistikler & Raporlar",
    "/mock-exams": "Deneme Sınavları",
    "/lessons": "Özel Derslerim",
    "/subjects": "Dersler & Konular",
    "/notifications": "Bildirimler",
    "/settings": "Ayarlar",
    "/login": "Giriş Ekranı",
    "/signup": "Kayıt Ekranı",
    "/help": "Yardım & Destek",
    "/privacy-policy": "Gizlilik Politikası",
    "/terms": "Kullanım Koşulları",
    "/data-disclosure": "KVKK Aydınlatma",
}

KB_EVENT_LABELS: Dict[str, str] = {
    "$screen": "Ekran Görüntüleme",
    "Application Opened": "Uygulama Açıldı",
    "Application Installed": "Yeni Kurulum",
    "Application Updated": "Uygulama Güncellendi",
    "Application Backgrounded": "Arka Plana Alındı",
    "auth_signed_in": "Kullanıcı Girişi",
    "auth_signed_up": "Yeni Öğrenci Kaydı",
    "auth_signed_out": "Çıkış Yapıldı",
    "onboarding_completed": "İlk Kurulum Tamamlandı",
    "focus_session_completed": "Pomodoro Tamamlandı",
    "question_submitted": "Soru Gönderildi",
    "paywall_opened": "Koçum Pro Paywall Açıldı",
    "paywall_purchased": "Koçum Pro Satın Alındı",
    "paywall_restored": "Koçum Pro Geri Yüklendi",
    "paywall_dismissed": "Paywall Kapatıldı",
    "paywall_error": "Paywall Yükleme Hatası",
    "purchases_restored": "Satın Alımlar Geri Yüklendi",
}

SETTING_POSTHOG_HOST = "kb_posthog_host"
SETTING_POSTHOG_PROJECT_ID = "kb_posthog_project_id"
SETTING_POSTHOG_API_KEY = "kb_posthog_api_key"
SETTING_MONGODB_URI = "kb_mongodb_uri"
SETTING_MONGODB_DB = "kb_mongodb_db"
SETTING_REVENUECAT_KEY = "kb_revenuecat_secret_key"


def _to_iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    return str(value)


def _parse_dt(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            normalized = value.replace("Z", "+00:00")
            parsed = datetime.fromisoformat(normalized)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _detect_provider(user_doc: dict[str, Any]) -> str:
    explicit = str(user_doc.get("authProvider") or "").strip().lower()
    if explicit in {"apple", "google", "email"}:
        return explicit
    if user_doc.get("appleId") or user_doc.get("appleSub"):
        return "apple"
    if user_doc.get("googleId") or user_doc.get("googleSub"):
        return "google"
    email = str(user_doc.get("email") or "").lower()
    if email.endswith("@privaterelay.appleid.com"):
        return "apple"
    return "email"


def _teacher_subscription_state(
    sub: Optional[dict[str, Any]], now_utc: datetime
) -> tuple[str, Optional[str], bool]:
    if not isinstance(sub, dict) or sub.get("plan") != "premium":
        return "free", None, False
    expires_dt = _parse_dt(sub.get("expiresAt"))
    if expires_dt is None:
        return "lifetime", None, True
    if expires_dt > now_utc:
        return "active", _to_iso(expires_dt), False
    return "expired", _to_iso(expires_dt), False


class KocumBenimAnalyticsService:
    def __init__(
        self,
        database: Database,
        posthog_host: str,
        posthog_project_id: str,
        posthog_personal_api_key: str,
        mongodb_uri: str,
        mongodb_db: str = "kocum_benim",
        revenuecat_secret_key: str = "",
    ) -> None:
        self._db = database
        self.posthog_host = (database.get_setting(SETTING_POSTHOG_HOST) or posthog_host).rstrip("/")
        self.posthog_project_id = (
            database.get_setting(SETTING_POSTHOG_PROJECT_ID) or str(posthog_project_id)
        ).strip()
        self.posthog_personal_api_key = (
            database.get_setting(SETTING_POSTHOG_API_KEY) or posthog_personal_api_key
        ).strip()
        self.mongodb_uri = (database.get_setting(SETTING_MONGODB_URI) or mongodb_uri).strip()
        self.mongodb_db = (database.get_setting(SETTING_MONGODB_DB) or mongodb_db or "kocum_benim").strip()
        self.revenuecat_secret_key = (
            database.get_setting(SETTING_REVENUECAT_KEY) or revenuecat_secret_key
        ).strip()

        self._mongo_client: Optional[MongoClient] = None
        self._rc_cache: Dict[str, tuple[float, dict[str, Any]]] = {}
        self._rc_cache_ttl = 120.0

    @property
    def posthog_configured(self) -> bool:
        return bool(
            self.posthog_personal_api_key
            and self.posthog_personal_api_key.startswith("phx_")
            and self.posthog_project_id
        )

    @property
    def mongodb_configured(self) -> bool:
        return bool(self.mongodb_uri)

    @property
    def revenuecat_configured(self) -> bool:
        return bool(self.revenuecat_secret_key)

    def _get_mongo_db(self):
        if not self.mongodb_uri:
            return None
        if self._mongo_client is None:
            self._mongo_client = MongoClient(
                self.mongodb_uri,
                tz_aware=True,
                serverSelectionTimeoutMS=5000,
                connectTimeoutMS=5000,
                socketTimeoutMS=8000,
            )
        return self._mongo_client[self.mongodb_db]

    def update_config(self, payload: UpdateKocumBenimConfigDto) -> KocumBenimConfigDto:
        if payload.posthog_personal_api_key is not None:
            val = payload.posthog_personal_api_key.strip()
            self.posthog_personal_api_key = val
            self._db.set_setting(SETTING_POSTHOG_API_KEY, val)
        if payload.posthog_project_id is not None:
            val = payload.posthog_project_id.strip()
            self.posthog_project_id = val
            self._db.set_setting(SETTING_POSTHOG_PROJECT_ID, val)
        if payload.posthog_host is not None and payload.posthog_host.strip():
            val = payload.posthog_host.strip().rstrip("/")
            self.posthog_host = val
            self._db.set_setting(SETTING_POSTHOG_HOST, val)
        if payload.mongodb_uri is not None:
            val = payload.mongodb_uri.strip()
            self.mongodb_uri = val
            self._db.set_setting(SETTING_MONGODB_URI, val)
            if self._mongo_client is not None:
                try:
                    self._mongo_client.close()
                except Exception:
                    pass
                self._mongo_client = None
        if payload.mongodb_db is not None and payload.mongodb_db.strip():
            val = payload.mongodb_db.strip()
            self.mongodb_db = val
            self._db.set_setting(SETTING_MONGODB_DB, val)
        if payload.revenuecat_secret_key is not None:
            val = payload.revenuecat_secret_key.strip()
            self.revenuecat_secret_key = val
            self._db.set_setting(SETTING_REVENUECAT_KEY, val)
            self._rc_cache.clear()
        return self.config_status()

    def config_status(
        self,
        *,
        posthog_connected: bool = False,
        mongodb_connected: bool = False,
        revenuecat_connected: bool = False,
    ) -> KocumBenimConfigDto:
        return KocumBenimConfigDto(
            posthog_configured=self.posthog_configured,
            posthog_connected=posthog_connected,
            posthog_project_id=self.posthog_project_id,
            posthog_host=self.posthog_host,
            has_posthog_api_key=bool(self.posthog_personal_api_key),
            mongodb_configured=self.mongodb_configured,
            mongodb_connected=mongodb_connected,
            mongodb_db=self.mongodb_db,
            revenuecat_configured=self.revenuecat_configured,
            revenuecat_connected=revenuecat_connected,
        )

    def _load_mongo_snapshot_sync(self, days: int) -> dict[str, Any]:
        db = self._get_mongo_db()
        if db is None:
            return {"connected": False}

        try:
            now_utc = datetime.now(timezone.utc)
            now_tr = now_utc.astimezone(TR_TZ)
            today_tr_str = now_tr.strftime("%Y-%m-%d")
            d7_str = (now_tr - timedelta(days=6)).strftime("%Y-%m-%d")
            d30_str = (now_tr - timedelta(days=29)).strftime("%Y-%m-%d")
            period_start_utc = now_utc - timedelta(days=days)
            period_start_tr_str = (now_tr - timedelta(days=max(days - 1, 0))).strftime("%Y-%m-%d")

            users = list(db["users"].find({}, {"passwordHash": 0}))
            focus_sessions = list(
                db["focus_sessions"].find(
                    {},
                    {"studentId": 1, "day": 1, "actualSec": 1, "plannedSec": 1, "completed": 1, "endedAt": 1},
                )
            )
            tasks = list(
                db["tasks"].find(
                    {},
                    {"studentId": 1, "completedAt": 1, "dueDate": 1, "done": 1, "target": 1},
                )
            )
            questions = list(
                db["questions"].find(
                    {},
                    {"studentId": 1, "status": 1, "answer": 1, "answeredAt": 1, "createdAt": 1},
                )
            )
            lessons = list(
                db["lessons"].find(
                    {},
                    {"studentId": 1, "scheduledAt": 1, "cancelledAt": 1},
                )
            )
            notifications = list(
                db["notifications"].find(
                    {},
                    {"userId": 1, "read": 1, "createdAt": 1},
                )
            )
            push_token_user_ids = {
                doc.get("userId")
                for doc in db["push_tokens"].find({}, {"userId": 1})
                if doc.get("userId") is not None
            }
        except Exception as exc:
            logger.warning("KocumBenim MongoDB connection/read error: %s", exc)
            return {"connected": False}

        students = [u for u in users if u.get("role") == "student"]
        teachers = [u for u in users if u.get("role") == "teacher"]
        admins = [u for u in users if u.get("role") == "admin"]

        teacher_name_map: dict[int, str] = {}
        for staff in teachers + admins:
            if staff.get("id") is not None:
                teacher_name_map[int(staff["id"])] = str(staff.get("name") or staff.get("email") or "")

        focus_by_user: dict[int, dict[str, int]] = defaultdict(lambda: {"sessions": 0, "minutes": 0})
        tasks_by_user: dict[int, dict[str, int]] = defaultdict(lambda: {"total": 0, "completed": 0})
        questions_by_user: dict[int, int] = defaultdict(int)

        trend_days = min(max(days, 7), 30)
        daily_dates = [
            (now_tr - timedelta(days=offset)).strftime("%Y-%m-%d")
            for offset in range(trend_days - 1, -1, -1)
        ]
        daily_map: dict[str, dict[str, int]] = {
            d: {
                "new_users": 0,
                "active_users": 0,
                "focus_minutes": 0,
                "focus_sessions": 0,
                "tasks_completed": 0,
                "questions_asked": 0,
            }
            for d in daily_dates
        }
        daily_active_sets: dict[str, set[int]] = defaultdict(set)

        focus_total = len(focus_sessions)
        focus_completed = 0
        focus_period = 0
        focus_total_sec = 0
        focus_period_sec = 0
        users_with_activity: set[int] = set()

        for sess in focus_sessions:
            sid = sess.get("studentId")
            actual_sec = int(sess.get("actualSec") or 0)
            mins = max(0, round(actual_sec / 60))
            day_str = str(sess.get("day") or "")
            if not day_str:
                end_dt = _parse_dt(sess.get("endedAt"))
                if end_dt:
                    day_str = end_dt.astimezone(TR_TZ).strftime("%Y-%m-%d")
            if sess.get("completed"):
                focus_completed += 1
            focus_total_sec += actual_sec
            if sid is not None:
                uid = int(sid)
                focus_by_user[uid]["sessions"] += 1
                focus_by_user[uid]["minutes"] += mins
                users_with_activity.add(uid)
                if day_str in daily_map:
                    daily_active_sets[day_str].add(uid)
            if day_str >= period_start_tr_str:
                focus_period += 1
                focus_period_sec += actual_sec
            if day_str in daily_map:
                daily_map[day_str]["focus_sessions"] += 1
                daily_map[day_str]["focus_minutes"] += mins

        tasks_total = len(tasks)
        tasks_completed = 0
        tasks_period_completed = 0
        for task in tasks:
            sid = task.get("studentId")
            comp_dt = _parse_dt(task.get("completedAt"))
            is_done = comp_dt is not None or (
                int(task.get("target") or 0) > 0
                and int(task.get("done") or 0) >= int(task.get("target") or 0)
            )
            if sid is not None:
                uid = int(sid)
                tasks_by_user[uid]["total"] += 1
                if is_done:
                    tasks_by_user[uid]["completed"] += 1
                    users_with_activity.add(uid)
            if is_done:
                tasks_completed += 1
                if comp_dt:
                    if comp_dt >= period_start_utc:
                        tasks_period_completed += 1
                    comp_day = comp_dt.astimezone(TR_TZ).strftime("%Y-%m-%d")
                    if comp_day in daily_map:
                        daily_map[comp_day]["tasks_completed"] += 1
                        if sid is not None:
                            daily_active_sets[comp_day].add(int(sid))

        questions_total = len(questions)
        questions_answered = 0
        questions_period = 0
        users_with_questions: set[int] = set()
        for q in questions:
            sid = q.get("studentId")
            if sid is not None:
                uid = int(sid)
                questions_by_user[uid] += 1
                users_with_questions.add(uid)
                users_with_activity.add(uid)
            if q.get("answeredAt") is not None or q.get("answer") or q.get("status") in {"answered", "resolved"}:
                questions_answered += 1
            created_dt = _parse_dt(q.get("createdAt"))
            if created_dt:
                if created_dt >= period_start_utc:
                    questions_period += 1
                q_day = created_dt.astimezone(TR_TZ).strftime("%Y-%m-%d")
                if q_day in daily_map:
                    daily_map[q_day]["questions_asked"] += 1
                    if sid is not None:
                        daily_active_sets[q_day].add(int(sid))

        lessons_total = len(lessons)
        lessons_upcoming = 0
        for lesson in lessons:
            if lesson.get("cancelledAt") is not None:
                continue
            sched_dt = _parse_dt(lesson.get("scheduledAt"))
            if sched_dt and sched_dt >= now_utc:
                lessons_upcoming += 1

        notifications_total = len(notifications)
        notifications_read = sum(1 for n in notifications if n.get("read") is True)

        dau = 0
        wau = 0
        mau = 0
        new_today = 0
        new_7d = 0
        new_30d = 0
        onboarding_completed = 0
        students_with_coach = 0
        active_streak_users = 0
        total_streak = 0
        max_streak = 0
        total_xp = 0
        auth_providers: dict[str, int] = {"email": 0, "google": 0, "apple": 0}
        grade_buckets: dict[str, dict[str, Any]] = defaultdict(
            lambda: {"count": 0, "xp": 0, "streak": 0, "onboarded": 0}
        )

        for st in students:
            uid = int(st.get("id") or 0)
            provider = _detect_provider(st)
            auth_providers[provider] = auth_providers.get(provider, 0) + 1

            created_dt = _parse_dt(st.get("createdAt"))
            if created_dt:
                c_day = created_dt.astimezone(TR_TZ).strftime("%Y-%m-%d")
                if c_day == today_tr_str:
                    new_today += 1
                if c_day >= d7_str:
                    new_7d += 1
                if c_day >= d30_str:
                    new_30d += 1
                if c_day in daily_map:
                    daily_map[c_day]["new_users"] += 1

            last_active = str(st.get("lastActiveDate") or "")
            if last_active == today_tr_str:
                dau += 1
            if last_active >= d7_str:
                wau += 1
            if last_active >= d30_str:
                mau += 1
            if last_active in daily_map:
                daily_active_sets[last_active].add(uid)

            onb = st.get("onboardingCompletedAt") is not None
            if onb:
                onboarding_completed += 1
            if st.get("teacherId") is not None:
                students_with_coach += 1

            streak = int(st.get("streak") or 0)
            xp = int(st.get("xp") or 0)
            if streak > 0:
                active_streak_users += 1
            total_streak += streak
            if streak > max_streak:
                max_streak = streak
            total_xp += xp

            grade_label = str(st.get("grade") or "").strip() or "Belirtilmemiş"
            gb = grade_buckets[grade_label]
            gb["count"] += 1
            gb["xp"] += xp
            gb["streak"] += streak
            if onb:
                gb["onboarded"] += 1

        for d in daily_dates:
            daily_map[d]["active_users"] = len(daily_active_sets.get(d, set()))

        active_premium_teachers = 0
        lifetime_premium_teachers = 0
        expired_premium_teachers = 0
        free_teachers = 0
        for t in teachers:
            status, _, _ = _teacher_subscription_state(t.get("subscription"), now_utc)
            if status == "lifetime":
                active_premium_teachers += 1
                lifetime_premium_teachers += 1
            elif status == "active":
                active_premium_teachers += 1
            elif status == "expired":
                expired_premium_teachers += 1
            else:
                free_teachers += 1

        total_students = len(students)
        grade_distribution = []
        for grade_label, bucket in sorted(
            grade_buckets.items(), key=lambda kv: kv[1]["count"], reverse=True
        ):
            cnt = bucket["count"]
            grade_distribution.append(
                KocumBenimGradeStatDto(
                    grade=grade_label,
                    student_count=cnt,
                    percentage=round((cnt / total_students) * 100, 1) if total_students else 0.0,
                    avg_xp=round(bucket["xp"] / cnt) if cnt else 0,
                    avg_streak=round(bucket["streak"] / cnt, 1) if cnt else 0.0,
                    onboarding_rate=round((bucket["onboarded"] / cnt) * 100, 1) if cnt else 0.0,
                )
            )

        push_student_count = sum(1 for st in students if st.get("id") in push_token_user_ids)

        engagement = KocumBenimEngagementDto(
            dau=dau,
            wau=wau,
            mau=mau,
            stickiness_pct=round((dau / mau) * 100, 1) if mau else 0.0,
            new_today=new_today,
            new_last_7d=new_7d,
            new_last_30d=new_30d,
            total_students=total_students,
            total_teachers=len(teachers),
            total_admins=len(admins),
            onboarding_completed=onboarding_completed,
            onboarding_pending=max(0, total_students - onboarding_completed),
            onboarding_rate=round((onboarding_completed / total_students) * 100, 1)
            if total_students
            else 0.0,
            students_with_coach=students_with_coach,
            independent_students=max(0, total_students - students_with_coach),
            push_token_users=push_student_count,
            push_coverage_rate=round((push_student_count / total_students) * 100, 1)
            if total_students
            else 0.0,
            active_streak_users=active_streak_users,
            avg_streak=round(total_streak / total_students, 1) if total_students else 0.0,
            max_streak=max_streak,
            total_xp=total_xp,
            focus_sessions_total=focus_total,
            focus_sessions_period=focus_period,
            focus_minutes_total=round(focus_total_sec / 60),
            focus_minutes_period=round(focus_period_sec / 60),
            focus_avg_minutes=round((focus_total_sec / 60) / focus_total, 1) if focus_total else 0.0,
            focus_completion_rate=round((focus_completed / focus_total) * 100, 1)
            if focus_total
            else 0.0,
            tasks_total=tasks_total,
            tasks_completed=tasks_completed,
            tasks_completion_rate=round((tasks_completed / tasks_total) * 100, 1)
            if tasks_total
            else 0.0,
            tasks_period_completed=tasks_period_completed,
            questions_total=questions_total,
            questions_answered=questions_answered,
            questions_resolution_rate=round((questions_answered / questions_total) * 100, 1)
            if questions_total
            else 0.0,
            questions_period=questions_period,
            lessons_total=lessons_total,
            lessons_upcoming=lessons_upcoming,
            notifications_total=notifications_total,
            notifications_read=notifications_read,
            notifications_read_rate=round((notifications_read / notifications_total) * 100, 1)
            if notifications_total
            else 0.0,
            auth_providers=auth_providers,
        )

        return {
            "connected": True,
            "now_utc": now_utc,
            "today_tr_str": today_tr_str,
            "d7_str": d7_str,
            "users": users,
            "students": students,
            "teachers": teachers,
            "teacher_name_map": teacher_name_map,
            "push_token_user_ids": push_token_user_ids,
            "focus_by_user": focus_by_user,
            "tasks_by_user": tasks_by_user,
            "questions_by_user": questions_by_user,
            "users_with_activity": users_with_activity,
            "users_with_questions": users_with_questions,
            "engagement": engagement,
            "daily_dates": daily_dates,
            "daily_map": daily_map,
            "grade_distribution": grade_distribution,
            "teacher_subs": {
                "total": len(teachers),
                "active": active_premium_teachers,
                "lifetime": lifetime_premium_teachers,
                "expired": expired_premium_teachers,
                "free": free_teachers,
            },
        }

    async def _fetch_revenuecat_subscriber(
        self, client: httpx.AsyncClient, app_user_id: str
    ) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        cached = self._rc_cache.get(app_user_id)
        if cached and now - cached[0] < self._rc_cache_ttl:
            return cached[1]

        try:
            resp = await client.get(
                f"https://api.revenuecat.com/v1/subscribers/{app_user_id}",
                headers={
                    "Authorization": f"Bearer {self.revenuecat_secret_key}",
                    "Accept": "application/json",
                },
            )
            if resp.status_code != 200:
                return None
            data = resp.json().get("subscriber") or {}
            self._rc_cache[app_user_id] = (now, data)
            return data
        except Exception:
            return None

    async def _fetch_revenuecat_for_students(
        self, student_ids: List[int]
    ) -> tuple[bool, dict[int, KocumBenimUserPremiumDto], dict[str, Any]]:
        if not self.revenuecat_configured or not student_ids:
            return False, {}, {}

        now_utc = datetime.now(timezone.utc)
        sem = asyncio.Semaphore(10)
        results: dict[int, KocumBenimUserPremiumDto] = {}
        any_ok = False

        summary = {
            "active": 0,
            "monthly": 0,
            "yearly": 0,
            "lifetime": 0,
            "trial": 0,
            "app_store": 0,
            "play_store": 0,
            "sandbox": 0,
        }

        async with httpx.AsyncClient(timeout=8.0) as client:
            async def check_one(uid: int) -> None:
                nonlocal any_ok
                async with sem:
                    sub = await self._fetch_revenuecat_subscriber(client, str(uid))
                    if sub is None:
                        return
                    any_ok = True
                    entitlements = sub.get("entitlements") or {}
                    subscriptions = sub.get("subscriptions") or {}
                    pro = entitlements.get("pro")
                    if not isinstance(pro, dict):
                        return

                    expires_dt = _parse_dt(pro.get("expires_date"))
                    is_lifetime = expires_dt is None and pro.get("purchase_date") is not None
                    is_active = is_lifetime or (expires_dt is not None and expires_dt > now_utc)
                    product_id = str(pro.get("product_identifier") or "")
                    sub_meta = subscriptions.get(product_id) or {}
                    store = str(sub_meta.get("store") or "") or None
                    is_sandbox = bool(sub_meta.get("is_sandbox"))
                    period_type = str(sub_meta.get("period_type") or "").lower()

                    results[uid] = KocumBenimUserPremiumDto(
                        active=is_active,
                        source="revenuecat",
                        plan=product_id or "pro",
                        store=store,
                        expires_at=_to_iso(expires_dt),
                        lifetime=is_lifetime,
                        environment="SANDBOX" if is_sandbox else "PRODUCTION",
                    )

                    if is_active:
                        summary["active"] += 1
                        if is_lifetime:
                            summary["lifetime"] += 1
                        elif "year" in product_id.lower() or "annual" in product_id.lower():
                            summary["yearly"] += 1
                        else:
                            summary["monthly"] += 1
                        if period_type == "trial":
                            summary["trial"] += 1
                        if store == "app_store":
                            summary["app_store"] += 1
                        elif store == "play_store":
                            summary["play_store"] += 1
                        if is_sandbox:
                            summary["sandbox"] += 1

            await asyncio.gather(*(check_one(uid) for uid in student_ids[:150]))

        return any_ok, results, summary

    async def _query_hogql(
        self, client: httpx.AsyncClient, headers: dict[str, str], query: str
    ) -> tuple[bool, List[List[Any]]]:
        try:
            resp = await client.post(
                f"{self.posthog_host}/api/projects/{self.posthog_project_id}/query/",
                headers=headers,
                json={"query": {"kind": "HogQLQuery", "query": query}},
            )
            if resp.status_code == 200:
                return True, resp.json().get("results", []) or []
            logger.warning("KocumBenim PostHog query failed (%d): %s", resp.status_code, resp.text[:250])
            return False, []
        except Exception as exc:
            logger.warning("KocumBenim PostHog query error: %s", exc)
            return False, []

    async def _fetch_posthog_analytics(self, days: int) -> dict[str, Any]:
        if not self.posthog_configured:
            return {"connected": False}

        headers = {"Authorization": f"Bearer {self.posthog_personal_api_key}"}

        screens_sql = f"""
        SELECT
            properties.$screen_name as screen,
            count() as views,
            count(DISTINCT distinct_id) as users
        FROM events
        WHERE event = '$screen' AND timestamp > now() - interval {days} day
        GROUP BY screen
        ORDER BY views DESC
        LIMIT 20
        """

        events_sql = f"""
        SELECT
            event,
            count() as cnt,
            count(DISTINCT distinct_id) as users
        FROM events
        WHERE timestamp > now() - interval {days} day
        GROUP BY event
        ORDER BY cnt DESC
        LIMIT 25
        """

        daily_sql = f"""
        SELECT
            toDate(timestamp) as day,
            count() as events_cnt,
            count(DISTINCT distinct_id) as users_cnt
        FROM events
        WHERE timestamp > now() - interval {max(days, 7)} day
        GROUP BY day
        ORDER BY day ASC
        """

        os_sql = f"""
        SELECT
            coalesce(nullIf(properties.$os, ''), 'Bilinmiyor') as os_name,
            count(DISTINCT distinct_id) as users_cnt
        FROM events
        WHERE timestamp > now() - interval {days} day
        GROUP BY os_name
        ORDER BY users_cnt DESC
        LIMIT 8
        """

        city_sql = f"""
        SELECT
            coalesce(nullIf(properties.$geoip_city_name, ''), nullIf(properties.$city, ''), 'Bilinmiyor') as city_name,
            count(DISTINCT distinct_id) as users_cnt
        FROM events
        WHERE timestamp > now() - interval {days} day
        GROUP BY city_name
        ORDER BY users_cnt DESC
        LIMIT 8
        """

        version_sql = f"""
        SELECT
            coalesce(nullIf(properties.$app_version, ''), 'Bilinmiyor') as ver,
            count(DISTINCT distinct_id) as users_cnt
        FROM events
        WHERE timestamp > now() - interval {days} day
        GROUP BY ver
        ORDER BY users_cnt DESC
        LIMIT 8
        """

        pro_persons_sql = """
        SELECT
            distinct_id
        FROM person_distinct_ids
        INNER JOIN persons ON persons.id = person_distinct_ids.person_id
        WHERE lower(coalesce(JSONExtractString(persons.properties, 'is_pro'), '')) = 'true'
           OR JSONExtractBool(persons.properties, 'is_pro') = true
        LIMIT 500
        """

        async with httpx.AsyncClient(timeout=15.0) as client:
            (
                (ok_screens, screen_rows),
                (ok_events, event_rows),
                (ok_daily, daily_rows),
                (ok_os, os_rows),
                (ok_city, city_rows),
                (ok_ver, ver_rows),
                (_, pro_rows),
                recent_resp,
            ) = await asyncio.gather(
                self._query_hogql(client, headers, screens_sql),
                self._query_hogql(client, headers, events_sql),
                self._query_hogql(client, headers, daily_sql),
                self._query_hogql(client, headers, os_sql),
                self._query_hogql(client, headers, city_sql),
                self._query_hogql(client, headers, version_sql),
                self._query_hogql(client, headers, pro_persons_sql),
                client.get(
                    f"{self.posthog_host}/api/projects/{self.posthog_project_id}/events/?limit=25",
                    headers=headers,
                ),
            )

        if not (ok_screens or ok_events or ok_daily):
            return {"connected": False}

        recent_raw = recent_resp.json().get("results", []) if recent_resp.status_code == 200 else []
        pro_student_ids: set[int] = set()
        for row in pro_rows:
            if row and row[0] is not None:
                try:
                    pro_student_ids.add(int(str(row[0])))
                except ValueError:
                    pass

        return {
            "connected": True,
            "screen_rows": screen_rows,
            "event_rows": event_rows,
            "daily_rows": daily_rows,
            "os_rows": os_rows,
            "city_rows": city_rows,
            "ver_rows": ver_rows,
            "pro_student_ids": pro_student_ids,
            "recent_raw": recent_raw,
        }

    async def get_overview(self, time_range: str = "7d") -> KocumBenimAnalyticsOverviewDto:
        days = 1 if time_range == "24h" else (30 if time_range == "30d" else 7)

        mongo_task = asyncio.to_thread(self._load_mongo_snapshot_sync, days)
        posthog_task = self._fetch_posthog_analytics(days)

        mongo_data, ph_data = await asyncio.gather(mongo_task, posthog_task)
        mongo_ok = bool(mongo_data.get("connected"))
        ph_ok = bool(ph_data.get("connected"))

        student_ids = [int(s["id"]) for s in mongo_data.get("students", []) if s.get("id") is not None]
        rc_ok, _, rc_summary = await self._fetch_revenuecat_for_students(student_ids)

        engagement: KocumBenimEngagementDto = mongo_data.get("engagement") or KocumBenimEngagementDto(
            dau=0,
            wau=0,
            mau=0,
            stickiness_pct=0.0,
            new_today=0,
            new_last_7d=0,
            new_last_30d=0,
            total_students=0,
            total_teachers=0,
            total_admins=0,
            onboarding_completed=0,
            onboarding_pending=0,
            onboarding_rate=0.0,
            students_with_coach=0,
            independent_students=0,
            push_token_users=0,
            push_coverage_rate=0.0,
            active_streak_users=0,
            avg_streak=0.0,
            max_streak=0,
            total_xp=0,
            focus_sessions_total=0,
            focus_sessions_period=0,
            focus_minutes_total=0,
            focus_minutes_period=0,
            focus_avg_minutes=0.0,
            focus_completion_rate=0.0,
            tasks_total=0,
            tasks_completed=0,
            tasks_completion_rate=0.0,
            tasks_period_completed=0,
            questions_total=0,
            questions_answered=0,
            questions_resolution_rate=0.0,
            questions_period=0,
            lessons_total=0,
            lessons_upcoming=0,
            notifications_total=0,
            notifications_read=0,
            notifications_read_rate=0.0,
            auth_providers={"email": 0, "google": 0, "apple": 0},
        )

        screens: List[ScreenViewDto] = []
        top_events: List[KocumBenimEventStatDto] = []
        os_breakdown: List[KocumBenimPlatformStatDto] = []
        city_breakdown: List[KocumBenimPlatformStatDto] = []
        app_versions: List[KocumBenimPlatformStatDto] = []
        recent_events: List[LiveEventDto] = []
        event_counts: dict[str, int] = {}
        ph_daily_events: dict[str, int] = {}
        ph_daily_users: dict[str, int] = {}
        ph_total_events = 0
        ph_active_users = 0

        if ph_ok:
            s_rows = ph_data.get("screen_rows", [])
            total_views = sum(int(r[1]) for r in s_rows if len(r) > 1) or 1
            for r in s_rows:
                if not r or not r[0]:
                    continue
                path = str(r[0])
                views = int(r[1])
                uniq = int(r[2]) if len(r) > 2 else views
                screens.append(
                    ScreenViewDto(
                        screen=path,
                        screen_title=KB_SCREEN_NAMES.get(path, path),
                        views=views,
                        unique_visitors=uniq,
                        percentage=round((views / total_views) * 100, 1),
                    )
                )

            for r in ph_data.get("event_rows", []):
                if not r or not r[0]:
                    continue
                ev = str(r[0])
                cnt = int(r[1])
                uniq = int(r[2]) if len(r) > 2 else cnt
                event_counts[ev] = cnt
                ph_total_events += cnt
                if uniq > ph_active_users:
                    ph_active_users = uniq
                if not ev.startswith("$"):
                    top_events.append(
                        KocumBenimEventStatDto(
                            event=ev,
                            label=KB_EVENT_LABELS.get(ev, ev),
                            count=cnt,
                            unique_users=uniq,
                        )
                    )

            for r in ph_data.get("daily_rows", []):
                if r and len(r) >= 3:
                    day_key = str(r[0])[:10]
                    ph_daily_events[day_key] = int(r[1])
                    ph_daily_users[day_key] = int(r[2])

            def _build_breakdown(rows: List[List[Any]]) -> List[KocumBenimPlatformStatDto]:
                tot = sum(int(r[1]) for r in rows if len(r) > 1) or 1
                items = []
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

            os_breakdown = _build_breakdown(ph_data.get("os_rows", []))
            city_breakdown = _build_breakdown(ph_data.get("city_rows", []))
            app_versions = _build_breakdown(ph_data.get("ver_rows", []))

            for ev in ph_data.get("recent_raw", [])[:25]:
                ev_name = str(ev.get("event") or "bilinmeyen")
                props = ev.get("properties") or {}
                recent_events.append(
                    LiveEventDto(
                        id=str(ev.get("id") or ""),
                        event=ev_name,
                        event_display=KB_EVENT_LABELS.get(ev_name, ev_name),
                        timestamp=str(ev.get("timestamp") or datetime.now(timezone.utc).isoformat()),
                        screen_name=props.get("$screen_name") or props.get("screen_name"),
                        city=props.get("$geoip_city_name") or props.get("$city"),
                        country=props.get("$geoip_country_name") or props.get("$country_name"),
                        os=props.get("$os"),
                        device_type=props.get("$device_type") or props.get("$device_name"),
                    )
                )

        daily_dates = mongo_data.get("daily_dates") or sorted(ph_daily_events.keys())
        daily_map = mongo_data.get("daily_map") or {}
        daily_trend = [
            KocumBenimDailyPointDto(
                date=d,
                new_users=daily_map.get(d, {}).get("new_users", 0),
                active_users=max(
                    daily_map.get(d, {}).get("active_users", 0),
                    ph_daily_users.get(d, 0),
                ),
                focus_minutes=daily_map.get(d, {}).get("focus_minutes", 0),
                focus_sessions=daily_map.get(d, {}).get("focus_sessions", 0),
                tasks_completed=daily_map.get(d, {}).get("tasks_completed", 0),
                questions_asked=daily_map.get(d, {}).get("questions_asked", 0),
                posthog_events=ph_daily_events.get(d, 0),
            )
            for d in daily_dates
        ]

        pw_opened = event_counts.get("paywall_opened", 0)
        pw_purchased = event_counts.get("paywall_purchased", 0)
        pw_restored = event_counts.get("paywall_restored", 0)
        pw_dismissed = event_counts.get("paywall_dismissed", 0)
        pw_errors = event_counts.get("paywall_error", 0)
        purchases_restored = event_counts.get("purchases_restored", 0)
        pw_acquired = pw_purchased + pw_restored

        pw_conv = round((pw_acquired / pw_opened) * 100, 1) if pw_opened else 0.0
        pw_drop = max(0, pw_opened - pw_acquired) if pw_opened else 0

        paywall_steps = [
            FunnelStepDto(
                step_id="1",
                title="Paywall Açıldı",
                count=pw_opened,
                conversion_rate=100.0 if pw_opened else 0.0,
                dropoff_rate=round((pw_drop / pw_opened) * 100, 1) if pw_opened else 0.0,
                dropoff_count=pw_drop,
            ),
            FunnelStepDto(
                step_id="2",
                title="Satın Almadan Kapatıldı",
                count=pw_dismissed,
                conversion_rate=round((pw_dismissed / pw_opened) * 100, 1) if pw_opened else 0.0,
                dropoff_rate=0.0,
                dropoff_count=0,
            ),
            FunnelStepDto(
                step_id="3",
                title="Koçum Pro Kazanımı",
                count=pw_acquired,
                conversion_rate=pw_conv,
                dropoff_rate=0.0,
                dropoff_count=0,
            ),
        ]

        ph_pro_ids: set[int] = ph_data.get("pro_student_ids", set()) if ph_ok else set()
        if rc_ok:
            pro_active = rc_summary.get("active", 0)
            pro_monthly = rc_summary.get("monthly", 0)
            pro_yearly = rc_summary.get("yearly", 0)
            pro_lifetime = rc_summary.get("lifetime", 0)
            pro_trial = rc_summary.get("trial", 0)
            pro_app_store = rc_summary.get("app_store", 0)
            pro_play_store = rc_summary.get("play_store", 0)
            pro_sandbox = rc_summary.get("sandbox", 0)
            est_mrr = round(pro_monthly * MONTHLY_PRICE_TRY + pro_yearly * (YEARLY_PRICE_TRY / 12.0), 2)
            rc_source = "revenuecat"
        elif ph_ok:
            pro_active = len(ph_pro_ids)
            pro_monthly = 0
            pro_yearly = 0
            pro_lifetime = 0
            pro_trial = 0
            pro_app_store = 0
            pro_play_store = 0
            pro_sandbox = 0
            est_mrr = 0.0
            rc_source = "posthog"
        else:
            pro_active = 0
            pro_monthly = 0
            pro_yearly = 0
            pro_lifetime = 0
            pro_trial = 0
            pro_app_store = 0
            pro_play_store = 0
            pro_sandbox = 0
            est_mrr = 0.0
            rc_source = "unconfigured"

        teacher_subs = mongo_data.get("teacher_subs") or {
            "total": 0,
            "active": 0,
            "lifetime": 0,
            "expired": 0,
            "free": 0,
        }

        premium = KocumBenimPremiumSummaryDto(
            pro_students_active=pro_active,
            pro_monthly_count=pro_monthly,
            pro_yearly_count=pro_yearly,
            pro_lifetime_count=pro_lifetime,
            pro_trial_count=pro_trial,
            pro_app_store_count=pro_app_store,
            pro_play_store_count=pro_play_store,
            pro_sandbox_count=pro_sandbox,
            estimated_mrr_try=est_mrr,
            estimated_arr_try=round(est_mrr * 12, 2),
            student_pro_conversion_rate=round((pro_active / engagement.total_students) * 100, 1)
            if engagement.total_students
            else 0.0,
            revenuecat_source=rc_source,
            total_teachers=teacher_subs["total"],
            active_premium_teachers=teacher_subs["active"],
            lifetime_premium_teachers=teacher_subs["lifetime"],
            expired_premium_teachers=teacher_subs["expired"],
            free_teachers=teacher_subs["free"],
            paywall_opened=pw_opened,
            paywall_purchased=pw_purchased,
            paywall_restored=pw_restored,
            paywall_dismissed=pw_dismissed,
            paywall_errors=pw_errors,
            purchases_restored=purchases_restored,
            paywall_conversion_rate=pw_conv,
            steps=paywall_steps,
        )

        total_st = engagement.total_students
        onb_st = engagement.onboarding_completed
        active_study_st = len(mongo_data.get("users_with_activity", set()))
        question_st = len(mongo_data.get("users_with_questions", set()))

        def _make_step(idx: str, title: str, count: int, prev: int, base: int) -> FunnelStepDto:
            drop = max(0, prev - count) if prev else 0
            return FunnelStepDto(
                step_id=idx,
                title=title,
                count=count,
                conversion_rate=round((count / base) * 100, 1) if base else 0.0,
                dropoff_rate=round((drop / prev) * 100, 1) if prev else 0.0,
                dropoff_count=drop,
            )

        activation_funnel = [
            _make_step("1", "Kayıtlı Öğrenci", total_st, total_st, total_st),
            _make_step("2", "İlk Kurulum (Onboarding)", onb_st, total_st, total_st),
            _make_step("3", "En Az 1 Çalışma / Görev", active_study_st, onb_st, total_st),
            _make_step("4", "Soru Gönderenler", question_st, active_study_st, total_st),
            _make_step("5", "Koçum Pro / Premium", pro_active, max(question_st, 1), total_st),
        ]

        notes: List[str] = []
        if mongo_ok:
            notes.append(
                f"Toplam {engagement.total_students} öğrenci ve {engagement.total_teachers} koç kayıtlı; "
                f"bugün {engagement.dau} DAU, son 7 günde {engagement.wau} WAU ve son 30 günde {engagement.mau} MAU aktif (yapışkanlık %{engagement.stickiness_pct})."
            )
            notes.append(
                f"İlk kurulum tamamlama oranı %{engagement.onboarding_rate}, görev tamamlama %{engagement.tasks_completion_rate}, "
                f"toplam odaklanma {engagement.focus_minutes_total} dakika ({engagement.focus_sessions_total} Pomodoro)."
            )
            if pro_active > 0 or teacher_subs["active"] > 0:
                notes.append(
                    f"Aktif {pro_active} Koçum Pro öğrenci ve {teacher_subs['active']} Premium koç mevcut."
                )
        else:
            notes.append("MongoDB bağlantısı henüz yapılandırılmadı. Bağlantı ayarlarından MongoDB URI ekleyerek canlı öğrenci ve çalışma metriklerini görebilirsiniz.")

        if ph_ok:
            if screens:
                notes.append(
                    f"PostHog'da seçili dönemde {ph_total_events} olay ve {ph_active_users} tekil kullanıcı izlendi; en yoğun ekran '{screens[0].screen_title}'."
                )
            else:
                notes.append("PostHog bağlantısı aktif. Mobil uygulama yeni sürümle olay gönderdikçe ekran akışı ve paywall hunisi canlı dolacaktır.")
        else:
            notes.append("PostHog Personal API Key ve Project ID girildiğinde canlı ekran trafiği, paywall dönüşüm hunisi ve gerçek zamanlı olay akışı aktifleşir.")

        return KocumBenimAnalyticsOverviewDto(
            config=self.config_status(
                posthog_connected=ph_ok,
                mongodb_connected=mongo_ok,
                revenuecat_connected=rc_ok,
            ),
            time_range=time_range,
            behavior_summary=" ".join(notes),
            engagement=engagement,
            premium=premium,
            activation_funnel=activation_funnel,
            daily_trend=daily_trend,
            grade_distribution=mongo_data.get("grade_distribution", []),
            posthog_total_events=ph_total_events,
            posthog_active_users=ph_active_users,
            posthog_top_screen=screens[0].screen_title if screens else "Henüz veri yok",
            screens=screens,
            top_events=top_events[:12],
            os_breakdown=os_breakdown,
            city_breakdown=city_breakdown,
            app_versions=app_versions,
            recent_events=recent_events,
        )

    async def list_users(
        self,
        search: Optional[str] = None,
        filter_type: Optional[str] = None,
        page: int = 1,
        limit: int = 20,
    ) -> KocumBenimUsersListDto:
        mongo_data = await asyncio.to_thread(self._load_mongo_snapshot_sync, 30)
        if not mongo_data.get("connected"):
            return KocumBenimUsersListDto(
                items=[],
                total_users=0,
                total_students=0,
                total_teachers=0,
                today_users=0,
                active_7d_users=0,
                premium_users=0,
                onboarding_done_users=0,
                page=page,
                limit=limit,
                total_pages=1,
                mongodb_connected=False,
                revenuecat_connected=False,
            )

        now_utc = mongo_data["now_utc"]
        today_tr_str = mongo_data["today_tr_str"]
        d7_str = mongo_data["d7_str"]
        teacher_name_map = mongo_data["teacher_name_map"]
        push_ids = mongo_data["push_token_user_ids"]
        focus_by_user = mongo_data["focus_by_user"]
        tasks_by_user = mongo_data["tasks_by_user"]
        questions_by_user = mongo_data["questions_by_user"]

        all_users: List[dict[str, Any]] = mongo_data["users"]
        student_ids = [int(u["id"]) for u in all_users if u.get("role") == "student" and u.get("id") is not None]
        rc_ok, rc_map, _ = await self._fetch_revenuecat_for_students(student_ids)

        enriched: List[KocumBenimUserDto] = []
        for u in all_users:
            uid = int(u.get("id") or 0)
            role = str(u.get("role") or "student")
            full_name = " ".join(
                part for part in [str(u.get("name") or "").strip(), str(u.get("surname") or "").strip()] if part
            ) or str(u.get("nickname") or u.get("email") or f"Kullanıcı #{uid}")
            created_dt = _parse_dt(u.get("createdAt"))
            created_day = created_dt.astimezone(TR_TZ).strftime("%Y-%m-%d") if created_dt else ""
            last_active = str(u.get("lastActiveDate") or "") or None
            is_active_today = last_active == today_tr_str
            is_active_7d = bool(last_active and last_active >= d7_str)
            onb = u.get("onboardingCompletedAt") is not None

            if role == "teacher":
                sub_status, expires_iso, is_life = _teacher_subscription_state(u.get("subscription"), now_utc)
                prem = KocumBenimUserPremiumDto(
                    active=sub_status in {"active", "lifetime"},
                    source="panel",
                    plan="Koç Premium" if sub_status in {"active", "lifetime"} else "Ücretsiz",
                    store="panel",
                    expires_at=expires_iso,
                    lifetime=is_life,
                    environment="PRODUCTION",
                )
            elif role == "admin":
                prem = KocumBenimUserPremiumDto(
                    active=True,
                    source="admin",
                    plan="Süper Admin",
                    store="panel",
                    lifetime=True,
                    environment="PRODUCTION",
                )
            else:
                prem = rc_map.get(uid) or KocumBenimUserPremiumDto(
                    active=False,
                    source="revenuecat" if rc_ok else "unconfigured",
                    plan="Ücretsiz",
                )

            f_stats = focus_by_user.get(uid, {"sessions": 0, "minutes": 0})
            t_stats = tasks_by_user.get(uid, {"total": 0, "completed": 0})
            q_cnt = questions_by_user.get(uid, 0)
            tid = u.get("teacherId")
            t_name = teacher_name_map.get(int(tid)) if tid is not None else None

            enriched.append(
                KocumBenimUserDto(
                    id=uid,
                    name=full_name,
                    email=str(u.get("email") or ""),
                    role=role,
                    grade=u.get("grade"),
                    provider=_detect_provider(u),
                    created_at=_to_iso(created_dt),
                    is_today=created_day == today_tr_str,
                    last_active_date=last_active,
                    is_active_today=is_active_today,
                    is_active_7d=is_active_7d,
                    onboarding_completed=onb,
                    has_push_token=uid in push_ids,
                    teacher_name=t_name,
                    streak=int(u.get("streak") or 0),
                    xp=int(u.get("xp") or 0),
                    focus_minutes=f_stats["minutes"],
                    focus_sessions=f_stats["sessions"],
                    tasks_completed=t_stats["completed"],
                    tasks_total=t_stats["total"],
                    questions_count=q_cnt,
                    premium=prem,
                )
            )

        enriched.sort(key=lambda item: (item.created_at or "", item.id), reverse=True)

        total_users = len(enriched)
        total_students = sum(1 for x in enriched if x.role == "student")
        total_teachers = sum(1 for x in enriched if x.role in {"teacher", "admin"})
        today_users = sum(1 for x in enriched if x.is_today)
        active_7d_users = sum(1 for x in enriched if x.is_active_7d)
        premium_users = sum(1 for x in enriched if x.premium.active)
        onboarding_done_users = sum(1 for x in enriched if x.role == "student" and x.onboarding_completed)

        filtered = enriched
        if filter_type == "today":
            filtered = [x for x in filtered if x.is_today]
        elif filter_type == "active_7d":
            filtered = [x for x in filtered if x.is_active_7d]
        elif filter_type == "premium":
            filtered = [x for x in filtered if x.premium.active]
        elif filter_type == "onboarding_done":
            filtered = [x for x in filtered if x.role == "student" and x.onboarding_completed]
        elif filter_type == "onboarding_pending":
            filtered = [x for x in filtered if x.role == "student" and not x.onboarding_completed]
        elif filter_type == "with_coach":
            filtered = [x for x in filtered if x.role == "student" and x.teacher_name]
        elif filter_type == "teachers":
            filtered = [x for x in filtered if x.role in {"teacher", "admin"}]

        if search and search.strip():
            q_low = search.strip().lower()
            filtered = [
                x
                for x in filtered
                if q_low in x.name.lower()
                or q_low in x.email.lower()
                or q_low in str(x.id)
                or (x.grade and q_low in x.grade.lower())
                or (x.teacher_name and q_low in x.teacher_name.lower())
            ]

        total_filtered = len(filtered)
        total_pages = max(1, math.ceil(total_filtered / limit))
        safe_page = min(max(page, 1), total_pages)
        start = (safe_page - 1) * limit
        page_items = filtered[start : start + limit]

        return KocumBenimUsersListDto(
            items=page_items,
            total_users=total_filtered if (search or (filter_type and filter_type != "all")) else total_users,
            total_students=total_students,
            total_teachers=total_teachers,
            today_users=today_users,
            active_7d_users=active_7d_users,
            premium_users=premium_users,
            onboarding_done_users=onboarding_done_users,
            page=safe_page,
            limit=limit,
            total_pages=total_pages,
            mongodb_connected=True,
            revenuecat_connected=rc_ok,
        )
