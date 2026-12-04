import urllib.request
import urllib.error
from datetime import datetime, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.utils import timezone

from brp.models import Course
from brp.services.matcher import match_task_to_brp
from tasks.models import Task

JAKARTA_TZ = ZoneInfo("Asia/Jakarta")


def _unfold_ics_lines(raw_text: str) -> list[str]:
    """Menggabungkan baris lanjutan RFC 5545 (baris diawali spasi atau tab)."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n")
    unfolded_lines: list[str] = []
    for line in normalized.split("\n"):
        if line.startswith((" ", "\t")) and unfolded_lines:
            unfolded_lines[-1] += line[1:]
        else:
            unfolded_lines.append(line)
    return unfolded_lines


def _unescape_ics_text(value: str) -> str:
    return (
        value.replace("\\n", "\n")
        .replace("\\N", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
        .strip()
    )


def _parse_ics_datetime(raw_val: str) -> datetime:
    """Mengubah string DTSTART/DTEND .ics menjadi timezone-aware datetime."""
    val = raw_val.strip()
    if val.endswith("Z"):
        dt_utc = datetime.strptime(val, "%Y%m%dT%H%M%SZ").replace(tzinfo=dt_timezone.utc)
        return dt_utc.astimezone(JAKARTA_TZ)
    if "T" in val:
        dt_naive = datetime.strptime(val[:15], "%Y%m%dT%H%M%S")
        return timezone.make_aware(dt_naive, JAKARTA_TZ)
    # Format tanggal saja (YYYYMMDD) -> anggap deadline pukul 23:55 WIB
    dt_date = datetime.strptime(val[:8], "%Y%m%d").replace(hour=23, minute=55, second=0)
    return timezone.make_aware(dt_date, JAKARTA_TZ)


def parse_ics_events(ics_content: str) -> list[dict]:
    """Mengekstrak daftar VEVENT dari teks file .ics SCELE/EMAS2."""
    if "BEGIN:VCALENDAR" not in ics_content:
        raise ValueError("Format kalender tidak valid: tidak ditemukan tag BEGIN:VCALENDAR.")

    lines = _unfold_ics_lines(ics_content)
    events: list[dict] = []
    current_event: dict | None = None

    for line in lines:
        stripped = line.strip()
        if stripped == "BEGIN:VEVENT":
            current_event = {}
        elif stripped == "END:VEVENT":
            if current_event and current_event.get("summary") and current_event.get("deadline"):
                events.append(current_event)
            current_event = None
        elif current_event is not None and ":" in line:
            prop_part, val_part = line.split(":", 1)
            prop_name = prop_part.split(";", 1)[0].strip().upper()
            val_clean = _unescape_ics_text(val_part)

            if prop_name == "UID":
                current_event["uid"] = val_clean
            elif prop_name == "SUMMARY":
                current_event["summary"] = val_clean
            elif prop_name == "DESCRIPTION":
                current_event["description"] = val_clean
            elif prop_name == "CATEGORIES":
                current_event["categories"] = val_clean
            elif prop_name in ("DTEND", "DTSTART"):
                if prop_name == "DTEND" or "deadline" not in current_event:
                    try:
                        current_event["deadline"] = _parse_ics_datetime(val_clean)
                    except ValueError:
                        pass

    return events


def _match_course_for_event(user, categories: str, summary: str, description: str) -> Course | None:
    """Mencocokkan event SCELE ke Course milik user berdasarkan kode atau nama mata kuliah."""
    courses = list(Course.objects.filter(user=user).prefetch_related("components"))
    if not courses:
        return None

    combined_upper = f"{categories} {summary} {description}".upper()
    for course in courses:
        if course.code.upper() in combined_upper:
            return course

    cat_lower = f"{categories} {summary}".lower()
    for course in courses:
        if course.name.lower() in cat_lower:
            return course

    return None


def fetch_ics_from_url(ics_url: str, timeout: int = 15) -> str:
    """Mengunduh konten .ics dari URL kalender SCELE / EMAS2."""
    url = ics_url.strip()
    if not url.startswith(("http://", "https://")):
        raise ValueError("URL kalender harus diawali dengan http:// atau https://")

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "AdvancedTaskReminder-UI/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except urllib.error.URLError as exc:
        raise ValueError(f"Gagal mengunduh kalender dari URL SCELE: {exc.reason}") from exc


def sync_ics_content_for_user(user, ics_content: str, source_url: str = "") -> dict:
    """Menyinkronkan event .ics ke model Task milik user tanpa duplikat."""
    from decimal import Decimal
    from brp.services.matcher import (
        detect_category_from_title,
        map_brp_category_to_task_category,
    )
    from core.models import UserPreference
    from tasks.services.priority import recalculate_task_priority

    events = parse_ics_events(ics_content)
    created_count = 0
    updated_count = 0

    for idx, ev in enumerate(events):
        uid = ev.get("uid") or f"scele-fallback-{idx}-{ev['summary'][:40]}"
        summary = ev["summary"]
        description = ev.get("description", "")
        categories = ev.get("categories", "")
        deadline = ev["deadline"]

        matched_course = _match_course_for_event(user, categories, summary, description)
        matched_comp = None
        est_weight = 0.0
        if matched_course:
            matched_comp, est_weight = match_task_to_brp(matched_course, summary)

        brp_cat = matched_comp.category if matched_comp else detect_category_from_title(summary)
        task_category = map_brp_category_to_task_category(brp_cat)

        task_obj, created = Task.objects.update_or_create(
            user=user,
            external_uid=uid,
            defaults={
                "title": summary[:200],
                "description": description,
                "category": task_category,
                "deadline": deadline,
                "course": matched_course,
                "component": matched_comp,
                "weight_percentage": Decimal(str(round(est_weight, 2))),
                "source": "SCELE_ICS",
            },
        )
        recalculate_task_priority(task_obj)
        task_obj.save(
            update_fields=["priority_score", "priority_level", "priority_reason", "updated_at"]
        )
        if created:
            created_count += 1
        else:
            updated_count += 1

    pref, _ = UserPreference.objects.get_or_create(user=user)
    pref.ics_last_synced_at = timezone.now()
    update_fields = ["ics_last_synced_at"]
    if source_url:
        pref.ics_feed_url = source_url[:200]
        update_fields.append("ics_feed_url")
    pref.save(update_fields=update_fields)

    return {
        "total_events": len(events),
        "created": created_count,
        "updated": updated_count,
    }