from datetime import datetime, timezone as dt_timezone
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from googleapiclient.errors import HttpError

from core.models import UserPreference
from core.services.gcal_sync import pull_events_from_gcal, push_task_to_gcal
from tasks.models import Task


class GoogleCalendarSyncTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="gcal_user", password="password123")
        self.pref = UserPreference.objects.create(
            user=self.user,
            gcal_credentials_json=(
                '{"token": "fake-token", "refresh_token": "fake-refresh", '
                '"client_id": "id", "client_secret": "sec"}'
            ),
        )
        self.task = Task.objects.create(
            user=self.user,
            title="TP 2 DDP 1",
            deadline=datetime(2026, 12, 10, 16, 55, tzinfo=dt_timezone.utc),
        )
        self.client = Client()
        self.client.login(username="gcal_user", password="password123")

    @patch("core.views.build_google_oauth_flow")
    def test_oauth_callback_saves_credentials(self, mock_flow_builder):
        mock_flow = MagicMock()
        mock_flow.credentials.to_json.return_value = '{"token": "new-oauth-token"}'
        mock_flow_builder.return_value = mock_flow

        session = self.client.session
        session["gcal_oauth_state"] = "valid-state-123"
        session.save()

        response = self.client.get(
            reverse("core:gcal_callback"),
            {"state": "valid-state-123", "code": "auth-code-xyz"},
        )
        self.assertEqual(response.status_code, 302)
        self.pref.refresh_from_db()
        self.assertEqual(self.pref.gcal_credentials_json, '{"token": "new-oauth-token"}')

    @patch("core.services.gcal_sync.Credentials.from_authorized_user_info")
    @patch("core.services.gcal_sync.build")
    def test_push_task_to_gcal_sets_event_id(self, mock_build, mock_creds):
        mock_creds.return_value = MagicMock(expired=False)
        mock_service = MagicMock()
        mock_service.events.return_value.insert.return_value.execute.return_value = {
            "id": "gcal-evt-999"
        }
        mock_build.return_value = mock_service

        event_id = push_task_to_gcal(self.task)
        self.task.refresh_from_db()

        self.assertEqual(event_id, "gcal-evt-999")
        self.assertEqual(self.task.gcal_event_id, "gcal-evt-999")

    @patch("core.services.gcal_sync.Credentials.from_authorized_user_info")
    @patch("core.services.gcal_sync.build")
    def test_pull_events_from_gcal_upserts_without_duplicates(self, mock_build, mock_creds):
        mock_creds.return_value = MagicMock(expired=False)
        mock_service = MagicMock()
        mock_service.events.return_value.list.return_value.execute.return_value = {
            "items": [
                {
                    "id": "gcal-incoming-1",
                    "summary": "Belajar UAS Kalkulus",
                    "end": {"dateTime": "2026-12-12T20:00:00+07:00"},
                }
            ],
            "nextSyncToken": "token-abc-123",
        }
        mock_build.return_value = mock_service

        res1 = pull_events_from_gcal(self.user)
        self.assertEqual(res1["pulled"], 1)
        self.assertEqual(
            Task.objects.filter(user=self.user, gcal_event_id="gcal-incoming-1").count(), 1
        )

        # Pull ulang dengan event ID sama tidak boleh membuat duplikat
        pull_events_from_gcal(self.user)
        self.assertEqual(
            Task.objects.filter(user=self.user, gcal_event_id="gcal-incoming-1").count(), 1
        )
        self.pref.refresh_from_db()
        self.assertEqual(self.pref.gcal_sync_token, "token-abc-123")

    @patch("core.services.gcal_sync.Credentials.from_authorized_user_info")
    @patch("core.services.gcal_sync.build")
    def test_pull_events_resets_sync_token_on_410_gone(self, mock_build, mock_creds):
        mock_creds.return_value = MagicMock(expired=False)
        self.pref.gcal_sync_token = "expired-token"
        self.pref.save(update_fields=["gcal_sync_token"])

        mock_resp = MagicMock()
        mock_resp.status = 410
        http_410 = HttpError(resp=mock_resp, content=b"Sync token expired")

        mock_service = MagicMock()
        mock_service.events.return_value.list.return_value.execute.side_effect = [
            http_410,
            {"items": [], "nextSyncToken": "fresh-token-456"},
        ]
        mock_build.return_value = mock_service

        res = pull_events_from_gcal(self.user)
        self.assertEqual(res["pulled"], 0)
        self.pref.refresh_from_db()
        self.assertEqual(self.pref.gcal_sync_token, "fresh-token-456")

    def test_gcal_connect_without_env_activates_demo_mode(self):
        from django.test import override_settings
        from core.services.gcal_sync import is_gcal_demo_mode

        self.pref.gcal_credentials_json = ""
        self.pref.save(update_fields=["gcal_credentials_json"])

        with override_settings(GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET=""):
            resp = self.client.get(reverse("core:gcal_connect"), follow=True)
            self.assertEqual(resp.status_code, 200)
            self.pref.refresh_from_db()
            self.assertTrue(is_gcal_demo_mode(self.pref))
            self.assertContains(resp, "Mode Demo")

    def test_gcal_demo_two_way_sync_idempotent_with_auto_brp(self):
        from decimal import Decimal
        from django.test import override_settings
        from brp.services.json_io import apply_builtin_preset

        apply_builtin_preset(self.user, "fasilkom_sem1.json")
        self.pref.gcal_credentials_json = ""
        self.pref.save(update_fields=["gcal_credentials_json"])

        with override_settings(GOOGLE_CLIENT_ID="", GOOGLE_CLIENT_SECRET=""):
            self.client.get(reverse("core:gcal_connect"))
            resp1 = self.client.post(reverse("core:gcal_sync"))
            self.assertEqual(resp1.status_code, 302)

            self.task.refresh_from_db()
            self.assertTrue(self.task.gcal_event_id.startswith("demo-gcal-task-"))

            gcal_tasks = Task.objects.filter(user=self.user, source="GCAL")
            self.assertEqual(gcal_tasks.count(), 3)

            # Auto-BRP terpetakan pada event DDP1 Proyek Akhir (15%)
            ddp_evt = gcal_tasks.get(gcal_event_id="demo-gcal-evt-ddp1-proyek")
            self.assertIsNotNone(ddp_evt.course)
            self.assertEqual(ddp_evt.course.code, "CSGE601020")
            self.assertIsNotNone(ddp_evt.component)
            self.assertEqual(ddp_evt.weight_percentage, Decimal("15.00"))
            self.assertGreater(ddp_evt.priority_score, 0)

            self.pref.refresh_from_db()
            self.assertIsNotNone(self.pref.gcal_last_synced_at)

            # Sync ulang tidak boleh menduplikasi event demo
            self.client.post(reverse("core:gcal_sync"))
            self.assertEqual(Task.objects.filter(user=self.user, source="GCAL").count(), 3)

    @patch("core.views.build_google_oauth_flow")
    def test_oauth_connect_and_callback_preserve_pkce_code_verifier(self, mock_flow_builder):
        from django.test import override_settings

        mock_connect_flow = MagicMock()
        mock_connect_flow.authorization_url.return_value = (
            "https://accounts.google.com/o/oauth2/auth?state=pkce-state",
            "pkce-state",
        )
        mock_connect_flow.code_verifier = "secret-pkce-verifier-xyz"

        mock_cb_flow = MagicMock()
        mock_cb_flow.credentials.to_json.return_value = '{"token": "real-oauth-token"}'
        mock_flow_builder.side_effect = [mock_connect_flow, mock_cb_flow]

        with override_settings(GOOGLE_CLIENT_ID="real-id", GOOGLE_CLIENT_SECRET="real-secret"):
            resp_connect = self.client.get(reverse("core:gcal_connect"))
            self.assertEqual(resp_connect.status_code, 302)
            self.assertIn("accounts.google.com", resp_connect["Location"])
            self.assertEqual(self.client.session["gcal_oauth_code_verifier"], "secret-pkce-verifier-xyz")

            resp_cb = self.client.get(
                reverse("core:gcal_callback"),
                {"state": "pkce-state", "code": "google-code-123"},
            )
            self.assertEqual(resp_cb.status_code, 302)
            _, cb_kwargs = mock_flow_builder.call_args_list[1]
            self.assertEqual(cb_kwargs["code_verifier"], "secret-pkce-verifier-xyz")
            self.assertEqual(cb_kwargs["state"], "pkce-state")
            self.pref.refresh_from_db()
            self.assertEqual(self.pref.gcal_credentials_json, '{"token": "real-oauth-token"}')

    def test_scele_sync_maps_category_and_records_timestamp(self):
        from brp.services.json_io import apply_builtin_preset
        from core.services.scele_sync import sync_ics_content_for_user

        apply_builtin_preset(self.user, "fasilkom_sem1.json")
        sample_ics = (
            "BEGIN:VCALENDAR\r\n"
            "VERSION:2.0\r\n"
            "BEGIN:VEVENT\r\n"
            "UID:scele-quiz-matdis-1\r\n"
            "SUMMARY:Post-class Quiz 3\r\n"
            "CATEGORIES:CSGE601010\r\n"
            "DTEND:20261215T165500Z\r\n"
            "END:VEVENT\r\n"
            "END:VCALENDAR\r\n"
        )
        res = sync_ics_content_for_user(self.user, sample_ics, source_url="https://scele.cs.ui.ac.id/cal.ics")
        self.assertEqual(res["created"], 1)
        synced = Task.objects.get(user=self.user, external_uid="scele-quiz-matdis-1")
        self.assertEqual(synced.category, "QUIZ")
        self.assertIsNotNone(synced.component)
        self.assertIn("Post-class", synced.component.name)
        self.assertEqual(float(synced.weight_percentage), 4.0)
        self.pref.refresh_from_db()
        self.assertIsNotNone(self.pref.ics_last_synced_at)
        self.assertEqual(self.pref.ics_feed_url, "https://scele.cs.ui.ac.id/cal.ics")