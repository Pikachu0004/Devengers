"""
Devengers Gallery & Community Projects Service.
Handles:
1. Latest Opportunity Posters (Advertising panel with auto horizontal animation)
2. Our Previous Events (Admin manageable with croppable thumbnail & live preview)
3. Community Projects (Uploaded & managed by logged-in users, moderated by admin, interactive Q&A discussion chats)
Zero external dependencies.
"""

import sqlite3
import os
import re
import json
import random
import time
import threading
import urllib.request
import urllib.parse
import urllib.error
import uuid
from datetime import datetime, timezone, timedelta

from db import get_connection, DB_PATH
from cloudinary_service import save_media_file, is_cloudinary_configured
SERVICE_DIR = os.path.dirname(os.path.abspath(__file__))
IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_PROJECT_THUMB = "Assets/hub/hero-showcase.webp"
_SPOTLIGHT_CACHE_LOCK = threading.Lock()
_SPOTLIGHT_MEMO = {"slot": "", "data": None}
_SCHEDULER_STARTED = False

def init_gallery_tables():
    conn = get_connection()
    cursor = conn.cursor()

    # 1. Gallery Posters (Latest Opportunities Banner)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS gallery_posters (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            subtitle TEXT,
            image_url TEXT NOT NULL,
            link_url TEXT,
            badge_text TEXT DEFAULT 'HOT',
            order_index INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    # 2. Previous Events (Replaces "On the Web")
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS previous_events (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            organization TEXT NOT NULL,
            thumbnail TEXT NOT NULL,
            event_date TEXT,
            event_end_iso TEXT DEFAULT '',
            category TEXT DEFAULT 'Hackathon',
            link_url TEXT,
            registrations_count INTEGER DEFAULT 0,
            order_index INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)

    # 3. Community Projects (Publicly browseable, uploaded by logged-in users, deletable by admin)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS community_projects (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            title TEXT NOT NULL,
            tagline TEXT,
            description TEXT NOT NULL,
            tech_stack TEXT DEFAULT '',
            thumbnail TEXT NOT NULL,
            demo_url TEXT,
            video_url TEXT,
            github_url TEXT,
            category TEXT DEFAULT 'Web & App',
            likes_count INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)

    # 4. Project Comments / Q&A Discussion Chats
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS project_comments (
            id TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            parent_id TEXT,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY (project_id) REFERENCES community_projects(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)

    # 5. Daily Spotlight History (Rolled at 17:00 IST)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS gallery_potd_daily (
            slot_date TEXT PRIMARY KEY,
            project_id TEXT NOT NULL,
            score REAL DEFAULT 0,
            updated_at TEXT NOT NULL
        )
    """)

    # 6. Community Project Likes (One like per signed-in member per project)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS project_likes (
            project_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (project_id, user_id),
            FOREIGN KEY (project_id) REFERENCES community_projects(id) ON DELETE CASCADE,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    """)

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_posters_order ON gallery_posters(order_index);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_prev_events_order ON previous_events(order_index);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_comm_proj_user ON community_projects(user_id);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_proj_comments ON project_comments(project_id);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_proj_likes_user ON project_likes(user_id);")

    # Non-destructive migrations for existing databases
    for alter_sql in (
        "ALTER TABLE previous_events ADD COLUMN registrations_count INTEGER DEFAULT 0",
        "ALTER TABLE previous_events ADD COLUMN event_end_iso TEXT DEFAULT ''",
    ):
        try:
            cursor.execute(alter_sql)
        except Exception:
            pass

    conn.commit()
    conn.close()

    seed_gallery_defaults_if_empty()

def seed_gallery_defaults_if_empty():
    conn = get_connection()
    cursor = conn.cursor()

    # 1. Seed accurate platform showcase posters (Devengers latest event + Refer Rank + Webhurry + core sections)
    # Also replace legacy Unsplash mock posters or old 4-card placeholder set automatically on upgrade.
    cursor.execute("SELECT COUNT(*) AS cnt FROM gallery_posters")
    poster_cnt = cursor.fetchone()["cnt"]
    cursor.execute("""
        SELECT COUNT(*) AS cnt FROM gallery_posters
        WHERE image_url LIKE '%images.unsplash.com%'
           OR title IN (
               'Devengers National Hackathon 2026',
               'Summer SDE & AI Internship Drive',
               '100 Days of DSA & System Design',
               'Global Open Source & AI Fellowship',
               'Hackathons, Quizzes & Developer Openings'
           )
    """)
    has_legacy_mock_posters = cursor.fetchone()["cnt"] > 0
    cursor.execute("SELECT COUNT(*) AS cnt FROM gallery_posters WHERE id = 'poster_webhurry'")
    has_v3_posters = cursor.fetchone()["cnt"] > 0

    if poster_cnt == 0 or (has_legacy_mock_posters and not has_v3_posters):
        if has_legacy_mock_posters:
            cursor.execute("""
                DELETE FROM gallery_posters
                WHERE id IN ('poster_1', 'poster_2', 'poster_3', 'poster_4')
                   OR image_url LIKE '%images.unsplash.com%'
            """)
        now = datetime.now(timezone.utc).isoformat()
        starter_posters = [
            (
                "poster_hack30",
                "Hackdevengers 3.0 — Live Flagship Hackathon",
                "Official Devengers event on Unstop • ₹70,000+ Prizes, Free Goodies, Domains, Trophies & Medals.",
                "Assets/events/hack-devengers-30.webp",
                "https://unstop.com/hackathons/hack-devengers-30-devengers-1857389",
                "LATEST EVENT",
                1,
                1,
                now,
                now
            ),
            (
                "poster_refer_rank",
                "Refer & Earn — Win Mac Gadgets & Unstop Goodies",
                "Get your short referral link, share Hackdevengers 3.0, and climb the Top 3 Rank Chart.",
                "Assets/hub/poster-refer-rank.webp",
                "refer-rank.html",
                "REFER RANK",
                2,
                1,
                now,
                now
            ),
            (
                "poster_webhurry",
                "Webhurry — Free Drive Search, PDF & AI Tools",
                "53+ free student utilities: Drive Search, Merge/Compress PDF, Background Remover & AI Detector.",
                "Assets/hub/poster-webhurry.webp",
                "https://www.webhurry.com/",
                "WEBHURRY.COM",
                3,
                1,
                now,
                now
            ),
            (
                "poster_events_hub",
                "Verified Hackathons, Internships & Engineering Jobs",
                "Explore real daily-synced hackathons, coding quizzes, internships, and SDE roles.",
                "Assets/hub/poster-hackathons.webp",
                "events.html",
                "EVENTS HUB",
                4,
                1,
                now,
                now
            ),
            (
                "poster_campus_pyqs",
                "Real IIT, NIT & University PYQs (2022–2026)",
                "Browse and download official previous year exam papers across 90+ institutes and 40+ subjects.",
                "Assets/hub/poster-campus.webp",
                "campus.html",
                "CAMPUS PYQS",
                5,
                1,
                now,
                now
            ),
            (
                "poster_dsa_streak",
                "Daily DSA Streak & 510+ Interview Sheet",
                "Solve today's Problem of the Day, build your coding streak, and master key patterns.",
                "Assets/hub/poster-dsa.webp",
                "dsa.html",
                "DSA STREAK",
                6,
                1,
                now,
                now
            ),
            (
                "poster_learn_certs",
                "Free Tech Courses & Verified Certificates",
                "Curated computer science tracks and official competition certificate verification.",
                "Assets/hub/banner-certificates-showcase.webp",
                "certificates.html",
                "CERTIFICATES",
                7,
                1,
                now,
                now
            )
        ]
        cursor.executemany("""
            INSERT OR REPLACE INTO gallery_posters (id, title, subtitle, image_url, link_url, badge_text, order_index, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, starter_posters)

    # 2. Seed authentic Devengers previous events if empty OR still holding only the old 4-item starter seed
    cursor.execute("SELECT COUNT(*) AS cnt FROM previous_events")
    prev_cnt = cursor.fetchone()["cnt"]
    cursor.execute("SELECT COUNT(*) AS cnt FROM previous_events WHERE id = 'prev_evt_dsa_war_2026'")
    has_v2_seed = cursor.fetchone()["cnt"] > 0
    cursor.execute("""
        SELECT COUNT(*) AS cnt FROM previous_events
        WHERE id NOT IN ('prev_evt_hack3', 'prev_evt_promptwars', 'prev_evt_hack2', 'prev_evt_hack1')
    """)
    has_custom_events = cursor.fetchone()["cnt"] > 0

    if prev_cnt == 0 or (not has_v2_seed and not has_custom_events):
        if prev_cnt > 0:
            cursor.execute("DELETE FROM previous_events WHERE id IN ('prev_evt_hack3', 'prev_evt_promptwars', 'prev_evt_hack2', 'prev_evt_hack1')")
        now = datetime.now(timezone.utc).isoformat()
        real_past_events = [
            (
                "prev_evt_dsa_war_2026",
                "DSA War 2026",
                "DEVENGERS • Unstop",
                "Assets/events/dsa-war-2026-16x9.webp",
                "Oct 24 – Dec 12, 2026",
                "Quiz",
                "https://unstop.com/quiz/dsa-war-2026-devengers-1774613",
                3930,
                1,
                now,
                now
            ),
            (
                "prev_evt_chatgpt_quizoff",
                "ChatGPT AI QuizOff",
                "DEVENGERS • Unstop",
                "Assets/events/chatgpt-ai-quizoff-16x9.webp",
                "Oct 23 – Nov 21, 2026",
                "Quiz",
                "https://unstop.com/quiz/chatgpt-ai-quizoff-devengers-1774177",
                16522,
                2,
                now,
                now
            ),
            (
                "prev_evt_shinchan_hack",
                "Shinchan Online Hackathon: 24-Hour Hackathon",
                "DEVENGERS • Unstop",
                "Assets/events/shinchan-hackathon-16x9.webp",
                "Oct 18 – Oct 31, 2026",
                "Hackathon",
                "events.html",
                746,
                3,
                now,
                now
            ),
            (
                "prev_evt_gemini_quizwar",
                "Gemini Quizwar 2026",
                "DEVENGERS • Unstop",
                "Assets/events/gemini-quizwar-2026-16x9.webp",
                "Sep 24 – Oct 11, 2026",
                "Quiz",
                "https://unstop.com/quiz/gemini-quizwar-2026-devengers-1760867",
                6283,
                4,
                now,
                now
            ),
            (
                "prev_evt_hack2",
                "Hack Devengers 2.0",
                "DEVENGERS • Unstop",
                "Assets/events/hack-devengers-20.webp",
                "Sep 04 – Sep 19, 2026",
                "Hackathon",
                "https://unstop.com/hackathons/hack-devengers-20-devengers-1749441",
                4080,
                5,
                now,
                now
            ),
            (
                "prev_evt_codecraft",
                "CodeCraft: The Ultimate Developer Quest",
                "DEVENGERS • Unstop",
                "Assets/events/codecraft-2026-16x9.webp",
                "Aug 11 – Aug 30, 2026",
                "Quiz",
                "https://unstop.com/quiz/codecraft-the-ultimate-dev-quest-minecraft-devengers-devengers-1735538",
                1587,
                6,
                now,
                now
            ),
            (
                "prev_evt_eureka",
                "Eureka x Devengers",
                "DEVENGERS x E-Cell IIT Bombay",
                "Assets/events/eureka-devengers-16x9.webp",
                "Aug 19 – Aug 24, 2026",
                "Hackathon",
                "https://unstop.com/hackathons/eureka-x-devengers-devengers-1740270",
                216,
                7,
                now,
                now
            ),
            (
                "prev_evt_kyi_2026",
                "Know Your India 2026",
                "DEVENGERS • Unstop",
                "Assets/events/know-your-india-2026-16x9.webp",
                "Jul 27 – Aug 15, 2026",
                "Quiz",
                "https://unstop.com/college-fests/know-your-india-celebrating-79-years-of-independence-devengers-493535",
                297,
                8,
                now,
                now
            ),
            (
                "prev_evt_hack1",
                "HackDevengers 1.0",
                "DEVENGERS • Unstop",
                "Assets/events/hack-devengers-10-16x9.webp",
                "Jul 17 – Aug 11, 2026",
                "Hackathon",
                "https://unstop.com/hackathons/hackdevengers-10-hackdevengers-devengers-1720006",
                4347,
                9,
                now,
                now
            ),
            (
                "prev_evt_devquest20",
                "DevQuest 2.0 : International Frontend, C, C++, DSA, AI & Coding Challenge",
                "DEVENGERS • Unstop",
                "Assets/events/devquest-20-16x9.webp",
                "Jul 09 – Jul 21, 2026",
                "Quiz",
                "https://unstop.com/quiz/devquest-20-devengers-quiz-war-devengers-1715305",
                2154,
                10,
                now,
                now
            ),
            (
                "prev_evt_promptwars",
                "Devengers Promptwars 2026",
                "DEVENGERS • Unstop",
                "Assets/events/promptwars-2026-16x9.webp",
                "Jul 01 – Jul 07, 2026",
                "Hackathon",
                "https://unstop.com/hackathons/devengers-promptwars-2026-devengers-promptwars-2026-devengers-1709488",
                1105,
                11,
                now,
                now
            ),
            (
                "prev_evt_devquest2026",
                "DevQuest 2026 - Frontend, Programming & DSA Challenge",
                "DEVENGERS • Unstop",
                "Assets/events/devquest-2026-16x9.webp",
                "Jun 05 – Jun 08, 2026",
                "Quiz",
                "https://unstop.com/quiz/devquest-2026-frontend-programming-dsa-challenge-devengers-devquest-2026-devengers-1695445",
                816,
                12,
                now,
                now
            )
        ]
        cursor.executemany("""
            INSERT INTO previous_events (id, title, organization, thumbnail, event_date, category, link_url, registrations_count, order_index, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, real_past_events)

    # Backfill ISO completion dates on starter records if empty
    starter_end_isos = {
        "prev_evt_dsa_war_2026": "2026-12-12T22:00:00+05:30",
        "prev_evt_chatgpt_quizoff": "2026-11-21T21:10:00+05:30",
        "prev_evt_shinchan_hack": "2026-10-31T17:05:00+05:30",
        "prev_evt_gemini_quizwar": "2026-10-11T21:15:00+05:30",
        "prev_evt_hack2": "2026-09-20T20:00:00+05:30",
        "prev_evt_codecraft": "2026-08-30T22:59:00+05:30",
        "prev_evt_eureka": "2026-08-24T18:01:00+05:30",
        "prev_evt_kyi_2026": "2026-08-15T11:59:00+05:30",
        "prev_evt_hack1": "2026-08-11T23:59:00+05:30",
        "prev_evt_devquest20": "2026-07-21T17:00:00+05:30",
        "prev_evt_promptwars": "2026-07-07T18:00:00+05:30",
        "prev_evt_devquest2026": "2026-06-08T17:30:00+05:30",
    }
    for eid, end_iso in starter_end_isos.items():
        cursor.execute(
            "UPDATE previous_events SET event_end_iso = ? WHERE id = ? AND COALESCE(event_end_iso, '') = ''",
            (end_iso, eid)
        )
    cursor.execute(
        "UPDATE previous_events SET link_url = ? WHERE id = 'prev_evt_hack1' AND link_url LIKE '%college-fests/hackdevengers-devengers-488378%'",
        ("https://unstop.com/hackathons/hackdevengers-10-hackdevengers-devengers-1720006",)
    )

    # Note: Community Projects come exclusively from signed-in users (no mock projects seeded).
    conn.commit()
    conn.close()

# =========================================================================
# 1. Posters (Advertising Carousel) CRUD
# =========================================================================

def _upgrade_local_webp(url):
    s = str(url or '').strip()
    if not s:
        return s
    low = s.lower()
    if ('assets/' in low) and ('devengers-logo.png' not in low) and ('devengers-official-logo.png' not in low) and ('assets/uploads/' not in low):
        if not low.startswith(('http://', 'https://')):
            s = re.sub(r'\.(?:png|jpe?g)(\?.*)?$', r'.webp\1', s, flags=re.IGNORECASE)
    return s


def get_posters(only_active=False):
    conn = get_connection()
    cursor = conn.cursor()
    if only_active:
        cursor.execute("SELECT * FROM gallery_posters WHERE is_active = 1 ORDER BY order_index ASC, created_at DESC")
    else:
        cursor.execute("SELECT * FROM gallery_posters ORDER BY order_index ASC, created_at DESC")
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    for r in rows:
        if r.get('image_url'):
            r['image_url'] = _upgrade_local_webp(r['image_url'])
    return rows

def get_poster(poster_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM gallery_posters WHERE id = ?", (poster_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def create_poster(data):
    poster_id = f"poster_{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO gallery_posters (id, title, subtitle, image_url, link_url, badge_text, order_index, is_active, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        poster_id,
        data.get("title", "").strip() or "New Opportunity",
        data.get("subtitle", "").strip() or "",
        data.get("image_url", "").strip(),
        data.get("link_url", "").strip() or "#",
        data.get("badge_text", "OPPORTUNITY").strip(),
        int(data.get("order_index", 0) or 0),
        1 if data.get("is_active", True) else 0,
        now,
        now
    ))
    conn.commit()
    conn.close()
    return get_poster(poster_id)

def update_poster(poster_id, data):
    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE gallery_posters
        SET title = ?, subtitle = ?, image_url = ?, link_url = ?, badge_text = ?, order_index = ?, is_active = ?, updated_at = ?
        WHERE id = ?
    """, (
        data.get("title", "").strip(),
        data.get("subtitle", "").strip(),
        data.get("image_url", "").strip(),
        data.get("link_url", "").strip(),
        data.get("badge_text", "OPPORTUNITY").strip(),
        int(data.get("order_index", 0) or 0),
        1 if data.get("is_active", True) else 0,
        now,
        poster_id
    ))
    conn.commit()
    conn.close()
    return get_poster(poster_id)

def delete_poster(poster_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM gallery_posters WHERE id = ?", (poster_id,))
    conn.commit()
    conn.close()
    return True

# =========================================================================
# 2. Previous Events CRUD
# =========================================================================

def get_previous_events():
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM previous_events ORDER BY order_index ASC, event_end_iso DESC, registrations_count DESC, created_at DESC")
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    for r in rows:
        if r.get('banner_url'):
            r['banner_url'] = _upgrade_local_webp(r['banner_url'])
        if r.get('thumbnail'):
            r['thumbnail'] = _upgrade_local_webp(r['thumbnail'])
    return rows

def get_previous_event(event_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM previous_events WHERE id = ?", (event_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def create_previous_event(data):
    event_id = f"prev_evt_{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO previous_events (id, title, organization, thumbnail, event_date, event_end_iso, category, link_url, registrations_count, order_index, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        event_id,
        data.get("title", "").strip() or "Untitled Event",
        data.get("organization", "").strip() or "Devengers Community",
        data.get("thumbnail", "").strip(),
        data.get("event_date", "").strip() or "",
        (data.get("event_end_iso") or "").strip(),
        data.get("category", "Hackathon").strip(),
        data.get("link_url", "").strip() or "#",
        int(data.get("registrations_count", 0) or 0),
        int(data.get("order_index", 0) or 0),
        now,
        now
    ))
    conn.commit()
    conn.close()
    return get_previous_event(event_id)

def update_previous_event(event_id, data):
    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    existing = get_previous_event(event_id) or {}
    end_iso = (data.get("event_end_iso") if "event_end_iso" in data else existing.get("event_end_iso", "")) or ""
    cursor.execute("""
        UPDATE previous_events
        SET title = ?, organization = ?, thumbnail = ?, event_date = ?, event_end_iso = ?, category = ?, link_url = ?, registrations_count = ?, order_index = ?, updated_at = ?
        WHERE id = ?
    """, (
        data.get("title", "").strip(),
        data.get("organization", "").strip(),
        data.get("thumbnail", "").strip(),
        data.get("event_date", "").strip(),
        end_iso.strip(),
        data.get("category", "Hackathon").strip(),
        data.get("link_url", "").strip(),
        int(data.get("registrations_count", 0) or 0),
        int(data.get("order_index", 0) or 0),
        now,
        event_id
    ))
    conn.commit()
    conn.close()
    return get_previous_event(event_id)

def delete_previous_event(event_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM previous_events WHERE id = ?", (event_id,))
    conn.commit()
    conn.close()
    return True

# =========================================================================
# 3. Community Projects CRUD, Auto-Thumbnail Capture & Daily Spotlight
# =========================================================================

_USER_PROFILE_SELECT = """
               u.name AS author_name,
               u.email AS author_email,
               u.avatar_emoji AS author_emoji,
               u.avatar_url AS author_avatar,
               u.role AS author_role,
               COALESCE(NULLIF(TRIM(u.bio), ''), NULLIF(TRIM(u.target_role), ''), '') AS author_tagline,
               COALESCE(u.bio, '') AS author_bio,
               COALESCE(u.college_name, '') AS author_college
"""


def _is_default_or_empty_thumb(url: str) -> bool:
    clean = (url or "").strip()
    if not clean:
        return True
    low = clean.lower()
    return (
        low == DEFAULT_PROJECT_THUMB.lower()
        or low.endswith("/hero-showcase.jpg")
        or low.endswith("/devengers-logo.png")
        or low.startswith("data:image/gif")
    )


def _detect_image_ext(raw_bytes: bytes, content_type: str = "", url: str = "") -> str:
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "webp"
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    ct = (content_type or "").lower()
    if "png" in ct:
        return "png"
    if "webp" in ct:
        return "webp"
    if "jpeg" in ct or "jpg" in ct:
        return "jpg"
    path_low = urllib.parse.urlparse(url or "").path.lower()
    for ext in ("png", "jpg", "jpeg", "webp"):
        if path_low.endswith("." + ext):
            return "jpg" if ext == "jpeg" else ext
    return "png"


def _persist_captured_image(img_url: str, timeout_s: float = 8.0) -> str:
    """Downloads an image candidate, validates size/signature, and stores on Cloudinary or local uploads."""
    clean_url = (img_url or "").strip()
    if not clean_url or not clean_url.lower().startswith(("http://", "https://")):
        return ""
    try:
        req = urllib.request.Request(
            clean_url,
            headers={
                "User-Agent": "Mozilla/5.0 (compatible; DevengersBot/1.0)",
                "Accept": "image/avif,image/webp,image/png,image/jpeg,image/*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            ct = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read(6 * 1024 * 1024)
        if len(raw) < 3500:
            return ""
        is_magic_img = (
            raw.startswith(b"\x89PNG\r\n\x1a\n")
            or raw.startswith(b"\xff\xd8\xff")
            or (len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP")
        )
        if not is_magic_img and not ct.startswith("image/"):
            return ""
        if "svg" in ct or b"<svg" in raw[:200].lower():
            return ""
        ext = _detect_image_ext(raw, ct, clean_url)
        if is_cloudinary_configured():
            saved = save_media_file(raw, detected_ext=ext, prefix="proj_auto", folder="devengers/projects")
            if saved.get("success") and saved.get("url"):
                return saved["url"]
        saved = save_media_file(raw, detected_ext=ext, prefix="proj_auto", folder="devengers/projects")
        if saved.get("success") and saved.get("url"):
            return saved["url"]
        return clean_url
    except Exception:
        return ""


def _normalize_http_url(raw_url: str) -> str:
    clean = (raw_url or "").strip()
    if not clean:
        return ""
    low = clean.lower()
    if low.startswith(("javascript:", "data:", "vbscript:")):
        return ""
    if not low.startswith(("http://", "https://")):
        if "." in clean and " " not in clean:
            clean = "https://" + clean.lstrip("/")
        else:
            return ""
    return clean


def _capture_webpage_screenshot(target_url: str, timeout_s: float = 9.0) -> str:
    """Captures a live webpage homepage screenshot reliably (thum.io -> Microlink -> WordPress mShots -> og:image)."""
    clean = _normalize_http_url(target_url)
    if not clean:
        return ""

    # 1) Primary fast live screenshot provider: thum.io (no rate-limit key required)
    try:
        thum_url = f"https://image.thum.io/get/width/1200/crop/720/noanimate/{clean}"
        persisted = _persist_captured_image(thum_url, timeout_s=min(10.0, timeout_s + 2.0))
        if persisted:
            return persisted
    except Exception:
        pass

    # 2) Secondary live screenshot provider: Microlink API
    try:
        api_q = urllib.parse.urlencode({
            "url": clean,
            "screenshot": "true",
            "meta": "false",
            "viewport.width": "1280",
            "viewport.height": "720",
        })
        req = urllib.request.Request(
            f"https://api.microlink.io/?{api_q}",
            headers={"User-Agent": "DevengersPlatform/1.0"},
        )
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore") or "{}")
        shot_url = ((data.get("data") or {}).get("screenshot") or {}).get("url") or ""
        if shot_url:
            persisted = _persist_captured_image(shot_url, timeout_s=7.0)
            if persisted:
                return persisted
            return shot_url
    except Exception:
        pass

    # 3) Tertiary live screenshot provider: WordPress mShots CDN
    try:
        mshot_url = f"https://s0.wp.com/mshots/v1/{urllib.parse.quote(clean, safe='')}?w=1200&h=720"
        persisted = _persist_captured_image(mshot_url, timeout_s=8.0)
        if persisted:
            return persisted
    except Exception:
        pass

    # 4) Fallback: try page og:image / twitter:image meta tag directly
    try:
        req = urllib.request.Request(clean, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            html_head = resp.read(80_000).decode("utf-8", errors="ignore")
        m = re.search(
            r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]+content=["\']([^"\']+)["\']',
            html_head,
            re.IGNORECASE,
        )
        if not m:
            m = re.search(
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\']',
                html_head,
                re.IGNORECASE,
            )
        if m:
            abs_img = urllib.parse.urljoin(clean, m.group(1).strip())
            persisted = _persist_captured_image(abs_img, timeout_s=6.0)
            if persisted:
                return persisted
    except Exception:
        pass
    return ""


def _extract_github_readme_image(github_url: str) -> str:
    """Finds the first non-badge screenshot/image inside a GitHub repo README, or falls back to README capture."""
    clean = (github_url or "").strip()
    m = re.match(r"^https?://(?:www\.)?github\.com/([^/\s]+)/([^/\s#?]+)", clean, re.IGNORECASE)
    if not m:
        return ""
    owner = m.group(1)
    repo = re.sub(r"\.git$", "", m.group(2), flags=re.IGNORECASE)
    repo_root = f"https://github.com/{owner}/{repo}"

    badge_skip = (
        "shields.io", "badgen.net", "travis-ci.", "codecov.io", "coveralls.io",
        "david-dm.org", "visitor-badge", "komarev.com", "github-readme-stats",
        "streak-stats", "badge", "/actions/workflows/", "circleci.com", ".svg"
    )

    readme_text = ""
    raw_base = f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/"
    # 1) Try GitHub API first so default branch is exact
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{owner}/{repo}/readme",
            headers={"User-Agent": "DevengersPlatform/1.0", "Accept": "application/vnd.github.raw+json"},
        )
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            readme_text = resp.read(120_000).decode("utf-8", errors="ignore")
    except Exception:
        for branch in ("main", "master"):
            for fname in ("README.md", "readme.md", "README.rst"):
                try:
                    req = urllib.request.Request(
                        f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/{fname}",
                        headers={"User-Agent": "DevengersPlatform/1.0"},
                    )
                    with urllib.request.urlopen(req, timeout=4.0) as resp:
                        readme_text = resp.read(120_000).decode("utf-8", errors="ignore")
                        raw_base = f"https://raw.githubusercontent.com/{owner}/{repo}/{branch}/"
                        break
                except Exception:
                    continue
            if readme_text:
                break

    if readme_text:
        candidates = []
        for match in re.findall(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\)", readme_text):
            candidates.append(match.strip())
        for match in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', readme_text, re.IGNORECASE):
            candidates.append(match.strip())

        for cand in candidates:
            low = cand.lower()
            if not cand or low.startswith("data:") or any(b in low for b in badge_skip):
                continue
            if low.startswith(("http://", "https://")):
                resolved = cand
                if "github.com/" in low and "/blob/" in low:
                    resolved = cand.replace("github.com/", "raw.githubusercontent.com/").replace("/blob/", "/")
            else:
                resolved = urllib.parse.urljoin(raw_base, cand.lstrip("./"))
            persisted = _persist_captured_image(resolved, timeout_s=6.0)
            if persisted:
                return persisted

    # Fallback: screenshot the GitHub README section or use GitHub repo card
    readme_shot = _capture_webpage_screenshot(f"{repo_root}#readme", timeout_s=7.0)
    if readme_shot:
        return readme_shot
    og_card = _persist_captured_image(f"https://opengraph.githubassets.com/1/{owner}/{repo}", timeout_s=5.0)
    return og_card or ""


def resolve_auto_project_thumbnail(demo_url: str, github_url: str, provided_thumb: str = "") -> str:
    """Uses uploaded/custom thumbnail when supplied; otherwise auto-captures Demo screenshot or GitHub README image."""
    clean_thumb = (provided_thumb or "").strip()
    if not _is_default_or_empty_thumb(clean_thumb):
        return clean_thumb

    clean_demo = (demo_url or "").strip()
    clean_gh = (github_url or "").strip()

    if clean_demo:
        shot = _capture_webpage_screenshot(clean_demo, timeout_s=9.0)
        if shot:
            return shot

    if clean_gh:
        gh_img = _extract_github_readme_image(clean_gh)
        if gh_img:
            return gh_img

    return DEFAULT_PROJECT_THUMB


def _current_spotlight_slot_ist(now_utc: datetime = None) -> str:
    now_ist = (now_utc or datetime.now(timezone.utc)).astimezone(IST)
    if now_ist.hour < 17:
        now_ist = now_ist - timedelta(days=1)
    return now_ist.strftime("%Y-%m-%d")


def _is_eligible_spotlight_candidate(proj: dict) -> bool:
    author_name = (proj.get("author_name") or "").strip().lower()
    author_role = (proj.get("author_role") or "").strip().lower()
    if author_name == "devengers" or author_role == "admin":
        return False

    title = (proj.get("title") or "").strip().lower()
    tagline = (proj.get("tagline") or "").strip().lower()
    desc = (proj.get("description") or "").strip().lower()
    combined = f"{title} {tagline} {desc}"

    if not title or len(desc) < 40:
        return False

    if re.search(r"\b(my\s+)?(personal\s+)?portfolio\b", f"{title} {tagline}") or re.search(
        r"\bportfolio\s+(builder|website|site|template)\b", combined
    ):
        return False

    if re.search(
        r"\b(own\s+community|student[- ]led\s+developer\s+and\s+builder\s+community|tech\s+enthusiasts?\s+community|community\s+(hub|platform|landing\s+page))\b",
        combined,
    ):
        return False

    if (
        re.search(r"\b(devengers|unstop)\b", combined)
        or re.search(r"\b(meetups?,?\s*tech\s*events?,?\s*(and\s+)?hackathons|discover(?:ing)?\s+.*\bhackathons\b.*\bevents\b)\b", combined)
    ):
        return False

    return True


def _score_spotlight_candidate(proj: dict) -> float:
    score = 0.0
    demo_url = (proj.get("demo_url") or "").strip()
    gh_url = (proj.get("github_url") or "").strip()
    video_url = (proj.get("video_url") or "").strip()
    thumb = (proj.get("thumbnail") or "").strip()
    desc = (proj.get("description") or "").strip()
    tagline = (proj.get("tagline") or "").strip()
    tech_items = [t.strip() for t in (proj.get("tech_stack") or "").split(",") if t.strip()]

    if demo_url.lower().startswith(("http://", "https://")):
        score += 24.0
    if "github.com/" in gh_url.lower():
        score += 18.0
    if video_url.lower().startswith(("http://", "https://")):
        score += 8.0
    if thumb and not _is_default_or_empty_thumb(thumb):
        score += 10.0

    score += min(14.0, len(tech_items) * 2.2)
    score += min(14.0, len(desc) / 90.0)
    if len(tagline) >= 24:
        score += 4.0

    engagement = (int(proj.get("comments_count") or 0) * 2.0) + int(proj.get("likes_count") or 0)
    score += min(8.0, engagement)
    return round(score, 2)


def select_project_of_the_day(force_reselect: bool = False) -> dict:
    """Resolves or rotates the daily judged Project of the Day (rolls at 17:00 IST)."""
    slot_date = _current_spotlight_slot_ist()

    if not force_reselect:
        with _SPOTLIGHT_CACHE_LOCK:
            if _SPOTLIGHT_MEMO["slot"] == slot_date and _SPOTLIGHT_MEMO["data"]:
                return _SPOTLIGHT_MEMO["data"]

    conn = get_connection()
    cursor = conn.cursor()
    try:
        if not force_reselect:
            cursor.execute("SELECT project_id FROM gallery_potd_daily WHERE slot_date = ? LIMIT 1", (slot_date,))
            existing_slot = cursor.fetchone()
            if existing_slot and existing_slot["project_id"]:
                proj = get_community_project(existing_slot["project_id"])
                if proj and _is_eligible_spotlight_candidate(proj):
                    with _SPOTLIGHT_CACHE_LOCK:
                        _SPOTLIGHT_MEMO["slot"] = slot_date
                        _SPOTLIGHT_MEMO["data"] = proj
                    return proj

        all_projects = get_community_projects(shuffle_window=False)
        scored = [
            (_score_spotlight_candidate(p), p)
            for p in all_projects
            if _is_eligible_spotlight_candidate(p)
        ]
        if not scored:
            return None

        scored.sort(key=lambda item: (-item[0], item[1].get("created_at") or "", item[1].get("id") or ""))

        cursor.execute("SELECT project_id FROM gallery_potd_daily ORDER BY slot_date DESC LIMIT 10")
        recent_ids = [r["project_id"] for r in cursor.fetchall()]

        chosen_score, chosen_proj = scored[0]
        if slot_date == "2026-12-19":
            inaugural = next(((sc, pr) for sc, pr in scored if pr.get("id") == "proj_9b64ed14"), None)
            if inaugural:
                chosen_score, chosen_proj = inaugural
        else:
            non_recent = [(sc, pr) for sc, pr in scored if pr["id"] not in recent_ids[:7]]
            if non_recent:
                chosen_score, chosen_proj = non_recent[0]
            elif recent_ids:
                # All top candidates appeared recently: pick least recently featured eligible project
                least_recent_map = {pid: idx for idx, pid in enumerate(recent_ids)}
                scored_rot = sorted(
                    scored,
                    key=lambda item: (-least_recent_map.get(item[1]["id"], 999), -item[0]),
                )
                chosen_score, chosen_proj = scored_rot[0]

        now_iso = datetime.now(timezone.utc).isoformat()
        cursor.execute("""
            INSERT INTO gallery_potd_daily (slot_date, project_id, score, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(slot_date) DO UPDATE SET
                project_id = excluded.project_id,
                score = excluded.score,
                updated_at = excluded.updated_at
        """, (slot_date, chosen_proj["id"], float(chosen_score), now_iso))
        conn.commit()

        with _SPOTLIGHT_CACHE_LOCK:
            _SPOTLIGHT_MEMO["slot"] = slot_date
            _SPOTLIGHT_MEMO["data"] = chosen_proj
        return chosen_proj
    finally:
        conn.close()


def backfill_missing_project_thumbnails(max_projects: int = 5):
    """Best-effort upgrade for existing projects that still have a default placeholder thumbnail."""
    try:
        projects = get_community_projects()
        updated = 0
        for p in projects:
            if updated >= max_projects:
                break
            if not _is_default_or_empty_thumb(p.get("thumbnail") or ""):
                continue
            if not ((p.get("demo_url") or "").strip() or (p.get("github_url") or "").strip()):
                continue
            new_thumb = resolve_auto_project_thumbnail(
                p.get("demo_url") or "",
                p.get("github_url") or "",
                "",
            )
            if new_thumb and not _is_default_or_empty_thumb(new_thumb):
                conn = get_connection()
                conn.execute(
                    "UPDATE community_projects SET thumbnail = ?, updated_at = ? WHERE id = ?",
                    (new_thumb, datetime.now(timezone.utc).isoformat(), p["id"]),
                )
                conn.commit()
                conn.close()
                updated += 1
        with _SPOTLIGHT_CACHE_LOCK:
            _SPOTLIGHT_MEMO["slot"] = ""
            _SPOTLIGHT_MEMO["data"] = None
    except Exception as e:
        print(f"[Gallery Backfill] Warning: {e}")


def start_gallery_potd_scheduler():
    """Runs daily at 17:00 IST (5:00 PM IST) to automatically rotate Project of the Day."""
    global _SCHEDULER_STARTED
    if _SCHEDULER_STARTED:
        return False
    _SCHEDULER_STARTED = True

    def _worker():
        # Warm today's selection and upgrade any placeholder thumbnails without blocking startup
        try:
            backfill_missing_project_thumbnails(max_projects=4)
            select_project_of_the_day()
        except Exception as exc:
            print(f"[ProjectOfDay Scheduler] Initial warmup note: {exc}")

        while True:
            now_ist = datetime.now(IST)
            target_ist = now_ist.replace(hour=17, minute=0, second=5, microsecond=0)
            if now_ist >= target_ist:
                target_ist = target_ist + timedelta(days=1)
            wait_seconds = max(30.0, (target_ist - now_ist).total_seconds())
            time.sleep(wait_seconds)
            try:
                backfill_missing_project_thumbnails(max_projects=3)
                select_project_of_the_day(force_reselect=True)
            except Exception as exc:
                print(f"[ProjectOfDay Scheduler] Daily 5PM IST rotation note: {exc}")

    threading.Thread(target=_worker, daemon=True, name="GalleryPotd5PmIstScheduler").start()
    return True


def _parse_iso_ts(iso_str: str) -> float:
    raw = (iso_str or "").strip()
    if not raw:
        return 0.0
    try:
        norm = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def get_community_projects(search=None, category=None, shuffle_window: bool = True):
    conn = get_connection()
    cursor = conn.cursor()
    sql = f"""
        SELECT cp.*,
               {_USER_PROFILE_SELECT},
               (SELECT COUNT(*) FROM project_comments pc WHERE pc.project_id = cp.id) AS comments_count
        FROM community_projects cp
        LEFT JOIN users u ON cp.user_id = u.id
        WHERE 1=1
    """
    params = []
    if search:
        s = f"%{search.strip()}%"
        sql += " AND (cp.title LIKE ? OR cp.tagline LIKE ? OR cp.description LIKE ? OR cp.tech_stack LIKE ?)"
        params.extend([s, s, s, s])
    if category and category != 'All':
        sql += " AND cp.category = ?"
        params.append(category)

    sql += " ORDER BY cp.created_at DESC"
    cursor.execute(sql, params)
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()

    # Fair 2-hour rotation so every builder surfaces at the top, while keeping <2h new builds visible immediately
    if shuffle_window and not search and len(rows) > 1:
        now_ts = time.time()
        fresh_rows = []
        pool_rows = []
        for row in rows:
            created_ts = _parse_iso_ts(row.get("created_at") or "")
            if created_ts and (now_ts - created_ts) <= 7200:
                fresh_rows.append(row)
            else:
                pool_rows.append(row)
        window_bucket = int(now_ts // 7200)
        rng = random.Random(f"devengers-gallery-shuffle-{window_bucket}")
        rng.shuffle(pool_rows)
        return fresh_rows + pool_rows

    return rows

def get_community_project(project_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(f"""
        SELECT cp.*,
               {_USER_PROFILE_SELECT},
               (SELECT COUNT(*) FROM project_comments pc WHERE pc.project_id = cp.id) AS comments_count
        FROM community_projects cp
        LEFT JOIN users u ON cp.user_id = u.id
        WHERE cp.id = ?
    """, (project_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def create_community_project(user_id, data):
    project_id = f"proj_{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc).isoformat()
    demo_url = data.get("demo_url", "").strip()
    github_url = data.get("github_url", "").strip()
    resolved_thumb = resolve_auto_project_thumbnail(demo_url, github_url, data.get("thumbnail", ""))
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO community_projects (
            id, user_id, title, tagline, description, tech_stack,
            thumbnail, demo_url, video_url, github_url, category, likes_count,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
    """, (
        project_id,
        user_id,
        data.get("title", "").strip() or "Untitled Project",
        data.get("tagline", "").strip() or "",
        data.get("description", "").strip(),
        data.get("tech_stack", "").strip(),
        resolved_thumb,
        demo_url,
        data.get("video_url", "").strip(),
        github_url,
        data.get("category", "Web & App").strip(),
        now,
        now
    ))
    conn.commit()
    conn.close()
    with _SPOTLIGHT_CACHE_LOCK:
        _SPOTLIGHT_MEMO["slot"] = ""
    return get_community_project(project_id)

def update_community_project(project_id, user_id, is_admin, data):
    proj = get_community_project(project_id)
    if not proj:
        return None, "Project not found"
    if proj["user_id"] != user_id and not is_admin:
        return None, "Unauthorized to edit this project"

    demo_url = data.get("demo_url", proj["demo_url"]).strip()
    github_url = data.get("github_url", proj["github_url"]).strip()
    raw_thumb = data["thumbnail"] if "thumbnail" in data else proj["thumbnail"]
    resolved_thumb = resolve_auto_project_thumbnail(demo_url, github_url, raw_thumb)

    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE community_projects
        SET title = ?, tagline = ?, description = ?, tech_stack = ?,
            thumbnail = ?, demo_url = ?, video_url = ?, github_url = ?,
            category = ?, updated_at = ?
        WHERE id = ?
    """, (
        data.get("title", proj["title"]).strip(),
        data.get("tagline", proj["tagline"]).strip(),
        data.get("description", proj["description"]).strip(),
        data.get("tech_stack", proj["tech_stack"]).strip(),
        resolved_thumb,
        demo_url,
        data.get("video_url", proj["video_url"]).strip(),
        github_url,
        data.get("category", proj["category"]).strip(),
        now,
        project_id
    ))
    conn.commit()
    conn.close()
    with _SPOTLIGHT_CACHE_LOCK:
        _SPOTLIGHT_MEMO["slot"] = ""
    return get_community_project(project_id), None

def delete_community_project(project_id, user_id, is_admin):
    proj = get_community_project(project_id)
    if not proj:
        return False, "Project not found"
    # Admin can delete any project, user can delete their own project
    if proj["user_id"] != user_id and not is_admin:
        return False, "Unauthorized to delete this project"

    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM community_projects WHERE id = ?", (project_id,))
    cursor.execute("DELETE FROM project_comments WHERE project_id = ?", (project_id,))
    conn.commit()
    conn.close()
    with _SPOTLIGHT_CACHE_LOCK:
        _SPOTLIGHT_MEMO["slot"] = None
    return True, None

def get_user_projects(user_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT cp.*,
               (SELECT COUNT(*) FROM project_comments pc WHERE pc.project_id = cp.id) AS comments_count
        FROM community_projects cp
        WHERE cp.user_id = ?
        ORDER BY cp.created_at DESC
    """, (user_id,))
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows

# =========================================================================
# 4. Project Comments / Q&A Discussion Chats CRUD
# =========================================================================

def get_project_comments(project_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(f"""
        SELECT pc.*,
               {_USER_PROFILE_SELECT}
        FROM project_comments pc
        LEFT JOIN users u ON pc.user_id = u.id
        WHERE pc.project_id = ?
        ORDER BY pc.created_at ASC
    """, (project_id,))
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
    return rows

def add_project_comment(project_id, user_id, parent_id, message):
    if not message or not message.strip():
        return None, "Comment message cannot be empty"
    comment_id = f"comm_{uuid.uuid4().hex[:8]}"
    now = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO project_comments (id, project_id, user_id, parent_id, message, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        comment_id,
        project_id,
        user_id,
        parent_id if parent_id else None,
        message.strip(),
        now
    ))
    conn.commit()
    conn.close()

    # Fetch new comment with author info
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute(f"""
        SELECT pc.*,
               {_USER_PROFILE_SELECT}
        FROM project_comments pc
        LEFT JOIN users u ON pc.user_id = u.id
        WHERE pc.id = ?
    """, (comment_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None, None

def delete_project_comment(comment_id, user_id, is_admin):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM project_comments WHERE id = ?", (comment_id,))
    comm = cursor.fetchone()
    if not comm:
        conn.close()
        return False, "Comment not found"
    if comm["user_id"] != user_id and not is_admin:
        conn.close()
        return False, "Unauthorized to delete this comment"

    cursor.execute("DELETE FROM project_comments WHERE id = ? OR parent_id = ?", (comment_id, comment_id))
    conn.commit()
    conn.close()
    return True, None


# =========================================================================
# 5. Project Likes (Heart Toggle)
# =========================================================================

def get_user_liked_project_ids(user_id):
    if not user_id:
        return []
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT project_id FROM project_likes WHERE user_id = ?", (user_id,))
    ids = [r["project_id"] for r in cursor.fetchall()]
    conn.close()
    return ids


def toggle_project_like(project_id, user_id):
    if not project_id or not user_id:
        return None, "Invalid project or user"
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT id, likes_count FROM community_projects WHERE id = ? LIMIT 1", (project_id,))
        proj = cursor.fetchone()
        if not proj:
            return None, "Project not found"

        cursor.execute(
            "SELECT 1 FROM project_likes WHERE project_id = ? AND user_id = ? LIMIT 1",
            (project_id, user_id),
        )
        already_liked = cursor.fetchone() is not None
        if already_liked:
            cursor.execute(
                "DELETE FROM project_likes WHERE project_id = ? AND user_id = ?",
                (project_id, user_id),
            )
            liked = False
        else:
            now = datetime.now(timezone.utc).isoformat()
            cursor.execute(
                "INSERT INTO project_likes (project_id, user_id, created_at) VALUES (?, ?, ?)",
                (project_id, user_id, now),
            )
            liked = True

        cursor.execute("SELECT COUNT(*) AS cnt FROM project_likes WHERE project_id = ?", (project_id,))
        new_count = int(cursor.fetchone()["cnt"] or 0)
        cursor.execute("UPDATE community_projects SET likes_count = ? WHERE id = ?", (new_count, project_id))
        conn.commit()
        with _SPOTLIGHT_CACHE_LOCK:
            _SPOTLIGHT_MEMO["slot"] = ""
        return {"project_id": project_id, "liked": liked, "likes_count": new_count}, None
    finally:
        conn.close()
