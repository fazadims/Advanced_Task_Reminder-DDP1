"""Tests for Auto-BRP live matching API and Task create/update backend fallback."""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from brp.models import Course, GradingComponent
from tasks.models import Task
from tasks.tests.base import FastTestCase

User = get_user_model()


class TaskAutoBRPTests(FastTestCase):
    def setUp(self):
        self.user_a = User.objects.create_user(username="autobrp_a", password="StrongPass123!")
        self.user_b = User.objects.create_user(username="autobrp_b", password="StrongPass123!")
        self.course_ddp = Course.objects.create(
            user=self.user_a,
            code="CSGE601020",
            name="Dasar-Dasar Pemrograman 1",
            sks=4,
        )
        self.course_other = Course.objects.create(
            user=self.user_b,
            code="CSGE601020",
            name="DDP User B",
            sks=4,
        )
        self.comp_lab = GradingComponent.objects.create(
            course=self.course_ddp,
            name="Praktikum Lab (closed book)",
            category="LAB",
            weight_percentage=10.0,
            item_count=10,
        )
        self.comp_proyek = GradingComponent.objects.create(
            course=self.course_ddp,
            name="Tugas Proyek Akhir",
            category="PROYEK",
            weight_percentage=15.0,
            item_count=1,
        )
        self.comp_other = GradingComponent.objects.create(
            course=self.course_other,
            name="UTS User B",
            category="UTS",
            weight_percentage=30.0,
            item_count=1,
        )
        self.now = timezone.now()
        self.client.force_login(self.user_a)

    def test_brp_match_api_returns_components_and_best_match(self):
        url = reverse("tasks:brp_match_api")
        resp = self.client.get(
            url,
            {
                "course_id": self.course_ddp.pk,
                "title": "Lab 5 Rekursi",
                "category": "LAB",
            },
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["components"]), 2)
        self.assertTrue(data["match"]["matched"])
        self.assertEqual(data["match"]["component_id"], self.comp_lab.pk)
        self.assertEqual(data["match"]["weight_per_item"], 1.0)

        # User isolation: requesting another user's course returns 404
        resp_other = self.client.get(url, {"course_id": self.course_other.pk, "title": "UTS"})
        self.assertEqual(resp_other.status_code, 404)

    def test_task_create_auto_fills_component_and_weight_when_zero(self):
        dl_str = (self.now + timedelta(days=4)).strftime("%Y-%m-%dT%H:%M")
        resp = self.client.post(
            reverse("tasks:task_create"),
            {
                "title": "Tugas Proyek Akhir DDP 1",
                "course": self.course_ddp.pk,
                "category": "PROJECT",
                "deadline": dl_str,
                "estimated_minutes": "240",
                "weight_percentage": "0.00",
                "difficulty": "4",
                "status": "TODO",
            },
        )
        self.assertEqual(resp.status_code, 302)
        task = Task.objects.get(user=self.user_a, title="Tugas Proyek Akhir DDP 1")
        self.assertEqual(task.component, self.comp_proyek)
        self.assertEqual(task.weight_percentage, Decimal("15.00"))
        self.assertIn("Bobot BRP 15%", task.priority_reason)

    def test_task_create_preserves_manual_weight_override(self):
        dl_str = (self.now + timedelta(days=4)).strftime("%Y-%m-%dT%H:%M")
        resp = self.client.post(
            reverse("tasks:task_create"),
            {
                "title": "Lab 6 Custom Weight",
                "course": self.course_ddp.pk,
                "category": "LAB",
                "deadline": dl_str,
                "estimated_minutes": "90",
                "weight_percentage": "5.50",
                "difficulty": "3",
                "status": "TODO",
            },
        )
        self.assertEqual(resp.status_code, 302)
        task = Task.objects.get(user=self.user_a, title="Lab 6 Custom Weight")
        self.assertEqual(task.component, self.comp_lab)
        self.assertEqual(task.weight_percentage, Decimal("5.50"))

    def test_task_create_explicit_component_fills_zero_weight(self):
        dl_str = (self.now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M")
        resp = self.client.post(
            reverse("tasks:task_create"),
            {
                "title": "Presentasi Milestone",
                "course": self.course_ddp.pk,
                "component": self.comp_proyek.pk,
                "category": "OTHER",
                "deadline": dl_str,
                "estimated_minutes": "60",
                "weight_percentage": "0",
                "difficulty": "3",
                "status": "TODO",
            },
        )
        self.assertEqual(resp.status_code, 302)
        task = Task.objects.get(user=self.user_a, title="Presentasi Milestone")
        self.assertEqual(task.component, self.comp_proyek)
        self.assertEqual(task.weight_percentage, Decimal("15.00"))

    def test_task_create_rejects_other_users_or_mismatched_component(self):
        dl_str = (self.now + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M")
        resp = self.client.post(
            reverse("tasks:task_create"),
            {
                "title": "Cross-user component injection",
                "course": self.course_ddp.pk,
                "component": self.comp_other.pk,
                "category": "EXAM",
                "deadline": dl_str,
                "estimated_minutes": "60",
                "weight_percentage": "0",
                "difficulty": "3",
                "status": "TODO",
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(Task.objects.filter(title="Cross-user component injection").exists())
