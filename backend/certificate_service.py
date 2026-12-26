"""
Devengers Certificate Management Service.
Handles competition certificate configuration, visual name anchor tags,
Excel/CSV participant roster parsing, real-time participant lookup,
issue reporting, and high-resolution rendering metadata.
Zero external dependencies - powered by Python's standard library and SQLite.
"""

import os
import io
import re
import csv
import json
import uuid
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
import db

def init_certificate_tables():
    """Initializes tables for certificate competitions, participants, and issues."""
    conn = db.get_connection()
    cursor = conn.cursor()

    # Competitions Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS certificates_competitions (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            certificate_type TEXT DEFAULT 'Certificate of Excellence',
            issue_date TEXT,
            description TEXT,
            template_url TEXT NOT NULL,
            template_width INTEGER DEFAULT 1920,
            template_height INTEGER DEFAULT 1080,
            name_x REAL DEFAULT 50.0,
            name_y REAL DEFAULT 50.0,
            name_font TEXT DEFAULT 'Playfair Display',
            name_size INTEGER DEFAULT 58,
            name_color TEXT DEFAULT '#FFD700',
            name_align TEXT DEFAULT 'center',
            name_case TEXT DEFAULT 'capitalize',
            name_weight TEXT DEFAULT 'bold',
            show_cert_id INTEGER DEFAULT 1,
            cert_id_x REAL DEFAULT 82.0,
            cert_id_y REAL DEFAULT 88.0,
            show_date INTEGER DEFAULT 1,
            date_x REAL DEFAULT 34.0,
            date_y REAL DEFAULT 78.0,
            status TEXT DEFAULT 'Published' CHECK(status IN ('Draft', 'Published', 'Archived')),
            created_by TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    # Participants Roster Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS certificate_participants (
            id TEXT PRIMARY KEY,
            competition_id TEXT NOT NULL,
            name TEXT NOT NULL,
            email TEXT COLLATE NOCASE,
            role_or_rank TEXT DEFAULT 'Participant',
            certificate_number TEXT UNIQUE NOT NULL,
            issued_at TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (competition_id) REFERENCES certificates_competitions(id) ON DELETE CASCADE
        )
    """)

    # Indices for blazing fast lookup by name or email
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_cert_comp_email ON certificate_participants(competition_id, email);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_cert_comp_name ON certificate_participants(competition_id, name);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_cert_number ON certificate_participants(certificate_number);")

    # Issue Reporting Table
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS certificate_issues (
            id TEXT PRIMARY KEY,
            competition_id TEXT,
            competition_title TEXT,
            participant_name TEXT,
            participant_email TEXT,
            issue_type TEXT NOT NULL,
            message TEXT,
            status TEXT DEFAULT 'Open',
            created_at TEXT NOT NULL
        )
    """)

    # Safe additive schema migrations for multi-variable template placement (Name, Rank, Organization, Date, Cert ID)
    comp_migrations = [
        ("show_name", "INTEGER DEFAULT 1"),
        ("show_rank", "INTEGER DEFAULT 0"),
        ("rank_x", "REAL DEFAULT 50.0"),
        ("rank_y", "REAL DEFAULT 62.0"),
        ("rank_font", "TEXT DEFAULT 'Montserrat'"),
        ("rank_size", "INTEGER DEFAULT 32"),
        ("rank_color", "TEXT DEFAULT '#CDFF29'"),
        ("rank_align", "TEXT DEFAULT 'center'"),
        ("rank_case", "TEXT DEFAULT 'uppercase'"),
        ("rank_weight", "TEXT DEFAULT 'bold'"),
        ("show_org", "INTEGER DEFAULT 0"),
        ("org_x", "REAL DEFAULT 50.0"),
        ("org_y", "REAL DEFAULT 70.0"),
        ("org_font", "TEXT DEFAULT 'Space Grotesk'"),
        ("org_size", "INTEGER DEFAULT 28"),
        ("org_color", "TEXT DEFAULT '#FFFFFF'"),
        ("org_align", "TEXT DEFAULT 'center'"),
        ("org_case", "TEXT DEFAULT 'none'"),
        ("org_weight", "TEXT DEFAULT '600'"),
        ("date_size", "INTEGER DEFAULT 20"),
        ("date_color", "TEXT DEFAULT '#E0E0E0'"),
        ("cert_id_size", "INTEGER DEFAULT 18"),
        ("cert_id_color", "TEXT DEFAULT '#CDFF29'"),
    ]
    cursor.execute("PRAGMA table_info(certificates_competitions);")
    existing_comp_cols = {row["name"].lower() for row in cursor.fetchall()}
    for col_name, col_def in comp_migrations:
        if col_name.lower() not in existing_comp_cols:
            cursor.execute(f"ALTER TABLE certificates_competitions ADD COLUMN {col_name} {col_def};")

    cursor.execute("PRAGMA table_info(certificate_participants);")
    existing_part_cols = {row["name"].lower() for row in cursor.fetchall()}
    if "organization" not in existing_part_cols:
        cursor.execute("ALTER TABLE certificate_participants ADD COLUMN organization TEXT DEFAULT '';")

    # Purge any legacy starter/mock competitions so only real admin-published competitions appear
    cursor.execute("""
        DELETE FROM certificate_participants
        WHERE competition_id IN ('comp_dev_hack_2026', 'comp_dsa_sprint_2026')
           OR competition_id IN (
               SELECT id FROM certificates_competitions
               WHERE id IN ('comp_dev_hack_2026', 'comp_dsa_sprint_2026')
                  OR LOWER(TRIM(title)) IN (
                      'devengers national hackathon 2026',
                      'national dsa & algorithmic code sprint',
                      'code avengers',
                      'national hackathon',
                      'national dsa'
                  )
           )
    """)
    cursor.execute("""
        DELETE FROM certificates_competitions
        WHERE id IN ('comp_dev_hack_2026', 'comp_dsa_sprint_2026')
           OR LOWER(TRIM(title)) IN (
               'devengers national hackathon 2026',
               'national dsa & algorithmic code sprint',
               'code avengers',
               'national hackathon',
               'national dsa'
           )
    """)

    conn.commit()
    conn.close()


def seed_starter_certificates_if_empty(admin_id=None):
    """Schema setup hook — intentionally leaves competitions empty so only admin-created events appear."""
    return


# ==========================================
# PUBLIC API: Search, Verification & Issues
# ==========================================

def get_public_competitions():
    """Returns active published competitions for the public certificate search dropdown/cards."""
    conn = db.get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT c.id, c.title, c.certificate_type, c.issue_date, c.description, c.template_url,
               COUNT(p.id) as participant_count
        FROM certificates_competitions c
        LEFT JOIN certificate_participants p ON c.id = p.competition_id
        WHERE c.status = 'Published'
        GROUP BY c.id
        ORDER BY c.created_at DESC
    """)
    rows = cursor.fetchall()
    competitions = [dict(r) for r in rows]
    conn.close()
    return competitions


def verify_and_fetch_certificate(competition_id, query_str):
    """
    Real-time backend check.
    Supports matching by:
      1. Certificate ID (certificate_number) — works WITH or WITHOUT selecting a competition!
      2. Email (exact match)
      3. Name (exact / partial match)
    Case-insensitive, whitespace-trimmed.
    """
    if not query_str:
        return {"found": False, "message": "Please enter a Certificate ID, Name, or Email."}

    query = query_str.strip()
    comp_id = (competition_id or "").strip()
    conn = db.get_connection()
    cursor = conn.cursor()

    # 0. Exact Certificate ID lookup (works globally without needing competition_id!)
    if comp_id:
        cursor.execute("""
            SELECT * FROM certificate_participants
            WHERE competition_id = ? AND LOWER(TRIM(COALESCE(certificate_number, ''))) = LOWER(?)
            LIMIT 1
        """, (comp_id, query))
    else:
        cursor.execute("""
            SELECT p.* FROM certificate_participants p
            JOIN certificates_competitions c ON c.id = p.competition_id
            WHERE c.status = 'Published'
              AND LOWER(TRIM(COALESCE(p.certificate_number, ''))) = LOWER(?)
            LIMIT 1
        """, (query,))
    id_row = cursor.fetchone()
    if id_row:
        participant = dict(id_row)
        cursor.execute("SELECT * FROM certificates_competitions WHERE id = ? AND status = 'Published'", (participant["competition_id"],))
        c_row = cursor.fetchone()
        conn.close()
        if c_row:
            return {
                "found": True,
                "participant": participant,
                "competition": dict(c_row),
                "matched_by": "certificate_id"
            }
        return {"found": False, "message": "Certificate record exists, but its competition is not currently published."}

    if not comp_id:
        conn.close()
        return {"found": False, "message": f"No published certificate found with ID '{query}'. Double-check the Certificate ID written on your certificate."}

    # 1. Fetch competition config
    cursor.execute("SELECT * FROM certificates_competitions WHERE id = ? AND status = 'Published'", (comp_id,))
    comp_row = cursor.fetchone()
    if not comp_row:
        conn.close()
        return {"found": False, "message": "Competition not found or certificate not currently published."}

    competition = dict(comp_row)

    # 2. Search participant: exact email -> exact name -> case-insensitive / partial
    participant = None

    # Check email exact match
    if "@" in query:
        cursor.execute("""
            SELECT * FROM certificate_participants 
            WHERE competition_id = ? AND LOWER(email) = LOWER(?)
            LIMIT 1
        """, (comp_id, query))
        p_row = cursor.fetchone()
        if p_row:
            participant = dict(p_row)

    # Check name exact match
    if not participant:
        cursor.execute("""
            SELECT * FROM certificate_participants 
            WHERE competition_id = ? AND LOWER(TRIM(name)) = LOWER(?)
            LIMIT 1
        """, (comp_id, query))
        p_row = cursor.fetchone()
        if p_row:
            participant = dict(p_row)

    # Check case-insensitive wildcard match on name OR email
    if not participant:
        like_term = f"%{query}%"
        cursor.execute("""
            SELECT * FROM certificate_participants 
            WHERE competition_id = ? AND (LOWER(name) LIKE LOWER(?) OR LOWER(email) LIKE LOWER(?))
            ORDER BY CASE WHEN LOWER(name) = LOWER(?) THEN 1 ELSE 2 END
            LIMIT 1
        """, (comp_id, like_term, like_term, query))
        p_row = cursor.fetchone()
        if p_row:
            participant = dict(p_row)

    conn.close()

    if not participant:
        return {
            "found": False,
            "message": f"No eligible participant record found for '{query}'. Please check spelling or verify your registered email."
        }

    return {
        "found": True,
        "participant": participant,
        "competition": competition
    }


def get_user_certificates(email):
    """Fetches all verified certificates awarded to a user's email address."""
    if not email:
        return []
    conn = db.get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT p.id, p.competition_id, p.name, p.email, p.role_or_rank, p.certificate_number, p.issued_at,
               p.organization,
               c.title, c.certificate_type, c.issue_date, c.template_url,
               c.show_name, c.name_x, c.name_y, c.name_font, c.name_size, c.name_color, c.name_align, c.name_case, c.name_weight,
               c.show_rank, c.rank_x, c.rank_y, c.rank_font, c.rank_size, c.rank_color, c.rank_align, c.rank_case, c.rank_weight,
               c.show_org, c.org_x, c.org_y, c.org_font, c.org_size, c.org_color, c.org_align, c.org_case, c.org_weight,
               c.show_cert_id, c.cert_id_x, c.cert_id_y, c.cert_id_size, c.cert_id_color,
               c.show_date, c.date_x, c.date_y, c.date_size, c.date_color
        FROM certificate_participants p
        JOIN certificates_competitions c ON p.competition_id = c.id
        WHERE p.email = ? COLLATE NOCASE
        ORDER BY p.created_at DESC
    """, (email.strip(),))
    rows = cursor.fetchall()
    conn.close()

    results = []
    for r in rows:
        results.append({
            "id": r["id"],
            "competition_id": r["competition_id"],
            "name": r["name"],
            "email": r["email"],
            "role_or_rank": r["role_or_rank"],
            "organization": r["organization"] or "",
            "certificate_number": r["certificate_number"],
            "issued_at": r["issued_at"] or r["issue_date"],
            "competition_title": r["title"],
            "certificate_type": r["certificate_type"],
            "template_url": r["template_url"],
            "rendering": {
                "show_name": bool(r["show_name"] if r["show_name"] is not None else 1),
                "name_x": r["name_x"],
                "name_y": r["name_y"],
                "name_font": r["name_font"],
                "name_size": r["name_size"],
                "name_color": r["name_color"],
                "name_align": r["name_align"],
                "name_case": r["name_case"],
                "name_weight": r["name_weight"],
                "show_rank": bool(r["show_rank"]),
                "rank_x": r["rank_x"],
                "rank_y": r["rank_y"],
                "rank_font": r["rank_font"],
                "rank_size": r["rank_size"],
                "rank_color": r["rank_color"],
                "rank_align": r["rank_align"],
                "rank_case": r["rank_case"],
                "rank_weight": r["rank_weight"],
                "show_org": bool(r["show_org"]),
                "org_x": r["org_x"],
                "org_y": r["org_y"],
                "org_font": r["org_font"],
                "org_size": r["org_size"],
                "org_color": r["org_color"],
                "org_align": r["org_align"],
                "org_case": r["org_case"],
                "org_weight": r["org_weight"],
                "show_cert_id": bool(r["show_cert_id"]),
                "cert_id_x": r["cert_id_x"],
                "cert_id_y": r["cert_id_y"],
                "cert_id_size": r["cert_id_size"],
                "cert_id_color": r["cert_id_color"],
                "show_date": bool(r["show_date"]),
                "date_x": r["date_x"],
                "date_y": r["date_y"],
                "date_size": r["date_size"],
                "date_color": r["date_color"],
            }
        })
    return results


def report_certificate_issue(data):
    """Stores an issue/discrepancy reported by a participant."""
    conn = db.get_connection()
    cursor = conn.cursor()
    issue_id = f"ISSUE-{uuid.uuid4().hex[:8].upper()}"
    now = datetime.now(timezone.utc).isoformat()

    data = data or {}
    comp_id = str(data.get("competition_id") or "").strip()
    comp_title = str(data.get("competition_title") or "").strip()
    p_name = str(data.get("participant_name") or "").strip()
    p_email = str(data.get("participant_email") or "").strip()
    issue_type = str(data.get("issue_type") or "Other").strip() or "Other"
    msg = str(data.get("message") or "").strip()

    cursor.execute("""
        INSERT INTO certificate_issues (
            id, competition_id, competition_title, participant_name, participant_email,
            issue_type, message, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Open', ?)
    """, (issue_id, comp_id, comp_title, p_name, p_email, issue_type, msg, now))

    conn.commit()
    conn.close()

    return {
        "success": True,
        "issue_id": issue_id,
        "support_email": "support@devengers.org"
    }


# ==========================================
# ADMIN API: CRUD, Drag/Drop Anchors & Rosters
# ==========================================

def get_admin_competitions():
    """Lists all competitions with detailed statistics for admin dashboard."""
    conn = db.get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT c.*, COUNT(p.id) AS participant_count
        FROM certificates_competitions c
        LEFT JOIN certificate_participants p ON c.id = p.competition_id
        GROUP BY c.id
        ORDER BY c.created_at DESC
    """)
    rows = cursor.fetchall()
    competitions = [dict(r) for r in rows]
    conn.close()
    return competitions


def get_admin_competition(competition_id):
    """Fetches single competition configuration including coordinates."""
    conn = db.get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM certificates_competitions WHERE id = ?", (competition_id,))
    row = cursor.fetchone()
    if not row:
        conn.close()
        return None
    comp = dict(row)
    cursor.execute("SELECT COUNT(*) AS cnt FROM certificate_participants WHERE competition_id = ?", (competition_id,))
    comp["participant_count"] = cursor.fetchone()["cnt"]
    conn.close()
    return comp


def save_competition(data, user_id=None):
    """Creates or updates a certificate competition with template & anchor configs."""
    conn = db.get_connection()
    cursor = conn.cursor()
    now = datetime.now(timezone.utc).isoformat()

    comp_id = data.get("id") or f"comp_{uuid.uuid4().hex[:10]}"
    title = data.get("title", "Untitled Competition")
    cert_type = data.get("certificate_type", "Certificate of Participation")
    issue_date = data.get("issue_date") or datetime.now().strftime("%B %d, %Y")
    desc = data.get("description", "")
    template_url = data.get("template_url") or "Assets/uploads/cert_template_gold_luxury.webp"
    template_w = int(data.get("template_width") or 1920)
    template_h = int(data.get("template_height") or 1080)

    # Visual Anchor Configuration (Percentage coordinates for Name, Rank, Organization, Date, Cert ID)
    show_name = 1 if data.get("show_name", True) else 0
    name_x = float(data.get("name_x", 50.0))
    name_y = float(data.get("name_y", 50.0))
    name_font = data.get("name_font", "Playfair Display")
    name_size = int(data.get("name_size", 56))
    name_color = data.get("name_color", "#FFD700")
    name_align = data.get("name_align", "center")
    name_case = data.get("name_case", "capitalize")
    name_weight = data.get("name_weight", "bold")

    show_rank = 1 if data.get("show_rank", False) else 0
    rank_x = float(data.get("rank_x", 50.0))
    rank_y = float(data.get("rank_y", 62.0))
    rank_font = data.get("rank_font", "Montserrat")
    rank_size = int(data.get("rank_size", 32))
    rank_color = data.get("rank_color", "#CDFF29")
    rank_align = data.get("rank_align", "center")
    rank_case = data.get("rank_case", "uppercase")
    rank_weight = data.get("rank_weight", "bold")

    show_org = 1 if data.get("show_org", False) else 0
    org_x = float(data.get("org_x", 50.0))
    org_y = float(data.get("org_y", 70.0))
    org_font = data.get("org_font", "Space Grotesk")
    org_size = int(data.get("org_size", 28))
    org_color = data.get("org_color", "#FFFFFF")
    org_align = data.get("org_align", "center")
    org_case = data.get("org_case", "none")
    org_weight = data.get("org_weight", "600")

    show_cert_id = 1 if data.get("show_cert_id", True) else 0
    cert_id_x = float(data.get("cert_id_x", 82.0))
    cert_id_y = float(data.get("cert_id_y", 88.0))
    cert_id_size = int(data.get("cert_id_size", 18))
    cert_id_color = data.get("cert_id_color", "#CDFF29")

    show_date = 1 if data.get("show_date", True) else 0
    date_x = float(data.get("date_x", 34.0))
    date_y = float(data.get("date_y", 78.0))
    date_size = int(data.get("date_size", 20))
    date_color = data.get("date_color", "#E0E0E0")

    status = data.get("status", "Published")

    cursor.execute("SELECT id FROM certificates_competitions WHERE id = ?", (comp_id,))
    exists = cursor.fetchone()

    if exists:
        cursor.execute("""
            UPDATE certificates_competitions SET
                title = ?, certificate_type = ?, issue_date = ?, description = ?,
                template_url = ?, template_width = ?, template_height = ?,
                show_name = ?, name_x = ?, name_y = ?, name_font = ?, name_size = ?, name_color = ?,
                name_align = ?, name_case = ?, name_weight = ?,
                show_rank = ?, rank_x = ?, rank_y = ?, rank_font = ?, rank_size = ?, rank_color = ?,
                rank_align = ?, rank_case = ?, rank_weight = ?,
                show_org = ?, org_x = ?, org_y = ?, org_font = ?, org_size = ?, org_color = ?,
                org_align = ?, org_case = ?, org_weight = ?,
                show_cert_id = ?, cert_id_x = ?, cert_id_y = ?, cert_id_size = ?, cert_id_color = ?,
                show_date = ?, date_x = ?, date_y = ?, date_size = ?, date_color = ?,
                status = ?, updated_at = ?
            WHERE id = ?
        """, (
            title, cert_type, issue_date, desc,
            template_url, template_w, template_h,
            show_name, name_x, name_y, name_font, name_size, name_color,
            name_align, name_case, name_weight,
            show_rank, rank_x, rank_y, rank_font, rank_size, rank_color,
            rank_align, rank_case, rank_weight,
            show_org, org_x, org_y, org_font, org_size, org_color,
            org_align, org_case, org_weight,
            show_cert_id, cert_id_x, cert_id_y, cert_id_size, cert_id_color,
            show_date, date_x, date_y, date_size, date_color,
            status, now, comp_id
        ))
    else:
        cursor.execute("""
            INSERT INTO certificates_competitions (
                id, title, certificate_type, issue_date, description,
                template_url, template_width, template_height,
                show_name, name_x, name_y, name_font, name_size, name_color, name_align, name_case, name_weight,
                show_rank, rank_x, rank_y, rank_font, rank_size, rank_color, rank_align, rank_case, rank_weight,
                show_org, org_x, org_y, org_font, org_size, org_color, org_align, org_case, org_weight,
                show_cert_id, cert_id_x, cert_id_y, cert_id_size, cert_id_color,
                show_date, date_x, date_y, date_size, date_color,
                status, created_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            comp_id, title, cert_type, issue_date, desc,
            template_url, template_w, template_h,
            show_name, name_x, name_y, name_font, name_size, name_color, name_align, name_case, name_weight,
            show_rank, rank_x, rank_y, rank_font, rank_size, rank_color, rank_align, rank_case, rank_weight,
            show_org, org_x, org_y, org_font, org_size, org_color, org_align, org_case, org_weight,
            show_cert_id, cert_id_x, cert_id_y, cert_id_size, cert_id_color,
            show_date, date_x, date_y, date_size, date_color,
            status, user_id, now, now
        ))

    conn.commit()
    conn.close()
    return {"success": True, "id": comp_id}


def delete_competition(competition_id):
    """Deletes competition and all associated participants."""
    conn = db.get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM certificates_competitions WHERE id = ?", (competition_id,))
    cursor.execute("DELETE FROM certificate_participants WHERE competition_id = ?", (competition_id,))
    conn.commit()
    conn.close()
    return {"success": True}


def get_competition_participants(competition_id, limit=500, offset=0):
    """Returns roster list for a competition."""
    conn = db.get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT * FROM certificate_participants
        WHERE competition_id = ?
        ORDER BY created_at ASC
        LIMIT ? OFFSET ?
    """, (competition_id, limit, offset))
    rows = cursor.fetchall()
    participants = [dict(r) for r in rows]
    cursor.execute("SELECT COUNT(*) AS total FROM certificate_participants WHERE competition_id = ?", (competition_id,))
    total = cursor.fetchone()["total"]
    conn.close()
    return {"participants": participants, "total": total}


def get_all_issues():
    """Returns reported issues for admin review."""
    conn = db.get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM certificate_issues ORDER BY created_at DESC LIMIT 100")
    rows = cursor.fetchall()
    issues = [dict(r) for r in rows]
    conn.close()
    return issues


# ==========================================
# EXCEL (.xlsx) & CSV NATIVE PARSER
# ==========================================

def parse_roster_file(file_bytes, filename=""):
    """
    Parses Excel (.xlsx) or CSV files using Python standard library.
    Zero external dependencies required.
    Returns list of {"name": str, "email": str, "role_or_rank": str}.
    """
    if not file_bytes:
        return []

    is_xlsx = False
    if filename.lower().endswith('.xlsx') or file_bytes.startswith(b'PK\x03\x04'):
        is_xlsx = True

    records = []
    if is_xlsx:
        records = _parse_xlsx_bytes(file_bytes)
    else:
        records = _parse_csv_bytes(file_bytes)

    # Clean and filter records
    valid_records = []
    for r in records:
        name = (r.get("name") or "").strip()
        email = (r.get("email") or "").strip()
        rank = (r.get("role_or_rank") or "Participant").strip()
        org = (r.get("organization") or "").strip()

        # If neither name nor email, skip
        if not name and not email:
            continue

        # If name is blank but email exists, infer name from email local-part
        if not name and email:
            name = email.split('@')[0].replace('.', ' ').replace('_', ' ').title()

        valid_records.append({
            "name": name,
            "email": email,
            "role_or_rank": rank,
            "organization": org
        })

    return valid_records


def _parse_csv_bytes(file_bytes):
    """Decodes and parses CSV bytes with delimiter detection."""
    text = ""
    for enc in ('utf-8', 'utf-8-sig', 'latin-1', 'cp1252'):
        try:
            text = file_bytes.decode(enc)
            break
        except Exception:
            continue

    if not text:
        return []

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return []

    # Detect delimiter
    sample = lines[0]
    delimiter = ','
    for d in (',', ';', '\t', '|'):
        if sample.count(d) > 0:
            delimiter = d
            break

    reader = csv.reader(lines, delimiter=delimiter)
    rows = list(reader)
    if not rows:
        return []

    # Analyze header
    header = [h.strip().lower() for h in rows[0]]
    name_col = -1
    email_col = -1
    rank_col = -1
    org_col = -1

    for idx, col in enumerate(header):
        c = col.replace(' ', '_').replace('-', '_')
        if any(k in c for k in ('participant_name', 'player_name', 'student_name', 'full_name', 'candidate_name', 'name', 'player')):
            if name_col == -1:
                name_col = idx
        elif any(k in c for k in ('email', 'e_mail', 'mail')):
            if email_col == -1:
                email_col = idx
        elif any(k in c for k in ('rank', 'position', 'role', 'status', 'award')):
            if rank_col == -1:
                rank_col = idx
        elif any(k in c for k in ('organization', 'organisation', 'org', 'college', 'institute', 'institution', 'university', 'school', 'team', 'company')):
            if org_col == -1:
                org_col = idx

    # If headers weren't found, try first row heuristic
    has_header = (name_col != -1 or email_col != -1)
    start_row = 1 if has_header else 0

    if not has_header:
        # Check first row values: which looks like email?
        for idx, val in enumerate(rows[0]):
            if '@' in val and '.' in val:
                email_col = idx
            elif len(val) > 1 and not val.isdigit() and name_col == -1:
                name_col = idx

    results = []
    for row in rows[start_row:]:
        if not row:
            continue
        name_val = row[name_col].strip() if 0 <= name_col < len(row) else ""
        email_val = row[email_col].strip() if 0 <= email_col < len(row) else ""
        rank_val = row[rank_col].strip() if 0 <= rank_col < len(row) else "Participant"
        org_val = row[org_col].strip() if 0 <= org_col < len(row) else ""

        # Heuristic fallback if columns weren't strict
        if not email_val:
            for c in row:
                if '@' in c and '.' in c:
                    email_val = c.strip()
                    break
        if not name_val:
            for c in row:
                if c != email_val and len(c.strip()) > 1 and not c.strip().isdigit():
                    name_val = c.strip()
                    break

        if name_val or email_val:
            results.append({
                "name": name_val,
                "email": email_val,
                "role_or_rank": rank_val or "Participant",
                "organization": org_val
            })

    return results


def _parse_xlsx_bytes(file_bytes):
    """
    Parses an Office Open XML (.xlsx) workbook strictly via zipfile & ElementTree.
    Zero third-party pip packages required.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
            # 1. Parse shared strings table (xl/sharedStrings.xml)
            shared_strings = []
            if 'xl/sharedStrings.xml' in z.namelist():
                ss_tree = ET.fromstring(z.read('xl/sharedStrings.xml'))
                # Handle standard namespaces
                ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
                for si in ss_tree.findall('.//x:si', ns) or ss_tree.findall('.//{*}si'):
                    # Collect all text children
                    t_nodes = si.findall('.//x:t', ns) or si.findall('.//{*}t')
                    text = "".join(t.text or "" for t in t_nodes)
                    shared_strings.append(text)

            # 2. Parse sheet1 (xl/worksheets/sheet1.xml)
            sheet_name = 'xl/worksheets/sheet1.xml'
            if sheet_name not in z.namelist():
                # Pick first worksheet
                ws_names = [n for n in z.namelist() if n.startswith('xl/worksheets/sheet') and n.endswith('.xml')]
                if not ws_names:
                    return []
                sheet_name = ws_names[0]

            ws_tree = ET.fromstring(z.read(sheet_name))
            ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}

            rows_data = []
            rows_nodes = ws_tree.findall('.//x:row', ns) or ws_tree.findall('.//{*}row')

            for r_node in rows_nodes:
                row_cells = []
                c_nodes = r_node.findall('.//x:c', ns) or r_node.findall('.//{*}c')
                for c in c_nodes:
                    cell_type = c.get('t')
                    v_node = c.find('.//x:v', ns) or c.find('.//{*}v')
                    val = ""
                    if v_node is not None and v_node.text:
                        raw_v = v_node.text.strip()
                        if cell_type == 's':  # shared string index
                            try:
                                val = shared_strings[int(raw_v)]
                            except (IndexError, ValueError):
                                val = raw_v
                        else:
                            val = raw_v
                    row_cells.append(val)
                if any(row_cells):
                    rows_data.append(row_cells)

            if not rows_data:
                return []

            # Analyze header
            header = [h.strip().lower() for h in rows_data[0]]
            name_col = -1
            email_col = -1
            rank_col = -1
            org_col = -1

            for idx, col in enumerate(header):
                c = col.replace(' ', '_').replace('-', '_')
                if any(k in c for k in ('participant_name', 'player_name', 'student_name', 'full_name', 'candidate_name', 'name', 'player')):
                    if name_col == -1:
                        name_col = idx
                elif any(k in c for k in ('email', 'e_mail', 'mail')):
                    if email_col == -1:
                        email_col = idx
                elif any(k in c for k in ('rank', 'position', 'role', 'status', 'award')):
                    if rank_col == -1:
                        rank_col = idx
                elif any(k in c for k in ('organization', 'organisation', 'org', 'college', 'institute', 'institution', 'university', 'school', 'team', 'company')):
                    if org_col == -1:
                        org_col = idx

            has_header = (name_col != -1 or email_col != -1)
            start_idx = 1 if has_header else 0

            results = []
            for row in rows_data[start_idx:]:
                name_val = row[name_col].strip() if 0 <= name_col < len(row) else ""
                email_val = row[email_col].strip() if 0 <= email_col < len(row) else ""
                rank_val = row[rank_col].strip() if 0 <= rank_col < len(row) else "Participant"
                org_val = row[org_col].strip() if 0 <= org_col < len(row) else ""

                if not email_val:
                    for cell in row:
                        if '@' in cell and '.' in cell:
                            email_val = cell.strip()
                            break

                if not name_val:
                    for cell in row:
                        if cell != email_val and len(cell.strip()) > 1 and not cell.strip().isdigit():
                            name_val = cell.strip()
                            break

                if name_val or email_val:
                    results.append({
                        "name": name_val,
                        "email": email_val,
                        "role_or_rank": rank_val or "Participant",
                        "organization": org_val
                    })

            return results
    except Exception as e:
        print(f"[XLSX Parse Error] {e}")
        return []


def import_participants_bulk(competition_id, records, replace_existing=False):
    """Inserts or replaces roster of participants into SQLite database."""
    if not records or not competition_id:
        return 0

    conn = db.get_connection()
    cursor = conn.cursor()
    now = datetime.now(timezone.utc).isoformat()

    # Get competition prefix for cert ID
    cursor.execute("SELECT title FROM certificates_competitions WHERE id = ?", (competition_id,))
    comp_row = cursor.fetchone()
    title_slug = "CERT"
    if comp_row and comp_row["title"]:
        title_slug = re.sub(r'[^A-Za-z0-9]', '', comp_row["title"][:8]).upper()

    if replace_existing:
        cursor.execute("DELETE FROM certificate_participants WHERE competition_id = ?", (competition_id,))

    inserted = 0
    for idx, r in enumerate(records, start=1):
        name = (r.get("name") or "").strip()
        email = (r.get("email") or "").strip()
        rank = (r.get("role_or_rank") or "Participant").strip()
        org = (r.get("organization") or "").strip()

        if not name and not email:
            continue

        p_id = str(uuid.uuid4())
        # Generate clean cert serial: DEV-2026-SLUG-XXXXX
        cert_no = f"DEV-2026-{title_slug}-{uuid.uuid4().hex[:6].upper()}"

        cursor.execute("""
            INSERT INTO certificate_participants (
                id, competition_id, name, email, role_or_rank, organization, certificate_number, issued_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (p_id, competition_id, name, email, rank, org, cert_no, datetime.now().strftime("%Y-%m-%d"), now))
        inserted += 1

    conn.commit()
    conn.close()
    return inserted
