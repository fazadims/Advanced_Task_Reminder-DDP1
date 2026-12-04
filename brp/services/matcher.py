from decimal import Decimal
import re
from typing import Dict, List, Optional, Tuple
from brp.models import Course, GradingComponent


KEYWORD_CATEGORY_MAP = [
    (
        "PROYEK",
        [
            r"\bproyek\b",
            r"\bproject\b",
            r"\bfinal\s*project\b",
            r"\btubes\b",
            r"\btugas\s*besar\b",
        ],
    ),
    ("UTS", [r"\buts\b", r"\bmidterm\b", r"\bujian\s*tengah\b"]),
    ("UAS", [r"\buas\b", r"\bfinal\s*exam\b", r"\bujian\s*akhir\b"]),
    ("LAB", [r"\blab\b", r"\bpraktikum\b", r"\bhands[\s-]*on\b"]),
    (
        "KUIS",
        [
            r"\bkuis\b",
            r"\bquiz\b",
            r"\bpost[\s-]*test\b",
            r"\bpre[\s-]*test\b",
            r"\bpre[\s-]*class\b",
            r"\bpost[\s-]*class\b",
        ],
    ),
    (
        "PARTISIPASI",
        [r"\bpartisipasi\b", r"\bkeaktifan\b", r"\bkehadiran\b", r"\battendance\b"],
    ),
    (
        "TP",
        [
            r"\btp\b",
            r"\btugas\b",
            r"\bassignment\b",
            r"\bpr\b",
            r"\bworksheet\b",
            r"\bti\s*\d+\b",
            r"\btk\s*\d+\b",
            r"\btm\s*\d+\b",
        ],
    ),
]

BRP_TO_TASK_CATEGORY = {
    "TP": "TP",
    "TUGAS": "TP",
    "LAB": "LAB",
    "KUIS": "QUIZ",
    "PROYEK": "PROJECT",
    "UTS": "EXAM",
    "UAS": "EXAM",
    "PARTISIPASI": "OTHER",
    "LAINNYA": "OTHER",
}

TASK_TO_BRP_CATEGORIES = {
    "TP": {"TP", "TUGAS"},
    "LAB": {"LAB"},
    "QUIZ": {"KUIS"},
    "PROJECT": {"PROYEK"},
    "EXAM": {"UTS", "UAS"},
    "READING": {"PARTISIPASI", "TP"},
    "OTHER": set(),
}

_STOPWORDS = {
    "dan",
    "atau",
    "di",
    "ke",
    "dari",
    "yang",
    "untuk",
    "pada",
    "dengan",
    "closed",
    "book",
    "open",
    "terbaik",
    "best",
    "the",
    "of",
    "and",
    "or",
    "in",
    "to",
    "for",
    "mingguan",
    "pekan",
    "soal",
    "boleh",
    "menggunakan",
    "ai",
}

_GENERIC_TOKENS = {"tugas", "quiz", "kuis", "lab", "ujian", "exam", "test"}


def _normalize_category(category: str) -> str:
    cat = (category or "").strip().upper()
    if cat == "TUGAS":
        return "TP"
    return cat or "LAINNYA"


def map_brp_category_to_task_category(brp_category: str) -> str:
    """Memetakan kategori GradingComponent BRP ke Task.CATEGORY_CHOICES."""
    return BRP_TO_TASK_CATEGORY.get(_normalize_category(brp_category), "OTHER")


def _extract_tokens(text: str) -> set[str]:
    normalized = (text or "").lower().strip()
    raw_tokens = re.findall(r"[a-z]+", normalized)
    tokens = {tok for tok in raw_tokens if len(tok) >= 2 and tok not in _STOPWORDS}

    # Ekspansi singkatan umum Fasilkom UI (TP, TI, TK, TM, Tubes, Pre/Post-class)
    if re.search(r"\btp\b", normalized):
        tokens.update({"tugas", "pemrograman"})
    if re.search(r"\bti\s*\d+\b", normalized):
        tokens.update({"tugas", "individu"})
    if re.search(r"\btk\s*\d+\b", normalized):
        tokens.update({"tugas", "kelompok"})
    if re.search(r"\btm\s*\d+\b", normalized):
        tokens.update({"tugas", "mandiri"})
    if re.search(r"\btubes\b", normalized):
        tokens.update({"proyek", "tugas"})
    if re.search(r"\bpre[\s-]*class\b", normalized):
        tokens.update({"pre", "preclass", "quiz"})
    if re.search(r"\bpost[\s-]*class\b", normalized):
        tokens.update({"post", "postclass", "quiz"})
    if re.search(r"\bpraktikum\b", normalized):
        tokens.add("lab")
    if re.search(r"\bkuis\b", normalized):
        tokens.add("quiz")
    if re.search(r"\bquiz\b", normalized):
        tokens.add("kuis")

    return tokens


def detect_category_from_title(task_title: str) -> str:
    """Mendeteksi kategori tugas dari judul menggunakan regex deterministik."""
    normalized = (task_title or "").lower().strip()
    for category, patterns in KEYWORD_CATEGORY_MAP:
        for pattern in patterns:
            if re.search(pattern, normalized):
                return category
    return "LAINNYA"


def match_task_to_brp(
    course: Course, task_title: str, task_category: str = ""
) -> Tuple[Optional[GradingComponent], float]:
    """
    Mencocokkan tugas ke GradingComponent di mata kuliah terkait.
    Mengembalikan tuple: (GradingComponent atau None, estimasi_bobot_persen).
    """
    components = list(course.components.all())
    if not components:
        return None, 0.0

    normalized_title = (task_title or "").lower().strip()
    title_tokens = _extract_tokens(normalized_title)
    detected_cat = detect_category_from_title(task_title)
    fallback_cats = TASK_TO_BRP_CATEGORIES.get((task_category or "").strip().upper(), set())

    best_comp: Optional[GradingComponent] = None
    best_score = 0

    for comp in components:
        comp_cat = _normalize_category(comp.category)
        comp_base_name = re.sub(r"\([^)]*\)", "", comp.name).strip().lower()
        comp_tokens = _extract_tokens(comp.name)

        score = 0

        # 1. Kecocokan frasa nama komponen penuh (di luar tanda kurung)
        if comp_base_name and len(comp_base_name) >= 3:
            if re.search(rf"\b{re.escape(comp_base_name)}\b", normalized_title):
                score += 45

        # 2. Kecocokan token bermakna (batas kata, bebas false-positive substring)
        overlap = title_tokens & comp_tokens
        for tok in overlap:
            if tok in _GENERIC_TOKENS:
                score += 10
            else:
                score += 25

        # 3. Kecocokan kategori terdeteksi dari judul
        if detected_cat != "LAINNYA":
            if comp_cat == detected_cat:
                score += 50
            elif comp_cat != "LAINNYA":
                # Cegah kata generik (mis. "tugas" di "Tugas Proyek Akhir") mengalahkan kategori spesifik
                score -= 20
        elif fallback_cats and comp_cat in fallback_cats:
            # 4. Fallback kategori tugas saat judul belum cukup spesifik
            score += 35

        if score > best_score:
            best_score = score
            best_comp = comp

    if best_comp is not None and best_score > 0:
        return best_comp, best_comp.weight_per_item

    return None, 0.0


def get_task_weight_info(
    course: Course, task_title: str, task_category: str = ""
) -> Dict:
    """
    Helper siap pakai untuk app `tasks` saat membuat/menampilkan tugas.
    Mengembalikan metadata komponen BRP dan bobot per item tugas.
    """
    component, weight = match_task_to_brp(course, task_title, task_category=task_category)
    if component:
        return {
            "matched": True,
            "component_id": component.id,
            "component_name": component.name,
            "category": _normalize_category(component.category),
            "weight_per_item": weight,
            "total_component_weight": component.weight_percentage,
        }
    return {
        "matched": False,
        "component_id": None,
        "component_name": "Tidak Terkategori",
        "category": "LAINNYA",
        "weight_per_item": 0.0,
        "total_component_weight": 0.0,
    }


def remap_unmapped_tasks_for_course(course: Course) -> int:
    """
    Memetakan ulang tugas-tugas pada mata kuliah yang belum terhubung ke komponen BRP
    (component=None dan weight_percentage=0) setelah komponen BRP disimpan/diimpor.
    """
    from tasks.models import Task
    from tasks.services.priority import recalculate_task_priority

    unmapped_tasks = Task.objects.filter(
        course=course,
        component__isnull=True,
        weight_percentage=Decimal("0.00"),
    )
    updated_count = 0
    for task in unmapped_tasks:
        matched_comp, est_weight = match_task_to_brp(
            course, task.title, task_category=task.category
        )
        if matched_comp:
            task.component = matched_comp
            task.weight_percentage = Decimal(str(round(est_weight, 2)))
            recalculate_task_priority(task)
            task.save(
                update_fields=[
                    "component",
                    "weight_percentage",
                    "priority_score",
                    "priority_level",
                    "priority_reason",
                    "updated_at",
                ]
            )
            updated_count += 1
    return updated_count



def score_to_letter_grade(score: float) -> str:
    """Konversi nilai angka (0-100) ke indeks huruf standar UI."""
    if score >= 85:
        return "A"
    if score >= 80:
        return "A-"
    if score >= 75:
        return "B+"
    if score >= 70:
        return "B"
    if score >= 65:
        return "B-"
    if score >= 60:
        return "C+"
    if score >= 55:
        return "C"
    if score >= 40:
        return "D"
    return "E"


def calculate_course_grade(course: Course, graded_tasks: List[Dict]) -> Dict:
    """
    Menghitung akumulasi nilai mata kuliah berdasarkan daftar tugas yang sudah dinilai.
    Parameter `graded_tasks`: list of dict, contoh:
        [{"title": "TP 1", "score": 90.0}, {"title": "Lab 1", "score": 85.0}]
    """
    earned_points = 0.0
    completed_weight = 0.0
    breakdown = []

    for item in graded_tasks:
        title = item.get("title", "")
        raw_score = item.get("score")
        if raw_score is None:
            continue

        score = max(0.0, min(100.0, float(raw_score)))
        component, item_weight = match_task_to_brp(course, title)
        contribution = round((score / 100.0) * item_weight, 2)

        earned_points += contribution
        completed_weight += item_weight
        breakdown.append({
            "title": title,
            "component_name": component.name if component else "Tidak cocok dengan BRP",
            "score": score,
            "weight": item_weight,
            "contribution": contribution,
        })

    earned_points = round(earned_points, 2)
    completed_weight = round(completed_weight, 2)
    current_average = round((earned_points / completed_weight) * 100, 2) if completed_weight > 0 else 0.0

    return {
        "course_code": course.code,
        "course_name": course.name,
        "earned_points": earned_points,
        "completed_weight": completed_weight,
        "remaining_weight": round(max(0.0, 100.0 - completed_weight), 2),
        "current_average": current_average,
        "projected_letter": score_to_letter_grade(current_average if completed_weight > 0 else 0.0),
        "breakdown": breakdown,
    }