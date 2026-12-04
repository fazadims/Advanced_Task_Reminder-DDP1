from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone

from brp.models import Course
from tasks.models import Checkpoint, Task
from tasks.services.priority import recalculate_task_priority

User = get_user_model()


class Command(BaseCommand):
    help = "Isi database dengan data demo untuk akun mahasiswa (default: demo)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--username",
            default="demo",
            help="Username target untuk data demo (otomatis dibuat jika belum ada).",
        )
        parser.add_argument(
            "--password",
            default="DemoDDP123!",
            help="Kata sandi jika akun demo baru dibuat.",
        )

    def handle(self, *args, **options):
        username = options["username"]
        password = options["password"]
        user, created = User.objects.get_or_create(
            username=username,
            defaults={"email": f"{username}@ui.ac.id"},
        )
        if created:
            user.set_password(password)
            user.save()

        Checkpoint.objects.filter(task__user=user).delete()
        Task.objects.filter(user=user).delete()

        now = timezone.now()
        ddp, _ = Course.objects.get_or_create(
            user=user,
            code="CSGE601020",
            defaults={"name": "Dasar-Dasar Pemrograman 1", "sks": 4},
        )
        mat, _ = Course.objects.get_or_create(
            user=user,
            code="CSGE601010",
            defaults={"name": "Matematika Diskret 1", "sks": 3},
        )
        sisdig, _ = Course.objects.get_or_create(
            user=user,
            code="CSGE601012",
            defaults={"name": "Sistem Digital", "sks": 4},
        )

        data = [
            (ddp, "Proyek Kelompok ATR", "PROJECT", 25, 17, 5, 360),
            (ddp, "Kuis 3", "QUIZ", 5, 2, 2, 90),
            (mat, "UTS Matdis", "EXAM", 30, 2, 5, 300),
            (mat, "Tugas Pemodelan", "TP", 10, 4, 3, 180),
            (mat, "Tugas Kelompok", "PROJECT", 15, 4, 4, 240),
            (sisdig, "Lab 7", "LAB", 3, 1, 2, 120),
            (sisdig, "UAS Sisdig", "EXAM", 30, 25, 5, 360),
        ]
        phases = ["RESEARCH", "DRAFT", "SUBMIT"]
        for course, title, cat, weight, days, diff, est_min in data:
            task = Task(
                user=user,
                course=course,
                title=title,
                category=cat,
                weight_percentage=Decimal(str(weight)),
                deadline=now + timedelta(days=days),
                difficulty=diff,
                estimated_minutes=est_min,
                is_demo=True,
                source="demo",
            )
            recalculate_task_priority(task, now=now)
            task.save()

            step_minutes = max(20, est_min // 3)
            for i, (step, phase) in enumerate(zip(["Riset", "Draft", "Finalisasi"], phases), start=1):
                offset_days = max(0, min(days - 1, (i - 1) * max(days // 3, 1)))
                cp_deadline = min(now + timedelta(days=offset_days, hours=3), task.deadline - timedelta(hours=1))
                is_done = i == 1 and days > 10
                Checkpoint.objects.create(
                    task=task,
                    title=f"{step} - {title}",
                    phase=phase,
                    target_deadline=cp_deadline,
                    estimated_minutes=step_minutes,
                    order=i,
                    is_done=is_done,
                    completed_at=now if is_done else None,
                )
            task.sync_status_from_checkpoints(save=True)

        self.stdout.write(
            self.style.SUCCESS(f"Data demo berhasil dibuat untuk user '{username}' ({len(data)} tugas).")
        )
