from datetime import datetime, time, timedelta

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.utils import timezone

from core.models import UserPreference, WeeklyClassBlock
from tasks.models import Checkpoint, Task
from tasks.services.priority import priority_breakdown

from . import services


def _busy_blocks_with_source(user, days=8):
    """Returns (busy_blocks, using_sample_schedule) from WeeklyClassBlock or fallback sample."""
    now = timezone.localtime()
    tz = now.tzinfo
    start_date = now.date()

    class_blocks = list(WeeklyClassBlock.objects.filter(user=user))
    if class_blocks:
        blocks = []
        for i in range(days):
            d = start_date + timedelta(days=i)
            for cb in class_blocks:
                if cb.day_of_week == d.weekday():
                    blocks.append(
                        (
                            datetime.combine(d, cb.start_time, tzinfo=tz),
                            datetime.combine(d, cb.end_time, tzinfo=tz),
                        )
                    )
        return blocks, False
    return services.sample_busy_blocks(start_date, days, tz), True


def _busy_blocks(user, days=8):
    """Jadwal sibuk mahasiswa dari WeeklyClassBlock (jika ada) atau contoh jadwal kuliah."""
    blocks, _ = _busy_blocks_with_source(user, days=days)
    return blocks


def _annotate_slot_sessions(plan, today):
    """Adds is_today and duration_minutes metadata to each recommended session."""
    for s in plan.get("sessions", []):
        s["is_today"] = s["start"].date() == today
        s["duration_minutes"] = max(1, int(round((s["end"] - s["start"]).total_seconds() / 60)))
    return plan


def _rank_tasks_canonical(tasks, now):
    """Ranks tasks using the single canonical 0–100 priority engine."""
    rows = []
    for t in tasks:
        info = priority_breakdown(t, now=now)
        rows.append(
            {
                "task": t,
                "score": info["score"],
                "level": info["level"],
                "level_label": info["level_label"],
                "reasons": info["reasons"],
                "breakdown": info,
                "hours": services.task_hours(t),
            }
        )
    rows.sort(key=lambda r: (-r["score"], r["task"].deadline))
    return rows


@login_required
def dashboard(request):
    """Dashboard 'Hari Ini' — terisolasi per user yang login dengan skor prioritas 0–100 terpadu."""
    now = timezone.now()
    local_now = timezone.localtime(now)
    today = local_now.date()
    day_start = datetime.combine(today, time.min, tzinfo=local_now.tzinfo)
    day_end = day_start + timedelta(days=1)

    tasks = list(
        Task.objects.filter(user=request.user)
        .exclude(status__in=("DONE", "ARCHIVED"))
        .select_related("course")
        .prefetch_related("checkpoints")
    )

    rows = _rank_tasks_canonical(tasks, now)
    score_by_task_id = {r["task"].pk: r["score"] for r in rows}

    labels, hours = services.workload_by_day(tasks, today, 14)
    day_tasks = []
    for i in range(14):
        d = today + timedelta(days=i)
        day_tasks.append(
            [
                {"title": t.title, "hours": services.task_hours(t)}
                for t in tasks
                if t.deadline.date() == d
            ]
        )
    crunch = [
        {"year": y, "week": w, "hours": h}
        for (y, w), h in sorted(services.crunch_weeks(tasks).items())
    ]
    checkpoints_qs = (
        Checkpoint.objects.filter(
            task__user=request.user,
            is_done=False,
            target_deadline__gte=day_start,
            target_deadline__lt=day_end,
        )
        .exclude(task__status__in=("DONE", "ARCHIVED"))
        .select_related("task", "task__course")
    )
    checkpoints = sorted(
        checkpoints_qs,
        key=lambda cp: (-score_by_task_id.get(cp.task_id, 0.0), cp.target_deadline, cp.order, cp.pk),
    )
    today_checkpoint_minutes = sum(int(cp.estimated_minutes or 0) for cp in checkpoints)
    today_checkpoint_hours = round(today_checkpoint_minutes / 60.0, 1)

    suggestion = None
    using_sample_schedule = False
    if rows:
        top = rows[0]["task"]
        busy_blocks, using_sample_schedule = _busy_blocks_with_source(request.user)
        plan = _annotate_slot_sessions(
            services.recommend_slots(top, busy_blocks, local_now),
            today,
        )
        suggestion = {
            "task": top,
            **plan,
        }

    pref = UserPreference.objects.filter(user=request.user).first()
    last_synced_at = None
    if pref:
        sync_times = [t for t in (pref.gcal_last_synced_at, pref.ics_last_synced_at) if t]
        if sync_times:
            last_synced_at = max(sync_times)

    top_row = rows[0] if rows else None
    up_next_total = max(0, len(rows) - 1)
    up_next_rows = rows[1:5]
    up_next_more = max(0, up_next_total - len(up_next_rows))
    top_next_checkpoint = None
    top_cp_stats = {"done": 0, "total": 0, "percent": 0}
    if top_row:
        top_cps = list(top_row["task"].checkpoints.all())
        cp_total = len(top_cps)
        cp_done = sum(1 for cp in top_cps if cp.is_done)
        top_cp_stats = {
            "done": cp_done,
            "total": cp_total,
            "percent": round((cp_done / cp_total) * 100) if cp_total else 0,
        }
        top_next_checkpoint = next((cp for cp in top_cps if not cp.is_done), None)

    crunch_peak = max(crunch, key=lambda c: c["hours"]) if crunch else None

    peak_day_label = None
    peak_day_hours = 0
    if hours:
        max_h = max(hours)
        if max_h > 0:
            peak_idx = hours.index(max_h)
            peak_day_label = labels[peak_idx]
            peak_day_hours = max_h

    context = {
        "rows": rows,
        "top_row": top_row,
        "up_next_rows": up_next_rows,
        "up_next_total": up_next_total,
        "up_next_more": up_next_more,
        "top_next_checkpoint": top_next_checkpoint,
        "top_cp_stats": top_cp_stats,
        "suggestion": suggestion,
        "using_sample_schedule": using_sample_schedule,
        "checkpoints": checkpoints,
        "today_checkpoint_minutes": today_checkpoint_minutes,
        "today_checkpoint_hours": today_checkpoint_hours,
        "total_hours": round(sum(r["hours"] for r in rows), 1),
        "crunch": crunch,
        "crunch_peak": crunch_peak,
        "labels": labels,
        "hours": hours,
        "day_tasks": day_tasks,
        "peak_day_label": peak_day_label,
        "peak_day_hours": peak_day_hours,
        "now": now,
        "last_synced_at": last_synced_at,
    }
    return render(request, "analytics/dashboard.html", context)


@login_required
def task_detail(request, pk):
    """Legacy analytics detail route delegated directly to the canonical interactive tasks:task_detail workspace."""
    from tasks.views import task_detail as canonical_task_detail

    return canonical_task_detail(request, pk)
