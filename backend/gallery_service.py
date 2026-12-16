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
import uuid
from datetime import datetime, timezone

from db import get_connection, DB_PATH
SERVICE_DIR = os.path.dirname(os.path.abspath(__file__))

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

    cursor.execute("CREATE INDEX IF NOT EXISTS idx_posters_order ON gallery_posters(order_index);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_prev_events_order ON previous_events(order_index);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_comm_proj_user ON community_projects(user_id);")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_proj_comments ON project_comments(project_id);")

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
                "Assest/events/hack-devengers-30.png",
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
                "Assest/hub/poster-refer-rank.jpg",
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
                "Assest/hub/poster-webhurry.jpg",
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
                "Assest/hub/poster-hackathons.jpg",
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
                "Assest/hub/poster-campus.jpg",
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
                "Assest/hub/poster-dsa.jpg",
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
                "Assest/hub/banner-certificates-showcase.jpg",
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
                "Assest/events/dsa-war-2026-16x9.jpg",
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
                "Assest/events/chatgpt-ai-quizoff-16x9.jpg",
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
                "Assest/events/shinchan-hackathon-16x9.jpg",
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
                "Assest/events/gemini-quizwar-2026-16x9.jpg",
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
                "Assest/events/hack-devengers-20.png",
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
                "Assest/events/codecraft-2026-16x9.jpg",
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
                "Assest/events/eureka-devengers-16x9.jpg",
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
                "Assest/events/know-your-india-2026-16x9.jpg",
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
                "Assest/events/hack-devengers-10-16x9.jpg",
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
                "Assest/events/devquest-20-16x9.jpg",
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
                "Assest/events/promptwars-2026-16x9.jpg",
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
                "Assest/events/devquest-2026-16x9.jpg",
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

def get_posters(only_active=False):
    conn = get_connection()
    cursor = conn.cursor()
    if only_active:
        cursor.execute("SELECT * FROM gallery_posters WHERE is_active = 1 ORDER BY order_index ASC, created_at DESC")
    else:
        cursor.execute("SELECT * FROM gallery_posters ORDER BY order_index ASC, created_at DESC")
    rows = [dict(r) for r in cursor.fetchall()]
    conn.close()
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
# 3. Community Projects CRUD
# =========================================================================

def get_community_projects(search=None, category=None):
    conn = get_connection()
    cursor = conn.cursor()
    sql = """
        SELECT cp.*,
               u.name AS author_name,
               u.email AS author_email,
               u.avatar_emoji AS author_emoji,
               u.avatar_url AS author_avatar,
               u.role AS author_role,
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
    return rows

def get_community_project(project_id):
    conn = get_connection()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT cp.*,
               u.name AS author_name,
               u.email AS author_email,
               u.avatar_emoji AS author_emoji,
               u.avatar_url AS author_avatar,
               u.role AS author_role,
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
        data.get("thumbnail", "").strip(),
        data.get("demo_url", "").strip(),
        data.get("video_url", "").strip(),
        data.get("github_url", "").strip(),
        data.get("category", "Web & App").strip(),
        now,
        now
    ))
    conn.commit()
    conn.close()
    return get_community_project(project_id)

def update_community_project(project_id, user_id, is_admin, data):
    proj = get_community_project(project_id)
    if not proj:
        return None, "Project not found"
    if proj["user_id"] != user_id and not is_admin:
        return None, "Unauthorized to edit this project"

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
        data.get("thumbnail", proj["thumbnail"]).strip(),
        data.get("demo_url", proj["demo_url"]).strip(),
        data.get("video_url", proj["video_url"]).strip(),
        data.get("github_url", proj["github_url"]).strip(),
        data.get("category", proj["category"]).strip(),
        now,
        project_id
    ))
    conn.commit()
    conn.close()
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
    cursor.execute("""
        SELECT pc.*,
               u.name AS author_name,
               u.email AS author_email,
               u.avatar_emoji AS author_emoji,
               u.avatar_url AS author_avatar,
               u.role AS author_role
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
    cursor.execute("""
        SELECT pc.*,
               u.name AS author_name,
               u.email AS author_email,
               u.avatar_emoji AS author_emoji,
               u.avatar_url AS author_avatar,
               u.role AS author_role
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
