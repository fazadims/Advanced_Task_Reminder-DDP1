import json
from django.test import TestCase
from django.urls import reverse
from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile

from brp.models import Course, GradingComponent
from brp.services.matcher import (
    detect_category_from_title,
    match_task_to_brp,
    calculate_course_grade,
)
from brp.services.json_io import (
    export_courses_to_json,
    import_courses_from_json,
    apply_builtin_preset,
)


class BRPMatcherAndGradeTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="mahasiswa", password="password123")
        self.course = Course.objects.create(
            user=self.user,
            code="CSGE601020",
            name="Dasar-Dasar Pemrograman 1",
            sks=4,
        )
        self.comp_tp = GradingComponent.objects.create(
            course=self.course,
            name="Tugas Pemrograman",
            category="TP",
            weight_percentage=40.0,
            item_count=4,  # 10% per TP
        )
        self.comp_uts = GradingComponent.objects.create(
            course=self.course,
            name="UTS",
            category="UTS",
            weight_percentage=30.0,
            item_count=1,
        )
        self.comp_uas = GradingComponent.objects.create(
            course=self.course,
            name="UAS",
            category="UAS",
            weight_percentage=30.0,
            item_count=1,
        )

    def test_detect_category(self):
        self.assertEqual(detect_category_from_title("TP 1 - Python Dasar"), "TP")
        self.assertEqual(detect_category_from_title("Ujian Tengah Semester"), "UTS")

    def test_match_task_to_brp(self):
        comp, weight = match_task_to_brp(self.course, "Tugas Pemrograman 2")
        self.assertEqual(comp, self.comp_tp)
        self.assertEqual(weight, 10.0)

    def test_calculate_course_grade(self):
        graded = [
            {"title": "TP 1", "score": 90},   # 90% * 10% = 9.0
            {"title": "UTS", "score": 80},    # 80% * 30% = 24.0
        ]
        result = calculate_course_grade(self.course, graded)
        self.assertEqual(result["earned_points"], 33.0)
        self.assertEqual(result["completed_weight"], 40.0)
        self.assertEqual(result["current_average"], 82.5)
        self.assertEqual(result["projected_letter"], "A-")


class BRPJsonAndPresetTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="peserta_ddp", password="password123")
        self.course = Course.objects.create(
            user=self.user,
            code="CSGE601020",
            name="Dasar-Dasar Pemrograman 1",
            sks=4,
            semester="Gasal 2026/2027",
        )
        GradingComponent.objects.create(
            course=self.course,
            name="UTS",
            category="UTS",
            weight_percentage=50.0,
            item_count=1,
        )
        GradingComponent.objects.create(
            course=self.course,
            name="UAS",
            category="UAS",
            weight_percentage=50.0,
            item_count=1,
        )

    def test_export_and_reimport_roundtrip(self):
        exported_str = export_courses_to_json(self.user)
        parsed = json.loads(exported_str)
        self.assertEqual(parsed["schema_version"], "1.0")
        self.assertEqual(len(parsed["courses"]), 1)

        # Hapus mata kuliah lalu impor ulang dari hasil ekspor
        Course.objects.filter(user=self.user).delete()
        self.assertEqual(Course.objects.filter(user=self.user).count(), 0)

        result = import_courses_from_json(self.user, exported_str)
        self.assertEqual(result["created"], 1)
        restored = Course.objects.get(user=self.user, code="CSGE601020")
        self.assertEqual(restored.components.count(), 2)
        self.assertTrue(restored.is_weight_valid)

    def test_import_rejects_invalid_json_or_over_100_weight(self):
        with self.assertRaises(ValueError):
            import_courses_from_json(self.user, "{bukan-json-valid")

        over_weight_payload = json.dumps({
            "schema_version": "1.0",
            "courses": [
                {
                    "code": "CSGE999999",
                    "name": "Matkul Bobot Berlebih",
                    "sks": 3,
                    "components": [
                        {"name": "UTS", "category": "UTS", "weight_percentage": 60.0, "item_count": 1},
                        {"name": "UAS", "category": "UAS", "weight_percentage": 60.0, "item_count": 1},
                    ],
                }
            ],
        })
        with self.assertRaises(ValueError):
            import_courses_from_json(self.user, over_weight_payload)

        # Pastikan matkul tidak valid tidak tersimpan sebagian ke DB
        self.assertFalse(Course.objects.filter(user=self.user, code="CSGE999999").exists())

    def test_apply_builtin_preset_and_views(self):
        self.client.login(username="peserta_ddp", password="password123")

        # Uji endpoint POST preset
        resp_preset = self.client.post(reverse("brp:load_preset"))
        self.assertEqual(resp_preset.status_code, 302)
        self.assertGreaterEqual(Course.objects.filter(user=self.user).count(), 3)

        # Uji endpoint GET export JSON
        resp_export = self.client.get(reverse("brp:export_json"))
        self.assertEqual(resp_export.status_code, 200)
        self.assertEqual(resp_export["Content-Type"], "application/json")

        # Uji endpoint POST import JSON via unggahan file
        upload = SimpleUploadedFile(
            "backup.json",
            resp_export.content,
            content_type="application/json",
        )
        resp_import = self.client.post(reverse("brp:import_json"), {"json_file": upload})
        self.assertEqual(resp_import.status_code, 302)


class BRPParserAndPreviewTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="brp_tester", password="password123")
        self.client.force_login(self.user)
        self.course = Course.objects.create(
            user=self.user,
            code="CSGE601020",
            name="Dasar-Dasar Pemrograman 1",
            sks=4,
        )

    def test_parse_ui_ddp1_table_with_bonus_and_rubric_noise(self):
        from brp.services.parser import parse_brp_components

        sample_ddp1_text = """
KRITERIA PENILAIAN

Bentuk Evaluasi Sub-CPMK Instrumen Frekuensi Bobot Evaluasi (%)
Praktikum Lab (closed book) Sub-CPMK 1-13 Soal Pemrograman 10x 10
Kuis (closed book) Sub-CPMK 1-13 Soal Pemrograman Kebijakan masing-masing kelas 10
UTS (closed book) Sub-CPMK 1-6 Soal Pemrograman 1x 30
UAS (closed book) Sub-CPMK 1-13 Soal Pemrograman 1x 40
Tugas Proyek Akhir
(boleh menggunakan AI)

*Ada penghargaan untuk 3
kelompok terbaik (lintas kelas)
Sub-CPMK 1-13
Pencarian masalah nyata,
solusi program, penggunaan
repository seperti Github.
1x 15
Total  105 *
* Di SATU UI, maksimal 100 poin.

RUBRIK PENILAIAN LAB
Kurang (40%) Cukup (60%) Baik (80%) Sangat Baik (100%)
Completed less than 60% of test cases
Completed 100% of test cases
"""
        items = parse_brp_components(sample_ddp1_text)
        self.assertEqual(len(items), 5)
        self.assertEqual(sum(i["weight_percentage"] for i in items), 105.0)
        by_name = {i["name"]: i for i in items}
        self.assertIn("Praktikum Lab (closed book)", by_name)
        self.assertEqual(by_name["Praktikum Lab (closed book)"]["category"], "LAB")
        self.assertEqual(by_name["Praktikum Lab (closed book)"]["item_count"], 10)
        self.assertIn("Tugas Proyek Akhir", by_name)
        self.assertEqual(by_name["Tugas Proyek Akhir"]["category"], "PROYEK")
        self.assertEqual(by_name["Tugas Proyek Akhir"]["weight_percentage"], 15.0)
        for item in items:
            self.assertNotIn("Kurang", item["name"])
            self.assertNotIn("Completed", item["name"])

    def test_parse_syllabus_bullets_and_item_counts(self):
        from brp.services.parser import parse_brp_components

        matdis_text = """
Kriteria Penilaian:
▪ Pre-class Quiz (12 terbaik): 12%
▪ Post-class Quiz (7 terbaik):  28%
▪ UTS: 30%
▪ UAS: 30%

Aturan Kelas:
▪ Kehadiran minimal 75%
"""
        items = parse_brp_components(matdis_text)
        self.assertEqual(len(items), 4)
        self.assertEqual(items[0]["item_count"], 12)
        self.assertEqual(items[1]["item_count"], 7)
        self.assertEqual(sum(i["weight_percentage"] for i in items), 100.0)

        psd_text = """
Sistem Penilaian:
• Tugas Mandiri (8)  : 15%
• Lab (8)   : 15%
• UTS    : 30%
• UAS    : 35%
• Quiz    :   5%
"""
        psd_items = parse_brp_components(psd_text)
        self.assertEqual(len(psd_items), 5)
        self.assertEqual(psd_items[0]["item_count"], 8)
        self.assertEqual(psd_items[1]["item_count"], 8)

    def test_parse_freeform_pasted_text(self):
        from brp.services.parser import parse_brp_components

        pasted = "Tugas Pemrograman (TP 1-4): 24%, UTS: 30%\nLab 10x - 16%\nUAS 30%\nTotal: 100%"
        items = parse_brp_components(pasted)
        self.assertEqual(len(items), 4)
        self.assertEqual(items[0]["item_count"], 4)
        self.assertEqual(items[2]["item_count"], 10)
        self.assertEqual(sum(i["weight_percentage"] for i in items), 100.0)

    def test_bonus_weight_up_to_115_allowed_and_over_115_rejected(self):
        from django.core.exceptions import ValidationError

        GradingComponent.objects.create(course=self.course, name="UTS", category="UTS", weight_percentage=40.0)
        GradingComponent.objects.create(course=self.course, name="UAS", category="UAS", weight_percentage=50.0)
        bonus_comp = GradingComponent(course=self.course, name="Proyek Bonus", category="PROYEK", weight_percentage=15.0)
        bonus_comp.full_clean()
        bonus_comp.save()

        self.assertEqual(self.course.total_weight, 105.0)
        self.assertTrue(self.course.has_bonus_weight)
        self.assertFalse(self.course.is_weight_valid)

        over_comp = GradingComponent(course=self.course, name="Ekstra", category="KUIS", weight_percentage=15.0)
        with self.assertRaises(ValidationError):
            over_comp.full_clean()

    def test_parse_upload_preview_confirm_replace_and_remap_tasks(self):
        from datetime import timedelta
        from decimal import Decimal
        from django.utils import timezone
        from tasks.models import Task

        # Buat komponen lama + tugas belum terpetakan
        GradingComponent.objects.create(course=self.course, name="Lama", category="TP", weight_percentage=100.0)
        unmapped_task = Task.objects.create(
            user=self.user,
            course=self.course,
            title="Praktikum Lab 3 DDP 1",
            category="LAB",
            deadline=timezone.now() + timedelta(days=3),
            weight_percentage=Decimal("0.00"),
        )

        raw_brp = (
            "KRITERIA PENILAIAN\n"
            "Bentuk Evaluasi Sub-CPMK Instrumen Frekuensi Bobot Evaluasi (%)\n"
            "Praktikum Lab (closed book) Sub-CPMK 1-13 Soal Pemrograman 10x 10\n"
            "Kuis (closed book) Sub-CPMK 1-13 Soal Pemrograman 4x 10\n"
            "UTS (closed book) Sub-CPMK 1-6 Soal Pemrograman 1x 30\n"
            "UAS (closed book) Sub-CPMK 1-13 Soal Pemrograman 1x 40\n"
            "Tugas Proyek Akhir\n1x 15\n"
            "Total 105 *\n"
        )
        resp_parse = self.client.post(
            reverse("brp:parse_upload", kwargs={"course_id": self.course.id}),
            {"raw_text": raw_brp},
        )
        self.assertEqual(resp_parse.status_code, 302)
        self.assertIn("brp_parse_preview", self.client.session)

        # Dashboard menampilkan pratinjau tanpa langsung mengubah DB
        dash = self.client.get(reverse("brp:dashboard"))
        self.assertContains(dash, "Pratinjau Hasil Auto-Extract BRP")
        self.assertEqual(self.course.components.count(), 1)

        # Konfirmasi simpan mode replace (105% DDP1)
        confirm_payload = {
            "save_mode": "replace",
            "row_index": ["0", "1", "2", "3", "4"],
            "selected": ["0", "1", "2", "3", "4"],
            "name_0": "Praktikum Lab (closed book)",
            "category_0": "LAB",
            "weight_0": "10",
            "item_count_0": "10",
            "name_1": "Kuis (closed book)",
            "category_1": "KUIS",
            "weight_1": "10",
            "item_count_1": "4",
            "name_2": "UTS (closed book)",
            "category_2": "UTS",
            "weight_2": "30",
            "item_count_2": "1",
            "name_3": "UAS (closed book)",
            "category_3": "UAS",
            "weight_3": "40",
            "item_count_3": "1",
            "name_4": "Tugas Proyek Akhir",
            "category_4": "PROYEK",
            "weight_4": "15",
            "item_count_4": "1",
        }
        resp_confirm = self.client.post(
            reverse("brp:confirm_parse", kwargs={"course_id": self.course.id}),
            confirm_payload,
        )
        self.assertEqual(resp_confirm.status_code, 302)
        self.assertNotIn("brp_parse_preview", self.client.session)
        self.assertEqual(self.course.components.count(), 5)
        self.assertEqual(self.course.total_weight, 105.0)

        # Tugas lama yang belum terpetakan otomatis terhubung ke Praktikum Lab (1.0%)
        unmapped_task.refresh_from_db()
        self.assertIsNotNone(unmapped_task.component)
        self.assertEqual(unmapped_task.component.category, "LAB")
        self.assertEqual(unmapped_task.weight_percentage, Decimal("1.00"))

    def test_confirm_parse_rejects_over_115_and_cancel_clears_preview(self):
        self.client.post(
            reverse("brp:parse_upload", kwargs={"course_id": self.course.id}),
            {"raw_text": "UTS: 60%\nUAS: 60%"},
        )
        resp_err = self.client.post(
            reverse("brp:confirm_parse", kwargs={"course_id": self.course.id}),
            {
                "save_mode": "replace",
                "row_index": ["0", "1"],
                "selected": ["0", "1"],
                "name_0": "UTS",
                "category_0": "UTS",
                "weight_0": "60",
                "item_count_0": "1",
                "name_1": "UAS",
                "category_1": "UAS",
                "weight_1": "60",
                "item_count_1": "1",
            },
        )
        self.assertEqual(resp_err.status_code, 302)
        self.assertEqual(self.course.components.count(), 0)
        self.assertIn("brp_parse_preview", self.client.session)

        resp_cancel = self.client.post(reverse("brp:cancel_parse"))
        self.assertEqual(resp_cancel.status_code, 302)
        self.assertNotIn("brp_parse_preview", self.client.session)

    def test_matcher_precision_and_preset_categories(self):
        apply_builtin_preset(self.user, "fasilkom_sem1.json")
        ddp = Course.objects.get(user=self.user, code="CSGE601020")
        matdis = Course.objects.get(user=self.user, code="CSGE601010")
        kalk = Course.objects.get(user=self.user, code="CSGE601012")
        psd = Course.objects.get(user=self.user, code="CSCM601150")

        # Pastikan tidak ada kategori TUGAS yang terkonversi jadi LAINNYA
        for course in (ddp, matdis, kalk, psd):
            for comp in course.components.all():
                self.assertNotEqual(comp.category, "LAINNYA")

        # DDP1: Tugas Proyek Akhir -> PROYEK (15%)
        comp, weight = match_task_to_brp(ddp, "Tugas Proyek Akhir Kelompok")
        self.assertEqual(comp.category, "PROYEK")
        self.assertEqual(weight, 15.0)

        # Matdis 1: Pre-class vs Post-class Quiz
        pre_comp, _ = match_task_to_brp(matdis, "Pre-class Quiz 4 Logika")
        post_comp, _ = match_task_to_brp(matdis, "Post-class Quiz 2 Induksi")
        self.assertIn("Pre-class", pre_comp.name)
        self.assertIn("Post-class", post_comp.name)

        # Kalkulus 1: TI vs TK abbreviation
        ti_comp, _ = match_task_to_brp(kalk, "TI 2: Turunan & Aplikasi")
        tk_comp, _ = match_task_to_brp(kalk, "TK 1: Aplikasi Turunan")
        self.assertEqual(ti_comp.name, "Tugas Individu")
        self.assertEqual(tk_comp.name, "Tugas Kelompok")

        # False positive substring guard: "Setup" tidak boleh cocok ke "TP"
        none_comp, none_weight = match_task_to_brp(psd, "Setup Lingkungan Kerja")
        self.assertIsNone(none_comp)
        self.assertEqual(none_weight, 0.0)

        # Category fallback saat judul umum
        quiz_comp, _ = match_task_to_brp(psd, "Evaluasi Bab 3", task_category="QUIZ")
        self.assertEqual(quiz_comp.category, "KUIS")