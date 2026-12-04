import json
from pathlib import Path
from django.conf import settings
from django.db import transaction
from brp.models import Course, GradingComponent, MAX_TOTAL_WEIGHT
from brp.services.matcher import remap_unmapped_tasks_for_course


VALID_CATEGORIES = {choice[0] for choice in GradingComponent.CATEGORY_CHOICES}
LEGACY_CATEGORY_ALIASES = {"TUGAS": "TP"}


def export_courses_to_json(user) -> str:
    """Mengekspor seluruh mata kuliah dan komponen BRP milik user ke format string JSON."""
    courses = Course.objects.filter(user=user).prefetch_related("components")
    payload = {
        "schema_version": "1.0",
        "courses": [
            {
                "code": course.code,
                "name": course.name,
                "sks": course.sks,
                "semester": course.semester,
                "components": [
                    {
                        "name": comp.name,
                        "category": comp.category,
                        "weight_percentage": comp.weight_percentage,
                        "item_count": comp.item_count,
                    }
                    for comp in course.components.all()
                ],
            }
            for course in courses
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False)


def import_courses_from_json(user, raw_json: str) -> dict:
    """Memvalidasi dan mengimpor konfigurasi mata kuliah & BRP dari string JSON."""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as e:
        raise ValueError(f"Format file JSON tidak valid: {e}")

    if not isinstance(data, dict) or "courses" not in data or not isinstance(data["courses"], list):
        raise ValueError("Struktur JSON harus memiliki key 'courses' berupa list.")

    if not data["courses"]:
        raise ValueError("Daftar mata kuliah di dalam JSON kosong.")

    validated_courses = []
    for idx, c_data in enumerate(data["courses"], start=1):
        if not isinstance(c_data, dict):
            raise ValueError(f"Data mata kuliah ke-{idx} tidak valid.")

        code = str(c_data.get("code", "")).strip().upper()
        name = str(c_data.get("name", "")).strip()
        if not code or not name:
            raise ValueError(f"Mata kuliah ke-{idx} wajib memiliki 'code' dan 'name'.")

        try:
            sks = int(c_data.get("sks", 3))
        except (TypeError, ValueError):
            raise ValueError(f"Nilai SKS pada {code} harus berupa angka.")

        semester = str(c_data.get("semester", "Gasal 2026/2027")).strip() or "Gasal 2026/2027"
        raw_comps = c_data.get("components", [])
        if not isinstance(raw_comps, list):
            raise ValueError(f"Field 'components' pada {code} harus berupa list.")

        total_weight = 0.0
        validated_comps = []
        for comp in raw_comps:
            comp_name = str(comp.get("name", "")).strip()
            raw_cat = str(comp.get("category", "LAINNYA")).strip().upper()
            category = LEGACY_CATEGORY_ALIASES.get(raw_cat, raw_cat)
            if category not in VALID_CATEGORIES:
                category = "LAINNYA"

            try:
                weight = float(comp.get("weight_percentage", 0))
                item_count = max(1, int(comp.get("item_count", 1)))
            except (TypeError, ValueError):
                raise ValueError(f"Bobot atau jumlah item pada komponen '{comp_name}' ({code}) tidak valid.")

            if not comp_name or weight <= 0 or weight > 100:
                raise ValueError(f"Komponen '{comp_name}' ({code}) memiliki bobot di luar rentang 1-100%.")

            total_weight += weight
            validated_comps.append({
                "name": comp_name,
                "category": category,
                "weight_percentage": weight,
                "item_count": item_count,
            })

        if total_weight > MAX_TOTAL_WEIGHT + 0.01:
            raise ValueError(
                f"Total bobot untuk {code} melebihi batas maksimal {int(MAX_TOTAL_WEIGHT)}% ({total_weight:.1f}%)."
            )

        validated_courses.append({
            "code": code,
            "name": name,
            "sks": sks,
            "semester": semester,
            "components": validated_comps,
        })

    created_count = 0
    updated_count = 0
    remapped_count = 0
    with transaction.atomic():
        for c in validated_courses:
            course, created = Course.objects.update_or_create(
                user=user,
                code=c["code"],
                defaults={
                    "name": c["name"],
                    "sks": c["sks"],
                    "semester": c["semester"],
                },
            )
            if created:
                created_count += 1
            else:
                updated_count += 1

            course.components.all().delete()
            GradingComponent.objects.bulk_create([
                GradingComponent(
                    course=course,
                    name=comp["name"],
                    category=comp["category"],
                    weight_percentage=comp["weight_percentage"],
                    item_count=comp["item_count"],
                )
                for comp in c["components"]
            ])
            remapped_count += remap_unmapped_tasks_for_course(course)

    return {"created": created_count, "updated": updated_count, "remapped": remapped_count}


def apply_builtin_preset(user, preset_filename: str = "fasilkom_sem1.json") -> dict:
    """Memuat file preset JSON bawaan dari folder brp/fixtures/."""
    preset_path = Path(settings.BASE_DIR) / "brp" / "fixtures" / preset_filename
    if not preset_path.exists():
        raise FileNotFoundError(f"File preset '{preset_filename}' tidak ditemukan.")
    raw_json = preset_path.read_text(encoding="utf-8")
    return import_courses_from_json(user, raw_json)