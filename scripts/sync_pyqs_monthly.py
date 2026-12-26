#!/usr/bin/env python3
"""Monthly automated sync for real University PYQs (zero Render cost).

Scans the public Saumy1905/PYQFort GitHub tree once a month, keeps papers from
2024 through the current calendar year (auto-advancing 2024-2026 -> 2024-2027+),
cleans noisy filenames into readable subject names, updates pyqs_catalog.json,
and refreshes year_window / last_synced_at for the frontend.
"""
import datetime
import hashlib
import json
import os
import re
import urllib.parse
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CAT_PATH = os.path.join(REPO_ROOT, "okay-dev-vanilla", "Assets", "pyqs", "pyqs_catalog.json")

TARGET_MAP = {
    "Data_Dump/JNTU Hyderabad/": ("jntuh", "Jawaharlal Nehru Technological University Hyderabad", "JNTUH", "University"),
    "Data_Dump/Malla Reddy University/": ("jntuh", "Jawaharlal Nehru Technological University Hyderabad", "JNTUH", "University"),
    "Data_Dump/PAR-DATA-Anna-University/": ("annauniv", "Anna University", "Anna University", "University"),
    "Data_Dump/PAR-DATA-Chennai-Institute-of-Technology-Kanchipuram-TN/": ("annauniv", "Anna University", "Anna University", "University"),
    "Data_Dump/AKTU/": ("aktu", "Dr. A.P.J. Abdul Kalam Technical University", "AKTU (UPTU)", "University"),
    "Data_Dump/SPPU/": ("sppu", "Savitribai Phule Pune University", "SPPU (Pune Univ)", "University"),
    "Data_Dump/MAKAUT/": ("makaut", "Maulana Abul Kalam Azad University of Technology", "MAKAUT (WBUT)", "University"),
    "Data_Dump/MAKAUT_BCA/": ("makaut", "Maulana Abul Kalam Azad University of Technology", "MAKAUT (WBUT)", "University"),
    "Data_Dump/RGPV University/": ("rgpv", "Rajiv Gandhi Proudyogiki Vishwavidyalaya", "RGPV Bhopal", "University"),
    "Data_Dump/UTTRAKHAND TECHNICAL UNIVERSITY/": ("utu", "Veer Madho Singh Bhandari Uttarakhand Technical University", "UTU (VMSBUTU)", "University"),
    "Data_Dump/UTU MTECH CSE/": ("utu", "Veer Madho Singh Bhandari Uttarakhand Technical University", "UTU (VMSBUTU)", "University"),
    "Data_Dump/amity-university-noida/": ("amity", "Amity University", "Amity Noida", "University"),
    "Data_Dump/LPU/": ("lpu", "Lovely Professional University", "LPU", "University"),
    "Data_Dump/SRM UNIVERSITY/": ("srm-ncr", "SRM University Delhi-NCR", "SRM NCR", "University"),
    "Data_Dump/IIT Delhi/": ("iitd", "Indian Institute of Technology Delhi", "IIT Delhi", "IIT"),
    "Data_Dump/IIT_Bombay/": ("iitb", "Indian Institute of Technology Bombay", "IIT Bombay", "IIT"),
    "Data_Dump/IIT_Kanpur/": ("iitk", "Indian Institute of Technology Kanpur", "IIT Kanpur", "IIT"),
    "Data_Dump/MANIT_Bhopal/": ("manit", "MANIT Bhopal", "NIT Bhopal", "NIT"),
    "Data_Dump/NIT_SIKKIM/": ("nitsikkim", "NIT Sikkim", "NIT Sikkim", "NIT"),
}

NOISE_PATTERNS = [
    r"\bquestion\s*papers?\b", r"\bpyq\b", r"\bpattern\s*\d{4}?\b", r"\br20\d{2}\b",
    r"\bb\.?\s*tech\b", r"\bm\.?\s*tech\b", r"\bb\.?\s*e\.?\b", r"\bm\.?\s*e\.?\b",
    r"\bbca\b", r"\bmca\b", r"\bsemester\s*[1-8]\b", r"\bsem(?:ester)?[-\s]*[1-8](?:st|nd|rd|th)?\b",
    r"\b(?:first|second|third|fourth)\s*year\b", r"\b(?:end|mid|in)[-\s]*sem(?:ester)?\b",
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b",
    r"\b20\d{2}\b", r"\bpdf\b", r"\bset\s*[a-z0-9]\b",
]


def infer_sem(path: str) -> int:
    m = re.search(r"(?:sem(?:ester)?[-_\s]*)([1-8])", path, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"\b([1-8])(?:st|nd|rd|th)?\s*sem\b", path, re.I)
    if m:
        return int(m.group(1))
    if re.search(r"2nd\s*year|second\s*year", path, re.I):
        return 3
    if re.search(r"3rd\s*year|third\s*year", path, re.I):
        return 5
    if re.search(r"4th\s*year|fourth\s*year", path, re.I):
        return 7
    return 1


def clean_title_from_path(path: str, code: str) -> str:
    base = re.sub(r"\.pdf$", "", path.rsplit("/", 1)[-1], flags=re.I)
    base = re.sub(r"[-_]+", " ", base)
    if code and not code.startswith("SEM"):
        base = re.sub(rf"\b{re.escape(code).replace(r'\-', r'[-\s]*')}\b", " ", base, flags=re.I)
    for pat in NOISE_PATTERNS:
        base = re.sub(pat, " ", base, flags=re.I)
    base = re.sub(r"\s+", " ", base).strip(" .,-_()[]")
    if len(base) < 4:
        parts = [urllib.parse.unquote(x) for x in path.split("/") if x]
        for seg in reversed(parts[:-1]):
            if re.match(r"^(?:pyq|pyqs|question\s*papers?|sem(?:ester)?\s*\d+|r\d{4}|\d+)$", seg.strip(), re.I):
                continue
            cleaned = re.sub(r"\bquestion\s*papers?\b", "", seg, flags=re.I)
            cleaned = re.sub(r"[-_]+", " ", cleaned).strip(" .,-_")
            if len(cleaned) >= 4:
                base = cleaned
                break
    return (base[:72] or "Question Paper").strip()


def main() -> None:
    now = datetime.datetime.now(datetime.timezone.utc)
    min_year = 2024
    max_year = max(2026, now.year)

    with open(CAT_PATH, "r", encoding="utf-8") as f:
        cat = json.load(f)

    existing_urls = {p.get("pdf_url", "") for p in cat.get("papers", [])}

    req = urllib.request.Request(
        "https://api.github.com/repos/Saumy1905/PYQFort/git/trees/main?recursive=1",
        headers={"User-Agent": "DevengersMonthlyPYQSync/1.0"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        tree = json.loads(resp.read().decode("utf-8")).get("tree", [])

    added = 0
    for node in tree:
        if node.get("type") != "blob":
            continue
        path = node.get("path", "")
        if not path.lower().endswith(".pdf"):
            continue
        matched_prefix = next((pref for pref in TARGET_MAP if path.startswith(pref)), None)
        if not matched_prefix:
            continue
        yr_m = re.search(r"(?<!\d)(202[4-9]|203\d)(?!\d)", path)
        if not yr_m:
            continue
        yr_int = int(yr_m.group(1))
        if yr_int < min_year or yr_int > max_year + 1:
            continue
        max_year = max(max_year, yr_int)

        raw_url = "https://raw.githubusercontent.com/Saumy1905/PYQFort/main/" + urllib.parse.quote(path, safe="/")
        if raw_url in existing_urls:
            continue

        uid, uname, ushort, ucat = TARGET_MAP[matched_prefix]
        sem = infer_sem(path)
        year = (sem + 1) // 2
        code_m = re.search(r"\b([A-Z]{2,5}[-\s]?\d{3,4}[A-Z]?)\b", path)
        code = code_m.group(1).replace(" ", "-") if code_m else f"SEM{sem}"
        title = clean_title_from_path(path, code)
        pid = f"{uid}_{yr_int}_{hashlib.md5(path.encode()).hexdigest()[:10]}"

        cat["papers"].append({
            "id": pid,
            "university_id": uid,
            "university_name": uname,
            "university_short": ushort,
            "institute_category": ucat,
            "branch": "CSE / Engineering",
            "year": year,
            "semester": sem,
            "semester_name": f"Semester {sem}",
            "subject_code": code,
            "subject_title": title,
            "credits": "Official PYQ",
            "exam_year": str(yr_int),
            "paper_type": "Mid-Sem" if "mid" in path.lower() else "End-Sem",
            "total_marks": 100,
            "duration_hours": 3,
            "pdf_url": raw_url,
            "download_filename": re.sub(r"[^A-Za-z0-9._-]+", "_", f"{ushort}_{code}_{yr_int}.pdf"),
            "source": "real-pyqfort-github",
            "units": [f"Semester: {sem}", f"Exam: {yr_int}", "Archive: Verified External PYQ"],
        })
        existing_urls.add(raw_url)
        added += 1

    # Recalculate paper_count per university
    counts = {}
    for p in cat.get("papers", []):
        uid_p = p.get("university_id")
        if uid_p:
            counts[uid_p] = counts.get(uid_p, 0) + 1
    for u in cat.get("universities", []):
        u["paper_count"] = counts.get(u.get("id"), 0)

    cat["year_window"] = f"{min_year}-{max_year}"
    cat["last_synced_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")

    with open(CAT_PATH, "w", encoding="utf-8") as f:
        json.dump(cat, f, ensure_ascii=False, separators=(",", ":"))

    print(f"Sync complete: added={added}, year_window={cat['year_window']}, total={len(cat['papers'])}")


if __name__ == "__main__":
    main()
