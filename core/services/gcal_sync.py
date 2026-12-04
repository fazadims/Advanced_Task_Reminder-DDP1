import json
import os
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from brp.services.matcher import (
    detect_category_from_title,
    map_brp_category_to_task_category,
    match_task_to_brp,
)
from core.models import UserPreference
from core.services.scele_sync import _match_course_for_event
from tasks.models import Task
from tasks.services.priority import recalculate_task_priority

JAKARTA_TZ = ZoneInfo("Asia/Jakarta")
GCAL_SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


def get_user_preference(user) -> UserPreference:
    pref, _ = UserPreference.objects.get_or_create(user=user)
    return pref


def is_gcal_oauth_configured() -> bool:
    """Mengembalikan True jika GOOGLE_CLIENT_ID dan GOOGLE_CLIENT_SECRET sudah diisi."""
    return bool(
        getattr(settings, "GOOGLE_CLIENT_ID", "").strip()
        and getattr(settings, "GOOGLE_CLIENT_SECRET", "").strip()
    )


def is_gcal_demo_mode(pref: UserPreference | None) -> bool:
    """Mengembalikan True jika koneksi Google Calendar user menggunakan Mode Demo."""
    if not pref or not pref.gcal_credentials_json:
        return False
    try:
        data = json.loads(pref.gcal_credentials_json)
        return isinstance(data, dict) and data.get("mode") == "demo"
    except (ValueError, TypeError):
        return False


def connect_demo_gcal(user) -> UserPreference:
    """Menghubungkan akun user ke Google Calendar Mode Demo (tanpa kredensial GCP)."""
    pref = get_user_preference(user)
    payload = {
        "mode": "demo",
        "account": f"{user.username}@demo.calendar.local",
        "connected_at": timezone.now().isoformat(),
    }
    pref.gcal_credentials_json = json.dumps(payload)
    pref.gcal_sync_token = ""
    pref.save(update_fields=["gcal_credentials_json", "gcal_sync_token"])
    return pref


def build_google_oauth_flow(
    state: str | None = None,
    redirect_uri: str | None = None,
    code_verifier: str | None = None,
) -> Flow:
    resolved_redirect_uri = (
        redirect_uri
        or getattr(
            settings,
            "GOOGLE_REDIRECT_URI",
            "http://127.0.0.1:8000/integrations/gcal/callback/",
        )
    )
    if getattr(settings, "DEBUG", False) and resolved_redirect_uri.startswith("http://"):
        os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")

    client_config = {
        "web": {
            "client_id": getattr(settings, "GOOGLE_CLIENT_ID", "").strip(),
            "client_secret": getattr(settings, "GOOGLE_CLIENT_SECRET", "").strip(),
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [resolved_redirect_uri],
        }
    }
    flow_kwargs = {"scopes": GCAL_SCOPES, "state": state}
    if code_verifier:
        flow_kwargs["code_verifier"] = code_verifier
        flow_kwargs["autogenerate_code_verifier"] = False

    flow = Flow.from_client_config(client_config, **flow_kwargs)
    flow.redirect_uri = resolved_redirect_uri
    if code_verifier:
        flow.code_verifier = code_verifier
    return flow


def get_gcal_service(user):
    pref = get_user_preference(user)
    if not pref.gcal_credentials_json:
        raise ValueError("Akun Google Calendar belum terhubung.")
    if is_gcal_demo_mode(pref):
        return None

    info = json.loads(pref.gcal_credentials_json)
    creds = Credentials.from_authorized_user_info(info, GCAL_SCOPES)
    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        pref.gcal_credentials_json = creds.to_json()
        pref.save(update_fields=["gcal_credentials_json"])

    return build("calendar", "v3", credentials=creds)


def _upsert_gcal_event_task(
    user,
    *,
    event_id: str,
    summary: str,
    description: str,
    deadline: datetime,
    is_demo: bool = False,
) -> Task:
    """Menyimpan/memperbarui event Google Calendar ke model Task + Auto-BRP & skor prioritas."""
    matched_course = _match_course_for_event(user, "", summary, description)
    matched_comp = None
    est_weight = 0.0
    if matched_course:
        matched_comp, est_weight = match_task_to_brp(matched_course, summary)

    brp_cat = matched_comp.category if matched_comp else detect_category_from_title(summary)
    task_category = map_brp_category_to_task_category(brp_cat)

    existing = Task.objects.filter(user=user, gcal_event_id=event_id).first()
    defaults = {
        "title": summary[:200],
        "description": description,
        "deadline": deadline,
        "source": "GCAL",
    }
    if is_demo:
        defaults["is_demo"] = True

    if existing is None:
        defaults["category"] = task_category
        if matched_course:
            defaults["course"] = matched_course
        if matched_comp:
            defaults["component"] = matched_comp
            defaults["weight_percentage"] = Decimal(str(round(est_weight, 2)))
    else:
        if not existing.course_id and matched_course:
            defaults["course"] = matched_course
        if not existing.component_id and matched_comp:
            defaults["component"] = matched_comp
            if existing.weight_percentage == Decimal("0.00") and est_weight > 0:
                defaults["weight_percentage"] = Decimal(str(round(est_weight, 2)))

    task_obj, _ = Task.objects.update_or_create(
        user=user,
        gcal_event_id=event_id,
        defaults=defaults,
    )
    recalculate_task_priority(task_obj)
    task_obj.save(
        update_fields=["priority_score", "priority_level", "priority_reason", "updated_at"]
    )
    return task_obj


def _demo_gcal_sample_events() -> list[dict]:
    """Menghasilkan contoh event kalender akademik untuk simulasi Google Calendar Mode Demo."""
    local_now = timezone.localtime(timezone.now(), JAKARTA_TZ)
    base_day = local_now.replace(minute=0, second=0, microsecond=0)
    return [
        {
            "id": "demo-gcal-evt-ddp1-proyek",
            "summary": "[CSGE601020] Evaluasi & Demo Tugas Proyek Akhir DDP 1",
            "description": "Event contoh dari Google Calendar (Mode Demo). Siapkan repositori GitHub dan demo fitur utama.",
            "deadline": (base_day + timedelta(days=3)).replace(hour=19, minute=0),
        },
        {
            "id": "demo-gcal-evt-matdis1-kuis",
            "summary": "[CSGE601010] Post-class Quiz Matematika Diskret 1",
            "description": "Event contoh dari Google Calendar (Mode Demo). Review materi kombinatorik sebelum kuis.",
            "deadline": (base_day + timedelta(days=5)).replace(hour=21, minute=0),
        },
        {
            "id": "demo-gcal-evt-kalkulus1-kuis",
            "summary": "[CSGE601012] Kuis Persiapan UAS Kalkulus 1",
            "description": "Event contoh dari Google Calendar (Mode Demo). Latihan soal integral dan aplikasi turunan.",
            "deadline": (base_day + timedelta(days=7)).replace(hour=16, minute=0),
        },
    ]


def push_task_to_gcal(task: Task) -> str:
    """Mengirim atau memperbarui deadline Task ke Google Calendar user."""
    pref = get_user_preference(task.user)
    if is_gcal_demo_mode(pref):
        demo_id = task.gcal_event_id or f"demo-gcal-task-{task.pk}"
        if task.gcal_event_id != demo_id:
            task.gcal_event_id = demo_id
            task.save(update_fields=["gcal_event_id"])
        return demo_id

    service = get_gcal_service(task.user)

    end_dt = timezone.localtime(task.deadline, JAKARTA_TZ)
    start_dt = end_dt - timedelta(hours=1)
    course_prefix = f"[{task.course.code}] " if task.course else ""

    event_body = {
        "summary": f"{course_prefix}{task.title}",
        "description": task.description or "Deadline tugas dari Advanced Task Reminder (ATR).",
        "start": {"dateTime": start_dt.isoformat(), "timeZone": "Asia/Jakarta"},
        "end": {"dateTime": end_dt.isoformat(), "timeZone": "Asia/Jakarta"},
    }

    if task.gcal_event_id:
        updated = (
            service.events()
            .patch(
                calendarId=pref.gcal_calendar_id,
                eventId=task.gcal_event_id,
                body=event_body,
            )
            .execute()
        )
        return updated["id"]

    created = (
        service.events()
        .insert(calendarId=pref.gcal_calendar_id, body=event_body)
        .execute()
    )
    task.gcal_event_id = created["id"]
    task.save(update_fields=["gcal_event_id"])
    return created["id"]


def pull_events_from_gcal(user) -> dict:
    """Menarik perubahan event dari Google Calendar ke model Task menggunakan syncToken."""
    pref = get_user_preference(user)
    if is_gcal_demo_mode(pref):
        synced_count = 0
        for item in _demo_gcal_sample_events():
            _upsert_gcal_event_task(
                user,
                event_id=item["id"],
                summary=item["summary"],
                description=item["description"],
                deadline=item["deadline"],
                is_demo=True,
            )
            synced_count += 1
        pref.gcal_sync_token = "demo-sync-token"
        pref.gcal_last_synced_at = timezone.now()
        pref.save(update_fields=["gcal_sync_token", "gcal_last_synced_at"])
        return {"pulled": synced_count, "mode": "demo"}

    service = get_gcal_service(user)

    kwargs = {"calendarId": pref.gcal_calendar_id, "singleEvents": True}
    if pref.gcal_sync_token:
        kwargs["syncToken"] = pref.gcal_sync_token
    else:
        kwargs["timeMin"] = timezone.now().isoformat()

    try:
        response = service.events().list(**kwargs).execute()
    except HttpError as exc:
        if getattr(exc.resp, "status", None) == 410:
            pref.gcal_sync_token = ""
            pref.save(update_fields=["gcal_sync_token"])
            response = (
                service.events()
                .list(
                    calendarId=pref.gcal_calendar_id,
                    singleEvents=True,
                    timeMin=timezone.now().isoformat(),
                )
                .execute()
            )
        else:
            raise

    synced_count = 0
    for item in response.get("items", []):
        if item.get("status") == "cancelled":
            continue
        event_id = item.get("id")
        summary = item.get("summary", "").strip()
        end_info = item.get("end", {})
        raw_end = end_info.get("dateTime") or end_info.get("date")
        if not event_id or not summary or not raw_end:
            continue

        if "T" in raw_end:
            deadline = datetime.fromisoformat(raw_end)
            if timezone.is_naive(deadline):
                deadline = timezone.make_aware(deadline, JAKARTA_TZ)
        else:
            dt_date = datetime.strptime(raw_end[:10], "%Y-%m-%d").replace(hour=23, minute=55)
            deadline = timezone.make_aware(dt_date, JAKARTA_TZ)

        _upsert_gcal_event_task(
            user,
            event_id=event_id,
            summary=summary,
            description=item.get("description", ""),
            deadline=deadline,
        )
        synced_count += 1

    if response.get("nextSyncToken"):
        pref.gcal_sync_token = response["nextSyncToken"]
    pref.gcal_last_synced_at = timezone.now()
    pref.save(update_fields=["gcal_sync_token", "gcal_last_synced_at"])

    return {"pulled": synced_count, "mode": "oauth"}


def sync_two_way_gcal(user) -> dict:
    """Menjalankan sinkronisasi dua arah: push task aktif ke GCal dan pull perubahan GCal."""
    pref = get_user_preference(user)
    if not pref.gcal_credentials_json:
        raise ValueError("Akun Google Calendar belum terhubung.")

    pushed = 0
    active_tasks = (
        Task.objects.filter(user=user, is_completed=False)
        .exclude(status="ARCHIVED")
        .select_related("course")
    )
    for task in active_tasks:
        push_task_to_gcal(task)
        pushed += 1

    pull_res = pull_events_from_gcal(user)
    return {
        "pushed": pushed,
        "pulled": pull_res["pulled"],
        "mode": pull_res.get("mode", "demo" if is_gcal_demo_mode(pref) else "oauth"),
    }