import re
from typing import Dict, List, Optional
from pypdf import PdfReader
from brp.services.matcher import detect_category_from_title


_SECTION_START_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s*)?"
    r"(?:kriteria\s+penilaian|komponen\s+penilaian|sistem\s+penilaian|"
    r"bobot\s+penilaian|komponen\s+evaluasi|evaluasi\s+penilaian|"
    r"grading\s+components?|assessment\s+criteria)\b",
    re.IGNORECASE,
)

_TABLE_HEADER_RE = re.compile(
    r"(?:bentuk\s+evaluasi|komponen\s+(?:penilaian|evaluasi)|jenis\s+evaluasi)"
    r".*(?:bobot|persentase|%)",
    re.IGNORECASE,
)

_SECTION_STOP_RE = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s*)?"
    r"(?:konversi\s+nilai|rubrik\s+penilaian|aturan\s+kelas|rencana\s+pembelajaran|"
    r"course\s+outline|pemetaan\s+kuis|daftar\s+referensi|referensi\b|"
    r"kebijakan\s+akademik|plagiarisme|skala\s+penilaian|page\s+\d+\s*$)",
    re.IGNORECASE,
)

_TOTAL_LINE_RE = re.compile(r"^(?:total|jumlah)\b", re.IGNORECASE)

_NOISE_NAME_RE = re.compile(
    r"\b(?:total|jumlah|kurang|cukup|sangat\s+baik|baik|completed|indikator|"
    r"rubrik|kehadiran|presensi|minimal|at\s+least|least|passing|syarat|"
    r"interval|konversi|skala|http|https|rubric|di\s+satu\s+ui|page\s+\d+)\b",
    re.IGNORECASE,
)

_LEADING_BULLET_RE = re.compile(r"^[\s\-\*\•\●\▪\▫\◦\–\—\·\>\+]+|^\d+[\.\)]\s+")
_PERCENT_ITEM_RE = re.compile(
    r"([A-Za-z0-9\s\(\)\-\/&,\.]{2,80}?)\s*[:\-–—]?\s*(\d{1,3}(?:[.,]\d{1,2})?)\s*%"
)
_TABLE_WEIGHT_END_RE = re.compile(
    r"^(?P<prefix>.*?)(?:\s+(?P<freq>\d{1,2})\s*(?:x|kali))?\s+(?P<weight>\d{1,3}(?:[.,]\d{1,2})?)\s*%?\s*$",
    re.IGNORECASE,
)
_PURE_FREQ_WEIGHT_RE = re.compile(
    r"^(?:(?P<freq>\d{1,2})\s*(?:x|kali)\s+)?(?P<weight>\d{1,3}(?:[.,]\d{1,2})?)\s*%?\s*$",
    re.IGNORECASE,
)


def extract_text_from_pdf(pdf_file) -> str:
    """Membaca seluruh teks dari file PDF yang diunggah."""
    reader = PdfReader(pdf_file)
    pages_text = []
    for page in reader.pages:
        content = page.extract_text()
        if content:
            pages_text.append(content)
    return "\n".join(pages_text)


def _clean_component_name(raw_name: str) -> str:
    name = _LEADING_BULLET_RE.sub("", (raw_name or "").strip())
    name = re.sub(r"\s+", " ", name).strip(" :;-–—•●▪")
    # Rapikan kurung tidak seimbang (mis. "Kurang (" dari potongan rubrik)
    if name.count("(") > name.count(")"):
        name = name.rsplit("(", 1)[0].strip(" :;-–—")
    return name[:100]


def _is_noise_name(name: str) -> bool:
    if len(name) < 2:
        return True
    if not re.search(r"[A-Za-z]{2,}", name):
        return True
    if _NOISE_NAME_RE.search(name):
        return True
    return False


def _detect_item_count(name: str, extra_text: str = "", freq_hint: Optional[str] = None) -> int:
    if freq_hint:
        try:
            val = int(freq_hint)
            if 1 <= val <= 30:
                return val
        except ValueError:
            pass

    combined = f"{name} {extra_text}".strip()

    # 1. Rentang nomor: "TP 1-4", "Lab 1–10", "Lab 0-10"
    range_match = re.search(r"\b[01]\s*[\-–]\s*(\d{1,2})\b", name)
    if range_match:
        val = int(range_match.group(1))
        if 1 <= val <= 30:
            return val

    # 2. Frekuensi eksplisit: "10x", "4 kali"
    freq_match = re.search(r"\b(\d{1,2})\s*(?:x|kali)\b", combined, re.IGNORECASE)
    if freq_match:
        val = int(freq_match.group(1))
        if 1 <= val <= 30:
            return val

    # 3. Jumlah dalam tanda kurung: "(8)", "(12 terbaik)", "(7 terbaik)", "(4 sesi)"
    paren_match = re.search(
        r"\(\s*(\d{1,2})\s*(?:terbaik|best|kali|item|sesi|tugas|kuis|quiz|lab|pertemuan|pekan)?\s*\)",
        name,
        re.IGNORECASE,
    )
    if paren_match:
        val = int(paren_match.group(1))
        if 1 <= val <= 30:
            return val

    return 1


def _extract_table_row_name(prefix_lines: List[str]) -> str:
    """Mengambil nama komponen yang bersih dari 1 atau beberapa baris sel tabel BRP UI."""
    cleaned_lines = []
    for raw in prefix_lines:
        line = raw.strip()
        if not line:
            continue
        # Hentikan sebelum catatan kaki atau kolom Sub-CPMK / Instrumen pada baris lanjutan
        if line.startswith("*"):
            continue
        if re.match(r"^Sub[\s-]*CPMK\b", line, re.IGNORECASE):
            break
        cleaned_lines.append(line)

    if not cleaned_lines:
        return ""

    first_line = cleaned_lines[0]
    # Potong bagian kolom Sub-CPMK / CPMK / Instrumen jika berada pada baris yang sama
    sub_match = re.search(r"\b(?:Sub[\s-]*CPMK|CPMK)\b", first_line, re.IGNORECASE)
    if sub_match:
        first_line = first_line[: sub_match.start()].strip()

    # Hapus teks kebijakan/instrumen umum yang tersisa di ujung baris
    first_line = re.sub(
        r"\b(?:Soal\s+Pemrograman|Kebijakan\s+masing[\s-]*masing\s+kelas|"
        r"Ujian\s+Tertulis|Tes\s+Tertulis|Rubrik\s+Penilaian)\b.*$",
        "",
        first_line,
        flags=re.IGNORECASE,
    ).strip()

    return _clean_component_name(first_line)


def _parse_ui_table_lines(section_lines: List[str]) -> List[Dict]:
    """Mem-parsing tabel KRITERIA PENILAIAN resmi UI (kolom bobot angka tanpa tanda %)."""
    results: List[Dict] = []
    seen_names: set[str] = set()
    buffer: List[str] = []
    in_table_body = False

    for raw_line in section_lines:
        line = raw_line.strip()
        if not line:
            continue
        if _TABLE_HEADER_RE.search(line):
            in_table_body = True
            buffer = []
            continue
        if not in_table_body:
            continue
        if _TOTAL_LINE_RE.match(line) or _SECTION_STOP_RE.match(line):
            break
        if re.fullmatch(r"\d{1,3}", line):
            # Nomor halaman di tengah tabel
            continue

        # Kasus A: baris penutup multi-baris seperti "1x 15" atau "15"
        pure_match = _PURE_FREQ_WEIGHT_RE.match(line)
        if pure_match and buffer:
            weight = float(pure_match.group("weight").replace(",", "."))
            if 0 < weight <= 100:
                name = _extract_table_row_name(buffer)
                if name and not _is_noise_name(name) and name.lower() not in seen_names:
                    item_count = _detect_item_count(
                        name, " ".join(buffer), freq_hint=pure_match.group("freq")
                    )
                    seen_names.add(name.lower())
                    results.append(
                        {
                            "name": name,
                            "category": detect_category_from_title(name),
                            "weight_percentage": weight,
                            "item_count": item_count,
                        }
                    )
                buffer = []
                continue

        # Kasus B: satu baris lengkap seperti "Praktikum Lab (closed book) Sub-CPMK 1-13 ... 10x 10"
        row_match = _TABLE_WEIGHT_END_RE.match(line)
        if row_match and not buffer:
            prefix = row_match.group("prefix").strip()
            weight = float(row_match.group("weight").replace(",", "."))
            has_eval_context = bool(
                re.search(r"\b(?:Sub[\s-]*CPMK|CPMK)\b", prefix, re.IGNORECASE)
                or row_match.group("freq")
                or detect_category_from_title(prefix) != "LAINNYA"
            )
            if has_eval_context and 0 < weight <= 100:
                name = _extract_table_row_name([prefix])
                if name and not _is_noise_name(name) and name.lower() not in seen_names:
                    item_count = _detect_item_count(
                        name, prefix, freq_hint=row_match.group("freq")
                    )
                    seen_names.add(name.lower())
                    results.append(
                        {
                            "name": name,
                            "category": detect_category_from_title(name),
                            "weight_percentage": weight,
                            "item_count": item_count,
                        }
                    )
                    continue

        # Kasus C: baris awal/tengah dari entri multi-baris (mis. Tugas Proyek Akhir)
        buffer.append(line)

    return results


def _parse_percent_lines(lines: List[str]) -> List[Dict]:
    """Mem-parsing baris berpola 'Nama Komponen: 25%' atau bullet silabus Fasilkom."""
    results: List[Dict] = []
    seen_names: set[str] = set()

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if _TOTAL_LINE_RE.match(line):
            continue

        # Pecah daftar dipisahkan koma dalam satu baris (mis. "TP: 24%, UTS: 30%")
        segments = re.split(r",\s*(?=[A-Za-z•●▪\-\*])", line) if line.count("%") > 1 else [line]
        for seg in segments:
            seg = seg.strip()
            if not seg or "%" not in seg:
                continue
            # Bersihkan bullet Unicode di depan segmen agar regex menangkap nama penuh
            seg_clean = _LEADING_BULLET_RE.sub("", seg).strip()
            matches = _PERCENT_ITEM_RE.findall(seg_clean)
            for raw_name, raw_weight in matches:
                clean_name = _clean_component_name(raw_name)
                if _is_noise_name(clean_name) or clean_name.lower() in seen_names:
                    continue

                weight = float(raw_weight.replace(",", "."))
                if not (0 < weight <= 100):
                    continue

                item_count = _detect_item_count(clean_name)
                category = detect_category_from_title(clean_name)
                seen_names.add(clean_name.lower())

                results.append(
                    {
                        "name": clean_name,
                        "category": category,
                        "weight_percentage": weight,
                        "item_count": item_count,
                    }
                )

    return results


def _extract_grading_sections(lines: List[str]) -> List[List[str]]:
    """Menemukan blok teks khusus bagian Kriteria/Komponen/Sistem Penilaian."""
    sections: List[List[str]] = []
    n = len(lines)
    i = 0
    while i < n:
        stripped = lines[i].strip()
        if _SECTION_START_RE.match(stripped) or _TABLE_HEADER_RE.search(stripped):
            block: List[str] = []
            j = i
            while j < n and len(block) < 80:
                cur = lines[j].strip()
                if j > i and _SECTION_STOP_RE.match(cur):
                    break
                block.append(lines[j])
                if j > i and _TOTAL_LINE_RE.match(cur):
                    break
                j += 1
            sections.append(block)
            i = j + 1
        else:
            i += 1
    return sections


def parse_brp_components(raw_text: str) -> List[Dict]:
    """
    Mengekstrak nama komponen, kategori, bobot persentase, dan jumlah item dari teks/PDF BRP.
    Mendukung:
    1. Tabel resmi BRP UI (KRITERIA PENILAIAN dengan kolom Bobot Evaluasi (%) tanpa simbol % per baris)
    2. Daftar silabus ber-bullet (●, ▪, •, -) pada bagian Komponen/Kriteria/Sistem Penilaian
    3. Teks bebas yang ditempel manual (mis. 'Tugas Pemrograman (TP 1-4): 24%, UTS: 30%')
    """
    if not raw_text or not raw_text.strip():
        return []

    lines = raw_text.splitlines()

    # 1. Prioritaskan bagian Kriteria/Komponen/Sistem Penilaian agar bebas noise rubrik/CPMK
    sections = _extract_grading_sections(lines)
    for section in sections:
        has_table_header = any(_TABLE_HEADER_RE.search(ln.strip()) for ln in section)
        if has_table_header:
            table_items = _parse_ui_table_lines(section)
            if table_items:
                return table_items

        pct_items = _parse_percent_lines(section)
        if len(pct_items) >= 2:
            return pct_items

    # 2. Fallback teks bebas (tempel manual tanpa judul bagian)
    return _parse_percent_lines(lines)