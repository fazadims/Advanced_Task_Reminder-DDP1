from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from brp.models import Course
from tasks.models import Checkpoint, Task

User = get_user_model()


class DashboardViewTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="faza_demo", password="StrongPassword123!")
        self.other_user = User.objects.create_user(username="other_user", password="StrongPassword123!")
        self.client.force_login(self.user)

        self.course = Course.objects.create(
            user=self.user, code="CSGE601020", name="DDP 1", sks=4
        )
        self.task = Task.objects.create(
            user=self.user,
            course=self.course,
            title="Proyek Kelompok",
            category="PROJECT",
            weight_percentage=Decimal("25.00"),
            deadline=timezone.now() + timedelta(days=5),
        )
        Checkpoint.objects.create(
            task=self.task,
            title="Riset",
            target_deadline=timezone.localtime() + timedelta(minutes=30),
        )

    def test_dashboard_requires_login(self):
        self.client.logout()
        res = self.client.get(reverse("analytics:dashboard"))
        self.assertEqual(res.status_code, 302)
        self.assertIn("/login/", res.url)

    def test_dashboard_ok(self):
        res = self.client.get(reverse("analytics:dashboard"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Proyek Kelompok")
        self.assertContains(res, "Riset")

    def test_dashboard_isolates_other_users(self):
        other_course = Course.objects.create(
            user=self.other_user, code="CSGE999999", name="Rahasia", sks=3
        )
        Task.objects.create(
            user=self.other_user,
            course=other_course,
            title="Tugas Orang Lain",
            deadline=timezone.now() + timedelta(days=2),
        )
        res = self.client.get(reverse("analytics:dashboard"))
        self.assertEqual(res.status_code, 200)
        self.assertNotContains(res, "Tugas Orang Lain")

    def test_dashboard_empty(self):
        Task.objects.filter(user=self.user).delete()
        res = self.client.get(reverse("analytics:dashboard"))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Belum ada tugas")

    def test_done_task_hidden(self):
        self.task.done = True
        self.task.save()
        res = self.client.get(reverse("analytics:dashboard"))
        self.assertNotContains(res, "Proyek Kelompok")


class TaskDetailViewTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="faza_detail", password="StrongPassword123!")
        self.other_user = User.objects.create_user(username="other_detail", password="StrongPassword123!")
        self.client.force_login(self.user)

        course = Course.objects.create(
            user=self.user, code="CSGE601020", name="DDP 1", sks=4
        )
        self.task = Task.objects.create(
            user=self.user,
            course=course,
            title="Kuis 3",
            category="QUIZ",
            weight_percentage=Decimal("5.00"),
            deadline=timezone.now() + timedelta(days=3),
        )

    def test_detail_ok(self):
        res = self.client.get(reverse("analytics:task_detail", args=[self.task.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Kuis 3")
        self.assertContains(res, "Rekomendasi waktu pengerjaan")

    def test_detail_404(self):
        res = self.client.get(reverse("analytics:task_detail", args=[9999]))
        self.assertEqual(res.status_code, 404)

    def test_detail_404_for_other_user(self):
        self.client.force_login(self.other_user)
        res = self.client.get(reverse("analytics:task_detail", args=[self.task.pk]))
        self.assertEqual(res.status_code, 404)

    def test_progress_percentage(self):
        Checkpoint.objects.create(
            task=self.task,
            title="A",
            target_deadline=timezone.now() + timedelta(hours=2),
            is_done=True,
        )
        Checkpoint.objects.create(
            task=self.task,
            title="B",
            target_deadline=timezone.now() + timedelta(hours=4),
        )
        res = self.client.get(reverse("analytics:task_detail", args=[self.task.pk]))
        self.assertEqual(res.context["progress"], 50)


class CrossAppIntegrationTest(TestCase):
    """Verifies end-to-end integration across core, brp, tasks, and analytics."""

    def test_seed_demo_and_all_main_pages_render_with_unified_navbar(self):
        from django.core.management import call_command

        call_command("seed_demo", username="staging_demo", password="StrongPassword123!")
        user = User.objects.get(username="staging_demo")
        self.assertGreaterEqual(Task.objects.filter(user=user).count(), 5)
        self.assertGreaterEqual(Course.objects.filter(user=user).count(), 3)

        self.client.force_login(user)
        for route_name in ("analytics:dashboard", "brp:dashboard", "tasks:task_list", "alerts:inbox"):
            resp = self.client.get(reverse(route_name))
            self.assertEqual(resp.status_code, 200, msg=f"Route {route_name} failed")
            self.assertContains(resp, 'aria-label="Navigasi utama"')
            self.assertContains(resp, reverse("analytics:dashboard"))
            self.assertContains(resp, reverse("brp:dashboard"))
            self.assertContains(resp, reverse("tasks:task_list"))

    def test_scele_ics_sync_populates_tasks_visible_in_analytics_and_tasks(self):
        from core.services.scele_sync import sync_ics_content_for_user

        user = User.objects.create_user(username="sync_int", password="StrongPassword123!")
        Course.objects.create(user=user, code="CSGE601020", name="DDP 1", sks=4)
        ics = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:scele-int-001@ui.ac.id\r\n"
            "SUMMARY:TP 4 DDP 1\r\n"
            "CATEGORIES:CSGE601020\r\n"
            "DTEND:20261220T165500Z\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        result = sync_ics_content_for_user(user, ics)
        self.assertEqual(result["created"], 1)

        self.client.force_login(user)
        self.assertContains(self.client.get(reverse("analytics:dashboard")), "TP 4 DDP 1")
        self.assertContains(self.client.get(reverse("tasks:task_list")), "TP 4 DDP 1")
        self.assertContains(self.client.get(reverse("brp:dashboard")), "TP 4 DDP 1")

