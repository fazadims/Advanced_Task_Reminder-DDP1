import os

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from brp.models import Course, GradingComponent, MAX_TOTAL_WEIGHT
from brp.services.json_io import (
    apply_builtin_preset,
    export_courses_to_json,
    import_courses_from_json,
)
from brp.services.matcher import remap_unmapped_tasks_for_course
from brp.services.parser import extract_text_from_pdf, parse_brp_components
from core.models import UserPreference
from core.services.demo_seed import seed_demo_courses_and_brp
from core.services.gcal_sync import is_gcal_demo_mode, is_gcal_oauth_configured
from core.services.scele_sync import fetch_ics_from_url, sync_ics_content_for_user
from tasks.models import Task

VALID_BRP_CATEGORIES = {choice[0] for choice in GradingComponent.CATEGORY_CHOICES}
BRP_PREVIEW_SESSION_KEY = "brp_parse_preview"


@login_required
def brp_dashboard(request):
    courses = Course.objects.filter(user=request.user).prefetch_related("components")
    tasks = Task.objects.filter(user=request.user).select_related("course", "component")
    pref = UserPreference.objects.filter(user=request.user).first()

    raw_preview = request.session.get(BRP_PREVIEW_SESSION_KEY)
    brp_preview = None
    if isinstance(raw_preview, dict) and raw_preview.get("course_id"):
        preview_course = Course.objects.filter(
            id=raw_preview["course_id"], user=request.user
        ).prefetch_related("components").first()
        if preview_course is not None:
            items = raw_preview.get("items") or []
            total_weight = round(sum(float(it.get("weight_percentage", 0)) for it in items), 2)
            brp_preview = {
                "course": preview_course,
                "source_name": raw_preview.get("source_name", "BRP"),
                "items": items,
                "total_weight": total_weight,
                "has_existing_components": preview_course.components.exists(),
                "existing_total_weight": preview_course.total_weight,
                "default_save_mode": raw_preview.get(
                    "save_mode",
                    "replace" if preview_course.components.exists() else "append",
                ),
            }
        else:
            request.session.pop(BRP_PREVIEW_SESSION_KEY, None)

    gcal_redirect_uri = (
        os.environ.get("GOOGLE_REDIRECT_URI", "").strip()
        or request.build_absolute_uri(reverse("core:gcal_callback"))
    )

    requested_tab = request.GET.get("tab", "courses").strip().lower()
    if requested_tab not in ("courses", "sync", "presets"):
        requested_tab = "courses"
    if brp_preview is not None:
        requested_tab = "courses"

    context = {
        "courses": courses,
        "tasks": tasks,
        "categories": GradingComponent.CATEGORY_CHOICES,
        "max_total_weight": int(MAX_TOTAL_WEIGHT),
        "brp_preview": brp_preview,
        "active_tab": requested_tab,
        "gcal_connected": bool(pref and pref.gcal_credentials_json),
        "gcal_demo_mode": is_gcal_demo_mode(pref),
        "gcal_oauth_configured": is_gcal_oauth_configured(),
        "gcal_last_synced_at": pref.gcal_last_synced_at if pref else None,
        "gcal_redirect_uri": gcal_redirect_uri,
    }
    return render(request, "brp/index.html", context)


@login_required
def add_course(request):
    if request.method == "POST":
        code = request.POST.get("code", "").strip().upper()
        name = request.POST.get("name", "").strip()
        try:
            sks = max(1, min(6, int(request.POST.get("sks", 3) or 3)))
        except (TypeError, ValueError):
            sks = 3
        semester = request.POST.get("semester", "Gasal 2026/2027").strip()

        if not code or not name:
            messages.error(request, "Kode dan nama mata kuliah wajib diisi.")
            return redirect("brp:dashboard")

        course, created = Course.objects.get_or_create(
            user=request.user,
            code=code,
            defaults={"name": name, "sks": sks, "semester": semester},
        )
        if created:
            messages.success(request, f"Mata kuliah {course.name} berhasil ditambahkan.")
        else:
            messages.warning(request, f"Mata kuliah dengan kode {code} sudah ada.")

    return redirect("brp:dashboard")


@login_required
def add_component(request, course_id):
    course = get_object_or_404(Course, id=course_id, user=request.user)
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        category = request.POST.get("category", "TP")
        if category not in VALID_BRP_CATEGORIES:
            category = "LAINNYA"
        try:
            weight = float(request.POST.get("weight_percentage", 0) or 0)
            item_count = max(1, int(request.POST.get("item_count", 1) or 1))
        except (TypeError, ValueError):
            messages.error(request, "Bobot dan jumlah item harus berupa angka valid.")
            return redirect("brp:dashboard")

        if not name or weight <= 0:
            messages.error(request, "Nama komponen wajib diisi dan bobot harus lebih dari 0%.")
            return redirect("brp:dashboard")

        comp = GradingComponent(
            course=course,
            name=name,
            category=category,
            weight_percentage=weight,
            item_count=item_count,
        )
        try:
            comp.full_clean()
            comp.save()
            remapped = remap_unmapped_tasks_for_course(course)
            extra = f" ({remapped} tugas otomatis dipetakan ke BRP.)" if remapped else ""
            messages.success(request, f"Komponen '{name}' ({weight}%) ditambahkan.{extra}")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))

    return redirect("brp:dashboard")


@login_required
def parse_brp_upload(request, course_id):
    """Mengekstrak komponen penilaian dari PDF/teks BRP lalu menampilkan pratinjau yang bisa disunting."""
    course = get_object_or_404(Course, id=course_id, user=request.user)
    if request.method == "POST":
        raw_text = request.POST.get("raw_text", "").strip()
        pdf_file = request.FILES.get("pdf_file")

        extracted_text = ""
        source_name = "Teks BRP"
        if pdf_file:
            source_name = pdf_file.name or "File PDF BRP"
            try:
                extracted_text = extract_text_from_pdf(pdf_file)
            except Exception as e:
                messages.error(request, f"Gagal membaca file PDF: {e}")
                return redirect("brp:dashboard")
        elif raw_text:
            extracted_text = raw_text

        if not extracted_text:
            messages.error(request, "Unggah file PDF BRP atau tempelkan teks komponen penilaian.")
            return redirect("brp:dashboard")

        parsed_items = parse_brp_components(extracted_text)
        if not parsed_items:
            messages.warning(
                request,
                "Tidak ditemukan komponen bobot penilaian pada BRP. Pastikan teks/PDF memuat bagian "
                "'Kriteria/Komponen/Sistem Penilaian' atau pola seperti 'UTS: 30%'.",
            )
            return redirect("brp:dashboard")

        request.session[BRP_PREVIEW_SESSION_KEY] = {
            "course_id": course.id,
            "source_name": source_name,
            "items": parsed_items,
            "save_mode": "replace" if course.components.exists() else "append",
        }
        total_pct = round(sum(it["weight_percentage"] for it in parsed_items), 1)
        messages.info(
            request,
            f"Ditemukan {len(parsed_items)} komponen penilaian dari {source_name} (total {total_pct}%). "
            "Periksa atau sunting pada panel pratinjau di bawah, lalu klik 'Simpan ke BRP'.",
        )

    return redirect("brp:dashboard")


@login_required
def confirm_brp_parse(request, course_id):
    """Menyimpan komponen hasil pratinjau Auto-Extract BRP setelah dikonfirmasi pengguna."""
    course = get_object_or_404(Course, id=course_id, user=request.user)
    if request.method != "POST":
        return redirect("brp:dashboard")

    save_mode = request.POST.get("save_mode", "replace")
    if save_mode not in ("replace", "append"):
        save_mode = "replace"

    row_indices = request.POST.getlist("row_index")
    selected_indices = set(request.POST.getlist("selected"))

    edited_all_items = []
    selected_items = []
    errors = []

    for idx in row_indices:
        name = (request.POST.get(f"name_{idx}") or "").strip()
        category = (request.POST.get(f"category_{idx}") or "LAINNYA").strip().upper()
        if category not in VALID_BRP_CATEGORIES:
            category = "LAINNYA"
        raw_weight = (request.POST.get(f"weight_{idx}") or "").strip().replace(",", ".")
        raw_count = (request.POST.get(f"item_count_{idx}") or "1").strip()

        try:
            weight = round(float(raw_weight), 2)
        except (TypeError, ValueError):
            weight = 0.0
        try:
            item_count = max(1, int(raw_count))
        except (TypeError, ValueError):
            item_count = 1

        row_payload = {
            "name": name,
            "category": category,
            "weight_percentage": weight,
            "item_count": item_count,
        }
        edited_all_items.append(row_payload)

        if idx in selected_indices:
            if not name:
                errors.append("Nama komponen yang dicentang tidak boleh kosong.")
            elif not (0 < weight <= 100):
                errors.append(f"Bobot '{name}' harus berada di antara 0.1% dan 100%.")
            else:
                selected_items.append(row_payload)

    if not selected_items and not errors:
        errors.append("Pilih minimal satu komponen penilaian untuk disimpan.")

    selected_total = round(sum(it["weight_percentage"] for it in selected_items), 2)
    existing_total = 0.0 if save_mode == "replace" else course.total_weight
    projected_total = round(existing_total + selected_total, 2)

    if not errors and projected_total > MAX_TOTAL_WEIGHT + 0.01:
        errors.append(
            f"Total bobot ({projected_total:.1f}%) melebihi batas maksimal {int(MAX_TOTAL_WEIGHT)}% termasuk bonus. "
            "Pilih mode 'Timpa komponen lama' atau sesuaikan angka bobot terlebih dahulu."
        )

    if errors:
        prev = request.session.get(BRP_PREVIEW_SESSION_KEY) or {}
        request.session[BRP_PREVIEW_SESSION_KEY] = {
            "course_id": course.id,
            "source_name": prev.get("source_name", "BRP"),
            "items": edited_all_items or prev.get("items", []),
            "save_mode": save_mode,
        }
        for err in errors:
            messages.error(request, err)
        return redirect("brp:dashboard")

    with transaction.atomic():
        if save_mode == "replace":
            course.components.all().delete()
        for item in selected_items:
            GradingComponent.objects.create(
                course=course,
                name=item["name"][:100],
                category=item["category"],
                weight_percentage=item["weight_percentage"],
                item_count=item["item_count"],
            )
        remapped = remap_unmapped_tasks_for_course(course)

    request.session.pop(BRP_PREVIEW_SESSION_KEY, None)
    remap_note = f" {remapped} tugas lama otomatis dipetakan ke BRP." if remapped else ""
    bonus_note = (
        " (termasuk komponen bonus >100%, nilai akhir di SATU maks 100)"
        if projected_total > 100.01
        else ""
    )
    messages.success(
        request,
        f"Berhasil menyimpan {len(selected_items)} komponen BRP untuk {course.name} "
        f"(total {projected_total:.1f}%{bonus_note}).{remap_note}",
    )
    return redirect("brp:dashboard")


@login_required
def cancel_brp_parse(request):
    if request.method == "POST":
        request.session.pop(BRP_PREVIEW_SESSION_KEY, None)
        messages.info(request, "Pratinjau ekstraksi BRP dibatalkan.")
    return redirect("brp:dashboard")


@login_required
def delete_component(request, comp_id):
    comp = get_object_or_404(GradingComponent, id=comp_id, course__user=request.user)
    if request.method == "POST":
        comp.delete()
        messages.info(request, f"Komponen '{comp.name}' dihapus.")
    return redirect("brp:dashboard")


@login_required
def load_demo_brp(request):
    if request.method == "POST":
        courses = seed_demo_courses_and_brp(request.user)
        remapped = sum(remap_unmapped_tasks_for_course(c) for c in courses)
        extra = f" ({remapped} tugas otomatis dipetakan.)" if remapped else ""
        messages.success(request, f"Data demo mata kuliah Fasilkom & bobot BRP berhasil dimuat!{extra}")
    return redirect("brp:dashboard")


@login_required
def edit_component(request, comp_id):
    comp = get_object_or_404(GradingComponent, id=comp_id, course__user=request.user)
    if request.method == "POST":
        comp.name = request.POST.get("name", comp.name).strip()
        cat = request.POST.get("category", comp.category)
        comp.category = cat if cat in VALID_BRP_CATEGORIES else comp.category
        try:
            comp.weight_percentage = float(
                request.POST.get("weight_percentage", comp.weight_percentage) or 0
            )
            comp.item_count = max(1, int(request.POST.get("item_count", comp.item_count) or 1))
        except (TypeError, ValueError):
            messages.error(request, "Bobot dan jumlah item harus berupa angka valid.")
            return redirect("brp:dashboard")
        try:
            comp.full_clean()
            comp.save()
            messages.success(request, f"Komponen '{comp.name}' berhasil diperbarui.")
        except ValidationError as e:
            messages.error(request, " ".join(e.messages))
    return redirect("brp:dashboard")


@login_required
def delete_course(request, course_id):
    course = get_object_or_404(Course, id=course_id, user=request.user)
    if request.method == "POST":
        course_name = course.name
        preview = request.session.get(BRP_PREVIEW_SESSION_KEY)
        if isinstance(preview, dict) and preview.get("course_id") == course.id:
            request.session.pop(BRP_PREVIEW_SESSION_KEY, None)
        course.delete()
        messages.info(request, f"Mata kuliah '{course_name}' berhasil dihapus.")
    return redirect("brp:dashboard")


@login_required
def export_brp_json(request):
    json_str = export_courses_to_json(request.user)
    response = HttpResponse(json_str, content_type="application/json")
    response["Content-Disposition"] = 'attachment; filename="atr-brp-preset.json"'
    return response


@login_required
def import_brp_json(request):
    if request.method == "POST":
        json_file = request.FILES.get("json_file")
        if not json_file:
            messages.error(request, "Pilih file .json terlebih dahulu.")
            return redirect("brp:dashboard")

        try:
            raw_text = json_file.read().decode("utf-8")
            result = import_courses_from_json(request.user, raw_text)
            remap_note = f", {result['remapped']} tugas dipetakan" if result.get("remapped") else ""
            messages.success(
                request,
                f"Impor JSON berhasil! ({result['created']} matkul baru, {result['updated']} matkul diperbarui{remap_note}).",
            )
        except UnicodeDecodeError:
            messages.error(request, "File harus berformat teks UTF-8 (.json).")
        except ValueError as e:
            messages.error(request, str(e))

    return redirect("brp:dashboard")


@login_required
def load_builtin_preset(request):
    if request.method == "POST":
        try:
            result = apply_builtin_preset(request.user, "fasilkom_sem1.json")
            remap_note = f", {result['remapped']} tugas dipetakan" if result.get("remapped") else ""
            messages.success(
                request,
                f"Preset Fasilkom Semester 1 berhasil diterapkan! "
                f"({result['created']} baru, {result['updated']} diperbarui{remap_note}).",
            )
        except (FileNotFoundError, ValueError) as e:
            messages.error(request, str(e))
    return redirect("brp:dashboard")


@login_required
def sync_scele_ics(request):
    if request.method == "POST":
        ics_url = request.POST.get("ics_url", "").strip()
        ics_file = request.FILES.get("ics_file")

        try:
            source_url = ""
            if ics_file:
                raw_ics = ics_file.read().decode("utf-8", errors="replace")
            elif ics_url:
                raw_ics = fetch_ics_from_url(ics_url)
                source_url = ics_url
            else:
                messages.error(request, "Masukkan URL kalender .ics SCELE atau unggah file .ics.")
                return redirect("brp:dashboard")

            result = sync_ics_content_for_user(request.user, raw_ics, source_url=source_url)
            messages.success(
                request,
                f"Sinkronisasi SCELE selesai! ({result['created']} tugas baru, {result['updated']} diperbarui).",
            )
        except ValueError as e:
            messages.error(request, str(e))

    return redirect("brp:dashboard")