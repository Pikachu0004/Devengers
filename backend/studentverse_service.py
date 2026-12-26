"""
StudentVerse (Campus Buzz) & Public LinkedIn-Style Profile Service.

Designed specifically to stay ultra-lightweight on Render Free + Turso:
- Strict pagination (limit <= 30) on feeds, replies, polls, and people directory.
- Short in-memory TTL cache for trending hashtags & college buzz aggregations.
- Reputation rewards meaningful participation (helpful answers, accepted solutions,
  consistent learning streaks, weekly challenges), never raw spam or likes alone.
- Built-in moderation filter for anonymous feedback & public posts.
"""

import json
import re
import time
import uuid
from datetime import datetime, timezone
from db import get_connection

_CACHE = {}
_CACHE_TTL_SEC = 60

_BAD_WORDS = (
    'spam', 'scam', 'phishing', 'nude', 'porn', 'xxx', 'suicide', 'kill yourself',
    'hate speech', 'slur', 'terrorist', 'drug dealer', 'hack password', 'ddos',
)

DEFAULT_AVATAR_PRESETS = {
    **{f'avatar-{i:02d}': f'Assets/avatars/avatar-{i:02d}.webp' for i in range(1, 16)},
    'default-guest': 'Assets/avatars/default-guest.webp',
}


def _now_iso():
    return datetime.now(timezone.utc).isoformat()


def _cache_get(key):
    item = _CACHE.get(key)
    if not item:
        return None
    ts, val = item
    if time.time() - ts > _CACHE_TTL_SEC:
        _CACHE.pop(key, None)
        return None
    return val


def _cache_set(key, val):
    if len(_CACHE) > 64:
        _CACHE.clear()
    _CACHE[key] = (time.time(), val)


_PEOPLE_CACHE = {}
_PEOPLE_CACHE_TTL_SEC = 45
_PROFILE_CACHE = {}
_PROFILE_CACHE_TTL_SEC = 30


def _invalidate_cache():
    _CACHE.clear()
    _PEOPLE_CACHE.clear()
    _PROFILE_CACHE.clear()


def _sanitize_text(val, max_len=2000):
    s = str(val or '').strip()
    s = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', s)
    return s[:max_len]


def _extract_tags(text, explicit_tags=''):
    found = set()
    for t in re.findall(r'#([A-Za-z0-9_]{2,28})', str(text or '')):
        found.add(t)
    for part in str(explicit_tags or '').split(','):
        cleaned = re.sub(r'[^A-Za-z0-9_]', '', part.strip().lstrip('#'))
        if 2 <= len(cleaned) <= 28:
            found.add(cleaned)
    return sorted(found)[:6]


def _moderate_text(text):
    lower = str(text or '').lower()
    if re.search(r'(https?://\S+){3,}', lower):
        return True, 'Multiple external links detected'
    for w in _BAD_WORDS:
        if w in lower:
            return True, 'Flagged for moderation review'
    return False, ''


def _count_words(text):
    words = [w for w in re.split(r'\s+', str(text or '').strip()) if w]
    return len(words)


def _safe_json_list(raw, default=None):
    if default is None:
        default = []
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw or '[]')
        return parsed if isinstance(parsed, list) else default
    except Exception:
        return default


def init_studentverse_tables():
    conn = get_connection()
    cur = conn.cursor()

    # Extend users table safely for LinkedIn-style profiles & StudentVerse reputation
    try:
        cur.execute("PRAGMA table_info(users);")
        existing = {row['name'].lower() for row in cur.fetchall()}
    except Exception:
        existing = set()

    extra_user_cols = [
        ('banner_url', 'TEXT', "''"),
        ('tagline', 'TEXT', "''"),
        ('bio', 'TEXT', "''"),
        ('avatar_preset', 'TEXT', "''"),
        ('experience_json', 'TEXT', "'[]'"),
        ('education_json', 'TEXT', "'[]'"),
        ('achievements_json', 'TEXT', "'[]'"),
        ('certifications_json', 'TEXT', "'[]'"),
        ('reputation_points', 'INTEGER', "0"),
        ('profile_verified', 'INTEGER', "0"),
    ]
    for col, col_type, col_default in extra_user_cols:
        if not existing or col.lower() not in existing:
            try:
                cur.execute(f"ALTER TABLE users ADD COLUMN {col} {col_type} DEFAULT {col_default};")
            except Exception:
                pass

    # Safe engagement columns on sv_posts for LinkedIn-style viral ranking
    try:
        cur.execute("PRAGMA table_info(sv_posts);")
        existing_post_cols = {row['name'].lower() for row in cur.fetchall()}
    except Exception:
        existing_post_cols = set()
    for col, col_type, col_default in [
        ('views_count', 'INTEGER', '1'),
        ('viral_score', 'REAL', '0'),
        ('reach_tier', 'TEXT', "'normal'"),
    ]:
        if existing_post_cols and col.lower() not in existing_post_cols:
            try:
                cur.execute(f"ALTER TABLE sv_posts ADD COLUMN {col} {col_type} DEFAULT {col_default};")
            except Exception:
                pass

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sv_posts (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            author_name TEXT NOT NULL,
            author_avatar TEXT DEFAULT '',
            author_college TEXT DEFAULT '',
            author_tagline TEXT DEFAULT '',
            post_type TEXT NOT NULL DEFAULT 'discussion',
            title TEXT DEFAULT '',
            body TEXT NOT NULL,
            tags TEXT DEFAULT '',
            college TEXT DEFAULT '',
            is_anonymous INTEGER DEFAULT 0,
            is_flagged INTEGER DEFAULT 0,
            moderation_note TEXT DEFAULT '',
            status TEXT DEFAULT 'published',
            helpful_count INTEGER DEFAULT 0,
            reply_count INTEGER DEFAULT 0,
            accepted_reply_id TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            views_count INTEGER DEFAULT 1,
            viral_score REAL DEFAULT 0,
            reach_tier TEXT DEFAULT 'normal'
        )
    """)
    try:
        cur.execute("PRAGMA table_info(sv_posts)")
        _cols = {r[1] for r in cur.fetchall()}
        for _cname, _cdef in [('views_count', 'INTEGER DEFAULT 1'), ('viral_score', 'REAL DEFAULT 0'), ('reach_tier', "TEXT DEFAULT 'normal'")]:
            if _cname not in _cols:
                cur.execute(f"ALTER TABLE sv_posts ADD COLUMN {_cname} {_cdef}")
    except Exception:
        pass

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sv_replies (
            id TEXT PRIMARY KEY,
            post_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            author_name TEXT NOT NULL,
            author_avatar TEXT DEFAULT '',
            author_college TEXT DEFAULT '',
            body TEXT NOT NULL,
            is_accepted INTEGER DEFAULT 0,
            helpful_count INTEGER DEFAULT 0,
            created_at TEXT NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sv_helpful_votes (
            id TEXT PRIMARY KEY,
            target_type TEXT NOT NULL,
            target_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(target_type, target_id, user_id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sv_polls (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            author_name TEXT NOT NULL,
            college TEXT DEFAULT '',
            question TEXT NOT NULL,
            options_json TEXT NOT NULL,
            total_votes INTEGER DEFAULT 0,
            status TEXT DEFAULT 'active',
            created_at TEXT NOT NULL
        )
    """)

    # Auto-clean any duplicate polls posted by the same user on the same day (1 poll/user/day rule)
    try:
        dedupe_daily_polls_cur(cur)
    except Exception:
        pass

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sv_poll_votes (
            id TEXT PRIMARY KEY,
            poll_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            option_index INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(poll_id, user_id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sv_challenges (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            tag TEXT NOT NULL,
            points_reward INTEGER DEFAULT 15,
            ends_at TEXT NOT NULL,
            participant_count INTEGER DEFAULT 0,
            status TEXT DEFAULT 'active',
            created_at TEXT NOT NULL
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sv_challenge_entries (
            id TEXT PRIMARY KEY,
            challenge_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            note TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE(challenge_id, user_id)
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS sv_reputation_log (
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            points INTEGER NOT NULL,
            reason TEXT NOT NULL,
            ref_id TEXT DEFAULT '',
            created_at TEXT NOT NULL
        )
    """)

    # Helpful indexes for fast paginated queries on Turso/SQLite
    for idx_sql in [
        "CREATE INDEX IF NOT EXISTS idx_sv_posts_created ON sv_posts(status, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_sv_posts_type ON sv_posts(status, post_type, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_sv_posts_college ON sv_posts(status, college, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_sv_posts_user ON sv_posts(user_id, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_sv_replies_post ON sv_replies(post_id, created_at ASC)",
        "CREATE INDEX IF NOT EXISTS idx_sv_rep_user ON sv_reputation_log(user_id, created_at DESC)",
    ]:
        try:
            cur.execute(idx_sql)
        except Exception:
            pass

    # Seed lightweight initial challenges & one poll if empty
    try:
        cur.execute("SELECT COUNT(*) AS cnt FROM sv_challenges")
        if (cur.fetchone()['cnt'] or 0) == 0:
            now = _now_iso()
            seed_challenges = [
                ('chal_100days_week', '7-Day Code Consistency Sprint', 'Ship one small commit, DSA solve, or learning note every day this week and post your progress update.', '100DaysOfCode', 20, '2027-01-31T23:59:59+00:00'),
                ('chal_doubt_helper', 'Doubt Solver Badge', 'Help 3 fellow students in Doubt Exchange with clear explanations, code snippets, or debugging hints.', 'DoubtExchange', 25, '2027-01-31T23:59:59+00:00'),
                ('chal_build_weekend', 'Weekend Mini-Build Challenge', 'Build and share a useful campus utility, CLI tool, or AI demo in the Gallery and StudentVerse feed.', 'WebDevelopment', 30, '2027-01-31T23:59:59+00:00'),
            ]
            for cid, title, desc, tag, pts, ends in seed_challenges:
                cur.execute(
                    "INSERT OR IGNORE INTO sv_challenges (id, title, description, tag, points_reward, ends_at, participant_count, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 0, 'active', ?)",
                    (cid, title, desc, tag, pts, ends, now)
                )
    except Exception:
        pass

    try:
        cur.execute("SELECT COUNT(*) AS cnt FROM sv_polls")
        if (cur.fetchone()['cnt'] or 0) == 0:
            now = _now_iso()
            opts = json.dumps([
                {"label": "DSA & LeetCode Grinding", "votes": 18},
                {"label": "Full-Stack / Hackathons", "votes": 24},
                {"label": "AI / ML & LLM Projects", "votes": 31},
                {"label": "Placement Prep & Core CS", "votes": 14},
            ])
            cur.execute(
                "INSERT OR IGNORE INTO sv_polls (id, user_id, author_name, college, question, options_json, total_votes, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'active', ?)",
                ('poll_focus_2026', 'system', 'Devengers Community', 'All Colleges', 'What is your main focus this semester?', opts, 87, now)
            )
    except Exception:
        pass

    conn.commit()
    conn.close()


def award_reputation(user_id, points, reason, ref_id=''):
    """Reputation points system retired — kept as a no-op for caller compatibility."""
    return None


def _user_row_to_public_card(r):
    d = dict(r)
    bio = str(d.get('bio') or '').strip()
    word_count = _count_words(bio)
    return {
        "id": d.get('id'),
        "name": d.get('name') or 'Student Developer',
        "avatar_url": d.get('avatar_url') or DEFAULT_AVATAR_PRESETS.get(d.get('avatar_preset') or '', ''),
        "banner_url": d.get('banner_url') or '',
        "tagline": d.get('tagline') or d.get('target_role') or 'Student Developer • Devengers',
        "college_name": d.get('college_name') or 'Engineering Institute',
        "grad_year": d.get('grad_year') or '2027',
        "branch": d.get('branch') or '',
        "course": d.get('course') or '',
        "user_type": d.get('user_type') or 'student',
        "company_name": d.get('company_name') or '',
        "job_title": d.get('job_title') or '',
        "skills": [s.strip() for s in str(d.get('skills') or '').split(',') if s.strip()][:12],
        "streak_count": int(d.get('streak_count') or 0),
        "reputation_points": 0,
        "profile_verified": bool(d.get('profile_verified')) or (0 < word_count <= 170),
    }


def get_public_profile(user_id):
    if not user_id:
        return None
    cached_p = _PROFILE_CACHE.get(user_id)
    if cached_p and (time.time() - cached_p[0]) < _PROFILE_CACHE_TTL_SEC:
        return cached_p[1]
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT id, name, avatar_url, avatar_preset, banner_url, tagline, bio,
                   college_name, grad_year, branch, course, user_type,
                   company_name, job_title, experience_years, target_role,
                   github_handle, leetcode_handle, linkedin_url, portfolio_url, twitter_handle,
                   skills, streak_count, questions_solved_total, reputation_points,
                   profile_verified, experience_json, education_json, achievements_json,
                   certifications_json, created_at
            FROM users WHERE id = ?
        """, (user_id,))
        row = cur.fetchone()
        if not row:
            return None
        d = dict(row)
        bio = str(d.get('bio') or '').strip()
        wc = _count_words(bio)

        # Fetch recent public posts by this user (exclude anonymous!)
        cur.execute("""
            SELECT id, post_type, title, body, tags, helpful_count, reply_count, created_at
            FROM sv_posts
            WHERE user_id = ? AND is_anonymous = 0 AND status = 'published'
            ORDER BY created_at DESC LIMIT 10
        """, (user_id,))
        posts = [dict(p) for p in cur.fetchall()]

        # Fetch community gallery projects authored by this user
        projects = []
        try:
            cur.execute("""
                SELECT id, title, tagline, thumbnail AS thumbnail_url, thumbnail, category, demo_url, github_url, likes_count, created_at
                FROM community_projects
                WHERE user_id = ?
                ORDER BY created_at DESC LIMIT 12
            """, (user_id,))
            projects = [dict(pr) for pr in cur.fetchall()]
        except Exception:
            projects = []

        # Fetch live dashboard stats: posts, followers, DSA solved, courses completed, badges
        cur.execute("SELECT COUNT(*) AS cnt FROM sv_replies WHERE user_id = ? AND is_accepted = 1", (user_id,))
        accepted_answers = int((cur.fetchone()['cnt'] or 0))
        cur.execute("SELECT COUNT(*) AS cnt FROM sv_posts WHERE user_id = ? AND is_anonymous = 0 AND status = 'published'", (user_id,))
        total_posts = int((cur.fetchone()['cnt'] or 0))

        followers_count = 0
        try:
            _ensure_follows_table(cur)
            cur.execute("SELECT COUNT(*) FROM sv_follows WHERE following_id = ?", (user_id,))
            followers_count = int((cur.fetchone() or [0])[0])
        except Exception:
            followers_count = 0

        courses_completed = 0
        try:
            cur.execute("SELECT COUNT(*) FROM user_course_progress WHERE user_id = ?", (user_id,))
            courses_completed = int((cur.fetchone() or [0])[0])
        except Exception:
            courses_completed = 0

        dsa_solved_count = int(d.get('questions_solved_total') or 0)
        try:
            cur.execute("SELECT COUNT(*) FROM user_dsa_progress WHERE user_id = ? AND status = 'solved'", (user_id,))
            dsa_live = int((cur.fetchone() or [0])[0])
            dsa_solved_count = max(dsa_solved_count, dsa_live)
        except Exception:
            pass

        # Compute DevCircle 7-day post streak badges
        badges_count = 0
        post_streak = 0
        try:
            cur.execute("SELECT created_at FROM sv_posts WHERE user_id = ? AND is_anonymous = 0 AND status = 'published' ORDER BY created_at DESC", (user_id,))
            date_set = {str(r[0])[:10] for r in cur.fetchall() if r[0]}
            from datetime import timedelta
            cursor_dt = datetime.now(timezone.utc).date()
            if cursor_dt.isoformat() not in date_set:
                cursor_dt = cursor_dt - timedelta(days=1)
            while cursor_dt.isoformat() in date_set:
                post_streak += 1
                cursor_dt = cursor_dt - timedelta(days=1)
            badges_count = post_streak // 7
        except Exception:
            pass

        profile_obj = {
            "id": d.get('id'),
            "name": d.get('name') or 'Student Developer',
            "avatar_url": d.get('avatar_url') or DEFAULT_AVATAR_PRESETS.get(d.get('avatar_preset') or '', ''),
            "avatar_preset": d.get('avatar_preset') or '',
            "banner_url": d.get('banner_url') or '',
            "tagline": d.get('tagline') or d.get('target_role') or 'Student Developer',
            "bio": bio,
            "bio_word_count": wc,
            "college_name": d.get('college_name') or 'Engineering Institute',
            "grad_year": d.get('grad_year') or '2027',
            "branch": d.get('branch') or '',
            "course": d.get('course') or '',
            "user_type": d.get('user_type') or 'student',
            "company_name": d.get('company_name') or '',
            "job_title": d.get('job_title') or '',
            "experience_years": d.get('experience_years') or '',
            "github_handle": d.get('github_handle') or '',
            "leetcode_handle": d.get('leetcode_handle') or '',
            "linkedin_url": d.get('linkedin_url') or '',
            "portfolio_url": d.get('portfolio_url') or '',
            "twitter_handle": d.get('twitter_handle') or '',
            "skills": [s.strip() for s in str(d.get('skills') or '').split(',') if s.strip()][:20],
            "streak_count": int(d.get('streak_count') or 0),
            "questions_solved_total": dsa_solved_count,
            "courses_completed": courses_completed,
            "followers_count": followers_count,
            "posts_count": total_posts,
            "post_streak": post_streak,
            "badges_count": badges_count,
            "reputation_points": 0,
            "profile_verified": bool(d.get('profile_verified')) or (0 < wc <= 170),
            "experience": _safe_json_list(d.get('experience_json')),
            "education": _safe_json_list(d.get('education_json')),
            "achievements": _safe_json_list(d.get('achievements_json')),
            "certifications": _safe_json_list(d.get('certifications_json')),
            "stats": {
                "posts": total_posts,
                "posts_count": total_posts,
                "followers_count": followers_count,
                "questions_solved": dsa_solved_count,
                "courses_completed": courses_completed,
                "post_streak": post_streak,
                "badges_count": badges_count,
                "accepted_answers": accepted_answers,
                "projects": len(projects),
                "reputation": 0,
                "streak": int(d.get('streak_count') or 0),
            },
            "recent_posts": posts,
            "projects": projects,
            "member_since": d.get('created_at') or '',
        }
        if len(_PROFILE_CACHE) > 200:
            _PROFILE_CACHE.clear()
        _PROFILE_CACHE[user_id] = (time.time(), profile_obj)
        return profile_obj
    finally:
        conn.close()


def update_rich_profile(user_id, data):
    """Updates LinkedIn-style profile fields from /settings with bio max 170 words validation."""
    bio = _sanitize_text(data.get('bio'), 4000)
    wc = _count_words(bio)
    if wc > 170:
        return {
            "success": False,
            "error": f"Your profile description must be 170 words or fewer (currently {wc} words)."
        }

    verified = 1 if (0 < wc <= 170) else 0
    preset = _sanitize_text(data.get('avatar_preset'), 32)
    raw_avatar_url = str(data.get('avatar_url') or '').strip()
    if raw_avatar_url.startswith('data:image/'):
        avatar_url = raw_avatar_url[:200000]
    else:
        avatar_url = _sanitize_text(raw_avatar_url, 600)
    if not avatar_url and preset in DEFAULT_AVATAR_PRESETS:
        avatar_url = DEFAULT_AVATAR_PRESETS[preset]

    def _clean_items(arr, allowed_keys, max_items=10):
        out = []
        if not isinstance(arr, list):
            return out
        for item in arr[:max_items]:
            if not isinstance(item, dict):
                continue
            cleaned = {k: _sanitize_text(item.get(k), 220) for k in allowed_keys}
            if any(cleaned.values()):
                out.append(cleaned)
        return out

    exp_json = json.dumps(_clean_items(data.get('experience'), ('role', 'org', 'period', 'desc')))
    edu_json = json.dumps(_clean_items(data.get('education'), ('degree', 'school', 'period', 'desc')))
    ach_json = json.dumps(_clean_items(data.get('achievements'), ('title', 'issuer', 'date', 'desc')))
    cert_json = json.dumps(_clean_items(data.get('certifications'), ('title', 'issuer', 'date', 'url')))

    conn = get_connection()
    try:
        cur = conn.cursor()
        updates = [
            "name = COALESCE(NULLIF(?, ''), name)",
            "tagline = ?",
            "bio = ?",
            "banner_url = ?",
            "avatar_preset = ?",
            "college_name = COALESCE(NULLIF(?, ''), college_name)",
            "grad_year = COALESCE(NULLIF(?, ''), grad_year)",
            "branch = ?",
            "course = ?",
            "skills = ?",
            "github_handle = ?",
            "leetcode_handle = ?",
            "linkedin_url = ?",
            "portfolio_url = ?",
            "experience_json = ?",
            "education_json = ?",
            "achievements_json = ?",
            "certifications_json = ?",
            "profile_verified = ?",
        ]
        params = [
            _sanitize_text(data.get('name'), 100),
            _sanitize_text(data.get('tagline'), 140),
            bio,
            _sanitize_text(data.get('banner_url'), 600),
            preset if preset in DEFAULT_AVATAR_PRESETS else '',
            _sanitize_text(data.get('college_name'), 160),
            _sanitize_text(data.get('grad_year'), 12),
            _sanitize_text(data.get('branch'), 80),
            _sanitize_text(data.get('course'), 80),
            _sanitize_text(data.get('skills'), 400),
            _sanitize_text(data.get('github_handle'), 100),
            _sanitize_text(data.get('leetcode_handle'), 100),
            _sanitize_text(data.get('linkedin_url'), 240),
            _sanitize_text(data.get('portfolio_url'), 240),
            exp_json,
            edu_json,
            ach_json,
            cert_json,
            verified,
        ]
        if 'twitter_handle' in data:
            updates.append("twitter_handle = ?")
            params.append(_sanitize_text(data.get('twitter_handle'), 100))
        if avatar_url:
            updates.append("avatar_url = ?")
            params.append(avatar_url)
        params.append(user_id)

        cur.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", tuple(params))
        conn.commit()
    finally:
        conn.close()

    _invalidate_cache()
    return {"success": True, "profile": get_public_profile(user_id)}


def _age_hours(iso_ts):
    try:
        s = str(iso_ts or '').replace('Z', '+00:00')
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.05, (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0)
    except Exception:
        return 24.0


def compute_viral_metrics(post_dict):
    """LinkedIn-style engagement score, time decay & reach tier (server-side only)."""
    helpful = int(post_dict.get('helpful_count') or 0)
    replies = int(post_dict.get('reply_count') or 0)
    views = max(1, int(post_dict.get('views_count') or 1))
    has_accepted = 1 if post_dict.get('accepted_reply_id') else 0
    body = str(post_dict.get('body') or '')
    title = str(post_dict.get('title') or '')
    tags = post_dict.get('tags') or []
    if isinstance(tags, str):
        tags = [t for t in tags.split(',') if t.strip()]
    ptype = str(post_dict.get('post_type') or 'discussion').lower()
    flagged = bool(post_dict.get('is_flagged'))

    # Weighted engagement (discussions & solutions heavily outrank passive reactions)
    engagement_raw = (replies * 5.0) + (helpful * 2.0) + (has_accepted * 12.0)

    # Quality & discovery signals
    quality = 1.0
    if title.strip() and 80 <= len(body) <= 1500:
        quality += 4.0
    elif len(body) >= 40:
        quality += 2.0
    if 1 <= len(tags) <= 3:
        quality += 2.0
    elif len(tags) > 5:
        quality -= 2.0
    if ptype in ('learning', 'achievement', 'question'):
        quality += 2.0
    if flagged:
        quality -= 8.0

    # Engagement rate boost (signals viral resonance early in the Golden Hour)
    eng_rate = (replies * 2.0 + helpful) / max(1.0, float(views))
    rate_boost = min(15.0, eng_rate * 18.0)

    age_h = _age_hours(post_dict.get('created_at'))
    # Strong Golden-Hour boost so the latest posts are always encouraged and discovered first
    if flagged:
        golden_hour_boost = 0.0
    elif age_h <= 1.0:
        golden_hour_boost = 10.0
    elif age_h <= 6.0:
        golden_hour_boost = 6.0
    elif age_h <= 24.0:
        golden_hour_boost = 3.0
    else:
        golden_hour_boost = 0.0

    total_signal = max(0.2, engagement_raw + quality + rate_boost + golden_hour_boost)
    score = round(total_signal / ((age_h + 1.5) ** 1.55), 4)

    # Determine authentic reach tier badge
    if engagement_raw >= 18 or (score >= 4.5 and engagement_raw >= 10):
        tier = 'viral'
    elif engagement_raw >= 7 or (score >= 2.2 and engagement_raw >= 4):
        tier = 'trending'
    elif age_h <= 6.0 or engagement_raw >= 2:
        tier = 'rising'
    else:
        tier = 'normal'

    return score, tier, round(min(100.0, eng_rate * 100.0), 1)


def get_feed(post_type='all', college='', tag='', limit=20, offset=0, user_id='', sort='top'):
    limit = min(30, max(1, int(limit or 20)))
    offset = max(0, int(offset or 0))
    sort_mode = str(sort or 'top').strip().lower()
    conn = get_connection()
    try:
        cur = conn.cursor()
        clauses = ["status = 'published'"]
        params = []
        if post_type == 'mine' and user_id:
            clauses = ["user_id = ?"]
            params.append(user_id)
        elif post_type and post_type not in ('all', 'trending'):
            clauses.append("post_type = ?")
            params.append(post_type)
        if college and college != 'all':
            clauses.append("LOWER(college) LIKE ?")
            params.append(f"%{college.strip().lower()}%")
        if tag:
            clauses.append("LOWER(tags) LIKE ?")
            params.append(f"%{tag.strip().lstrip('#').lower()}%")

        where_sql = " AND ".join(clauses)
        # Fetch candidate window so server-side LinkedIn ranking evaluates fresh + engaging posts together
        fetch_cap = min(80, offset + limit + 40) if sort_mode != 'latest' and post_type != 'mine' else (offset + limit)
        cur.execute(f"SELECT * FROM sv_posts WHERE {where_sql} ORDER BY created_at DESC LIMIT ?", tuple(params + [fetch_cap]))
        rows = [dict(r) for r in cur.fetchall()]

        # Fetch viewer's followed authors for LinkedIn-style network affinity boost
        followed_authors = set()
        if user_id and sort_mode != 'latest' and post_type != 'mine':
            try:
                _ensure_follows_table(cur)
                cur.execute("SELECT following_id FROM sv_follows WHERE follower_id = ?", (user_id,))
                followed_authors = {fr[0] for fr in cur.fetchall() if fr and fr[0]}
            except Exception:
                pass

        # Compute LinkedIn-style viral score & reach tier strictly server-side
        for r in rows:
            raw_uid = r.get('user_id') or ''
            if r.get('is_anonymous'):
                r['author_name'] = 'Anonymous Developer'
                r['author_avatar'] = ''
                r['user_id'] = ''
            r['tags'] = [t for t in str(r.get('tags') or '').split(',') if t]
            score, tier, eng_pct = compute_viral_metrics(r)
            # Affinity boost for people the viewer follows (unless anonymous)
            if raw_uid and raw_uid in followed_authors and not r.get('is_anonymous'):
                score = round(score * 1.45 + 0.6, 4)
            r['reach_tier'] = tier
            r['engagement_rate'] = eng_pct
            r['_rank_score'] = score
            r['_author_key'] = raw_uid or (r.get('author_name') or 'anon')
            r['views_count'] = int(r.get('views_count') or 1)

        if sort_mode != 'latest' and post_type != 'mine':
            rows.sort(key=lambda x: (-x['_rank_score'], x.get('created_at') or ''))
            # Creator-diversity mixing (LinkedIn rule: avoid same author back-to-back in feed)
            mixed = []
            deferred = []
            for item in rows:
                if mixed and mixed[-1]['_author_key'] == item['_author_key']:
                    deferred.append(item)
                else:
                    mixed.append(item)
            # Re-insert deferred posts spaced apart
            for d_item in deferred:
                inserted = False
                for idx in range(1, len(mixed)):
                    if mixed[idx - 1]['_author_key'] != d_item['_author_key'] and mixed[idx]['_author_key'] != d_item['_author_key']:
                        mixed.insert(idx, d_item)
                        inserted = True
                        break
                if not inserted:
                    mixed.append(d_item)
            # Always encourage latest posts: guarantee the newest post (< 24h) lands in top 2
            if len(mixed) >= 2:
                newest_idx = min(range(len(mixed)), key=lambda i: _age_hours(mixed[i].get('created_at')))
                if _age_hours(mixed[newest_idx].get('created_at')) <= 24.0 and newest_idx > 1:
                    mixed.insert(0, mixed.pop(newest_idx))
            # Also guarantee at least one additional fresh post (< 48h) in top 5 for discovery
            if len(mixed) >= 5:
                fresh_in_top = sum(1 for x in mixed[:5] if _age_hours(x.get('created_at')) <= 48.0)
                if fresh_in_top < 2:
                    fresh_idx = next((i for i in range(5, len(mixed)) if _age_hours(mixed[i].get('created_at')) <= 48.0), None)
                    if fresh_idx is not None:
                        mixed.insert(2, mixed.pop(fresh_idx))
            rows = mixed

        sliced = rows[offset:offset + limit]
        liked_ids = set()
        if user_id and sliced:
            try:
                pids = [r['id'] for r in sliced if r.get('id')]
                if pids:
                    ph = ','.join('?' for _ in pids)
                    cur.execute(
                        f"SELECT target_id FROM sv_helpful_votes WHERE target_type = 'post' AND user_id = ? AND target_id IN ({ph})",
                        tuple([user_id] + pids)
                    )
                    liked_ids = {vr[0] for vr in cur.fetchall() if vr and vr[0]}
            except Exception:
                pass
        # Strip internal numeric score so exact algorithm weights aren't leaked to clients
        for r in sliced:
            is_liked = r.get('id') in liked_ids
            r['is_helpful'] = is_liked
            r['user_liked'] = is_liked
            r.pop('_rank_score', None)
            r.pop('_author_key', None)
            r.pop('viral_score', None)
        return sliced
    finally:
        conn.close()


def record_impressions(post_ids):
    """Lightweight batched impression increment for feed visibility."""
    if not isinstance(post_ids, list) or not post_ids:
        return 0
    clean = [str(pid).strip() for pid in post_ids[:25] if str(pid).strip()]
    if not clean:
        return 0
    conn = get_connection()
    try:
        cur = conn.cursor()
        placeholders = ','.join(['?'] * len(clean))
        cur.execute(f"UPDATE sv_posts SET views_count = COALESCE(views_count, 1) + 1 WHERE id IN ({placeholders})", tuple(clean))
        conn.commit()
        return len(clean)
    finally:
        conn.close()


def create_post(user, data):
    post_type = str(data.get('post_type') or 'discussion').strip().lower()
    allowed_types = {'learning', 'achievement', 'discussion', 'question', 'event', 'internship', 'news', 'anon'}
    if post_type not in allowed_types:
        post_type = 'discussion'

    title = _sanitize_text(data.get('title'), 140)
    body = _sanitize_text(data.get('body'), 1800)
    if len(body) < 8:
        return {"success": False, "error": "Please write at least a short message (8+ characters)."}

    is_anon = 1 if (post_type == 'anon' or data.get('is_anonymous')) else 0
    flagged, mod_note = _moderate_text(f"{title} {body}")
    status = 'pending' if (flagged and is_anon) else 'published'

    tags = _extract_tags(body, data.get('tags', ''))
    college = _sanitize_text(data.get('college') or user.get('college_name') or 'All Colleges', 120)
    avatar = user.get('avatar_url') or DEFAULT_AVATAR_PRESETS.get(user.get('avatar_preset') or '', '')
    post_id = f"svp_{uuid.uuid4().hex[:12]}"
    now = _now_iso()

    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO sv_posts (
                id, user_id, author_name, author_avatar, author_college, author_tagline,
                post_type, title, body, tags, college, is_anonymous, is_flagged,
                moderation_note, status, helpful_count, reply_count, accepted_reply_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, '', ?)
        """, (
            post_id,
            user.get('id'),
            'Anonymous Student' if is_anon else (user.get('name') or 'Student Developer'),
            '' if is_anon else avatar,
            college,
            '' if is_anon else _sanitize_text(user.get('tagline') or user.get('target_role') or '', 120),
            post_type,
            title,
            body,
            ','.join(tags),
            college,
            is_anon,
            1 if flagged else 0,
            mod_note,
            status,
            now
        ))
        conn.commit()
    finally:
        conn.close()

    if status == 'published' and not is_anon:
        pts = 5 if post_type in ('learning', 'achievement') else 3
        award_reputation(user.get('id'), pts, f"Shared {post_type} post", post_id)
        try:
            _notify_followers(
                author_id=user.get('id'),
                author_name=user.get('name') or 'A developer',
                title=f"📢 {user.get('name') or 'A developer'} posted on DevCircle",
                message=(title or body)[:90],
                link_url="/devcircle",
                n_type="post"
            )
        except Exception:
            pass

    _invalidate_cache()
    return {
        "success": True,
        "id": post_id,
        "status": status,
        "moderated": bool(flagged and is_anon),
        "message": "Your anonymous feedback was submitted for moderation review." if status == 'pending' else "Posted to StudentVerse!"
    }


def get_replies(post_id):
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM sv_replies WHERE post_id = ? ORDER BY is_accepted DESC, helpful_count DESC, created_at ASC LIMIT 60", (post_id,))
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def dedupe_daily_polls_cur(cur):
    """Deletes duplicate active polls by the same user on the same day, keeping the best one."""
    cur.execute("""
        SELECT id, user_id, substr(created_at, 1, 10) AS day_str, COALESCE(total_votes, 0) AS votes, created_at
        FROM sv_polls
        WHERE status = 'active'
        ORDER BY day_str DESC, votes DESC, created_at ASC
    """)
    seen = set()
    dup_ids = []
    for r in cur.fetchall():
        pid, uid, day_str = r[0], r[1], r[2]
        if not uid or uid == 'system':
            continue
        key = (str(uid), str(day_str))
        if key in seen:
            dup_ids.append(pid)
        else:
            seen.add(key)
    if dup_ids:
        ph = ','.join('?' for _ in dup_ids)
        cur.execute(f"DELETE FROM sv_poll_votes WHERE poll_id IN ({ph})", tuple(dup_ids))
        cur.execute(f"DELETE FROM sv_polls WHERE id IN ({ph})", tuple(dup_ids))
    return len(dup_ids)


def create_reply(user, post_id, body):
    clean_body = _sanitize_text(body, 1200)
    if len(clean_body) < 3:
        return {"success": False, "error": "Reply is too short."}
    rid = f"svr_{uuid.uuid4().hex[:12]}"
    avatar = user.get('avatar_url') or DEFAULT_AVATAR_PRESETS.get(user.get('avatar_preset') or '', '')
    now = _now_iso()
    norm_body = re.sub(r'\s+', ' ', clean_body).strip().lower()
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, user_id, post_type FROM sv_posts WHERE id = ?", (post_id,))
        post = cur.fetchone()
        if not post:
            return {"success": False, "error": "Post not found."}
        # Anti-spam: prevent the same user from posting the exact same comment twice on the same post
        cur.execute("SELECT body FROM sv_replies WHERE post_id = ? AND user_id = ? ORDER BY created_at DESC LIMIT 15", (post_id, user.get('id')))
        for prev_r in cur.fetchall():
            prev_norm = re.sub(r'\s+', ' ', str(prev_r[0] or '')).strip().lower()
            if prev_norm and prev_norm == norm_body:
                return {"success": False, "duplicate": True, "error": "You already posted this comment."}
        cur.execute("""
            INSERT INTO sv_replies (id, post_id, user_id, author_name, author_avatar, author_college, body, is_accepted, helpful_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?)
        """, (rid, post_id, user.get('id'), user.get('name') or 'Student Developer', avatar, user.get('college_name') or '', clean_body, now))
        cur.execute("UPDATE sv_posts SET reply_count = reply_count + 1 WHERE id = ?", (post_id,))
        conn.commit()
    finally:
        conn.close()

    if post['user_id'] and post['user_id'] != user.get('id'):
        if post['post_type'] == 'question':
            award_reputation(user.get('id'), 4, "Helped answer a doubt", rid)
        try:
            import db as _db
            _db.create_notification(
                title=f"💬 {user.get('name') or 'A developer'} commented on your post",
                message=clean_body[:90],
                link_url="/devcircle",
                n_type="comment",
                user_id=post['user_id']
            )
        except Exception:
            pass
    _invalidate_cache()
    return {"success": True, "id": rid}


def toggle_helpful(user_id, target_type, target_id):
    if target_type not in ('post', 'reply'):
        return {"success": False, "error": "Invalid target."}
    table = 'sv_posts' if target_type == 'post' else 'sv_replies'
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute(f"SELECT id, user_id, helpful_count FROM {table} WHERE id = ?", (target_id,))
        target = cur.fetchone()
        if not target:
            return {"success": False, "error": "Item not found."}
        cur.execute("SELECT id FROM sv_helpful_votes WHERE target_type = ? AND target_id = ? AND user_id = ?", (target_type, target_id, user_id))
        existing = cur.fetchone()
        if existing:
            cur.execute("DELETE FROM sv_helpful_votes WHERE id = ?", (existing['id'],))
            cur.execute(f"UPDATE {table} SET helpful_count = MAX(0, helpful_count - 1) WHERE id = ?", (target_id,))
            active = False
        else:
            cur.execute("INSERT INTO sv_helpful_votes (id, target_type, target_id, user_id, created_at) VALUES (?, ?, ?, ?, ?)",
                        (f"svv_{uuid.uuid4().hex[:12]}", target_type, target_id, user_id, _now_iso()))
            cur.execute(f"UPDATE {table} SET helpful_count = helpful_count + 1 WHERE id = ?", (target_id,))
            active = True
        cur.execute(f"SELECT helpful_count FROM {table} WHERE id = ?", (target_id,))
        count = int(cur.fetchone()['helpful_count'] or 0)
        conn.commit()
    finally:
        conn.close()

    if active and target['user_id'] and target['user_id'] != user_id:
        award_reputation(target['user_id'], 3 if target_type == 'reply' else 2, f"Helpful {target_type} vote", target_id)
    _invalidate_cache()
    return {"success": True, "active": active, "helpful_count": count}


def accept_reply(user_id, post_id, reply_id):
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, user_id FROM sv_posts WHERE id = ?", (post_id,))
        post = cur.fetchone()
        if not post or post['user_id'] != user_id:
            return {"success": False, "error": "Only the question author can mark an accepted answer."}
        cur.execute("SELECT id, user_id FROM sv_replies WHERE id = ? AND post_id = ?", (reply_id, post_id))
        rep = cur.fetchone()
        if not rep:
            return {"success": False, "error": "Reply not found."}
        cur.execute("UPDATE sv_replies SET is_accepted = 0 WHERE post_id = ?", (post_id,))
        cur.execute("UPDATE sv_replies SET is_accepted = 1 WHERE id = ?", (reply_id,))
        cur.execute("UPDATE sv_posts SET accepted_reply_id = ? WHERE id = ?", (reply_id, post_id))
        conn.commit()
    finally:
        conn.close()

    if rep['user_id'] != user_id:
        award_reputation(rep['user_id'], 10, "Accepted Doubt Exchange solution", reply_id)
    return {"success": True}


def get_polls(user_id=''):
    conn = get_connection()
    try:
        cur = conn.cursor()
        # Keep polls strictly deduplicated (1 poll per user per day)
        try:
            if dedupe_daily_polls_cur(cur) > 0:
                conn.commit()
        except Exception:
            pass
        cur.execute("SELECT * FROM sv_polls WHERE status = 'active' ORDER BY created_at DESC LIMIT 12")
        polls = []
        for r in cur.fetchall():
            d = dict(r)
            d['options'] = _safe_json_list(d.get('options_json'))
            d['user_vote'] = None
            if user_id:
                cur.execute("SELECT option_index FROM sv_poll_votes WHERE poll_id = ? AND user_id = ?", (d['id'], user_id))
                vr = cur.fetchone()
                if vr:
                    d['user_vote'] = int(vr['option_index'])
            d.pop('options_json', None)
            polls.append(d)
        return polls
    finally:
        conn.close()


def create_poll(user, data):
    question = _sanitize_text(data.get('question'), 180)
    raw_opts = data.get('options') or []
    opts = [_sanitize_text(o, 60) for o in raw_opts if str(o).strip()][:5]
    if len(question) < 8 or len(opts) < 2:
        return {"success": False, "error": "Provide a question and at least 2 options."}
    uid = user.get('id')
    today_prefix = _now_iso()[:10]
    pid = f"poll_{uuid.uuid4().hex[:10]}"
    options_json = json.dumps([{"label": o, "votes": 0} for o in opts])
    conn = get_connection()
    try:
        cur = conn.cursor()
        # Strict 1 poll per user per day rule
        cur.execute(
            "SELECT COUNT(*) FROM sv_polls WHERE user_id = ? AND substr(created_at, 1, 10) = ?",
            (uid, today_prefix)
        )
        cnt_row = cur.fetchone()
        if cnt_row and int(cnt_row[0]) >= 1:
            return {"success": False, "error": "Limit reached: you can post only 1 poll per day."}
        cur.execute(
            "INSERT INTO sv_polls (id, user_id, author_name, college, question, options_json, total_votes, status, created_at) VALUES (?, ?, ?, ?, ?, ?, 0, 'active', ?)",
            (pid, uid, user.get('name') or 'Student', _sanitize_text(user.get('college_name') or 'All Colleges', 100), question, options_json, _now_iso())
        )
        conn.commit()
    finally:
        conn.close()
    award_reputation(uid, 2, "Created campus poll", pid)
    try:
        _notify_followers(
            author_id=uid,
            author_name=user.get('name') or 'A developer',
            title=f"📊 {user.get('name') or 'A developer'} started a new poll",
            message=question[:90],
            link_url="/devcircle",
            n_type="poll"
        )
    except Exception:
        pass
    return {"success": True, "id": pid}


def vote_poll(user_id, poll_id, option_index):
    try:
        option_index = int(option_index)
    except (ValueError, TypeError):
        return {"success": False, "error": "Invalid option."}
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM sv_polls WHERE id = ?", (poll_id,))
        poll = cur.fetchone()
        if not poll:
            return {"success": False, "error": "Poll not found."}
        opts = _safe_json_list(poll['options_json'])
        if option_index < 0 or option_index >= len(opts):
            return {"success": False, "error": "Invalid option."}
        cur.execute("SELECT id FROM sv_poll_votes WHERE poll_id = ? AND user_id = ?", (poll_id, user_id))
        if cur.fetchone():
            return {"success": False, "error": "You already voted on this poll."}
        cur.execute("INSERT INTO sv_poll_votes (id, poll_id, user_id, option_index, created_at) VALUES (?, ?, ?, ?, ?)",
                    (f"pv_{uuid.uuid4().hex[:12]}", poll_id, user_id, option_index, _now_iso()))
        opts[option_index]['votes'] = int(opts[option_index].get('votes', 0)) + 1
        cur.execute("UPDATE sv_polls SET options_json = ?, total_votes = total_votes + 1 WHERE id = ?",
                    (json.dumps(opts), poll_id))
        conn.commit()
        return {"success": True, "options": opts, "total_votes": int(poll['total_votes'] or 0) + 1}
    finally:
        conn.close()


def get_challenges(user_id=''):
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM sv_challenges WHERE status = 'active' ORDER BY created_at DESC LIMIT 10")
        out = []
        for r in cur.fetchall():
            d = dict(r)
            d['joined'] = False
            if user_id:
                cur.execute("SELECT id FROM sv_challenge_entries WHERE challenge_id = ? AND user_id = ?", (d['id'], user_id))
                d['joined'] = bool(cur.fetchone())
            out.append(d)
        return out
    finally:
        conn.close()


def join_challenge(user_id, challenge_id, note=''):
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT id, points_reward FROM sv_challenges WHERE id = ?", (challenge_id,))
        ch = cur.fetchone()
        if not ch:
            return {"success": False, "error": "Challenge not found."}
        cur.execute("SELECT id FROM sv_challenge_entries WHERE challenge_id = ? AND user_id = ?", (challenge_id, user_id))
        if cur.fetchone():
            return {"success": True, "already_joined": True}
        cur.execute("INSERT INTO sv_challenge_entries (id, challenge_id, user_id, note, created_at) VALUES (?, ?, ?, ?, ?)",
                    (f"ce_{uuid.uuid4().hex[:12]}", challenge_id, user_id, _sanitize_text(note, 280), _now_iso()))
        cur.execute("UPDATE sv_challenges SET participant_count = participant_count + 1 WHERE id = ?", (challenge_id,))
        conn.commit()
    finally:
        conn.close()
    award_reputation(user_id, 3, "Joined weekly challenge", challenge_id)
    return {"success": True, "already_joined": False}


def _ensure_follows_table(cur):
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sv_follows (
            follower_id TEXT NOT NULL,
            following_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (follower_id, following_id)
        )
    """)


def _notify_followers(author_id, author_name, title, message, link_url='/devcircle', n_type='post'):
    if not author_id:
        return
    import db as _db
    conn = get_connection()
    try:
        cur = conn.cursor()
        _ensure_follows_table(cur)
        cur.execute("SELECT follower_id FROM sv_follows WHERE following_id = ?", (author_id,))
        follower_ids = [r[0] for r in cur.fetchall() if r[0] and r[0] != author_id]
    finally:
        conn.close()
    for fid in follower_ids[:200]:
        try:
            _db.create_notification(
                title=title,
                message=message,
                link_url=link_url,
                n_type=n_type,
                user_id=fid
            )
        except Exception:
            pass


def toggle_follow(follower_id, target_user_id):
    if not follower_id or not target_user_id:
        return {"success": False, "error": "Invalid user."}
    if str(follower_id) == str(target_user_id):
        return {"success": False, "error": "You cannot follow yourself."}
    fname = 'A developer'
    conn = get_connection()
    try:
        cur = conn.cursor()
        _ensure_follows_table(cur)
        cur.execute(
            "SELECT 1 FROM sv_follows WHERE follower_id = ? AND following_id = ?",
            (follower_id, target_user_id)
        )
        if cur.fetchone():
            cur.execute("DELETE FROM sv_follows WHERE follower_id = ? AND following_id = ?", (follower_id, target_user_id))
            following = False
        else:
            cur.execute("INSERT INTO sv_follows (follower_id, following_id, created_at) VALUES (?, ?, ?)", (follower_id, target_user_id, _now_iso()))
            following = True
            cur.execute("SELECT name FROM users WHERE id = ?", (follower_id,))
            fr = cur.fetchone()
            fname = (fr[0] if fr and fr[0] else 'A developer')
        cur.execute("SELECT COUNT(*) FROM sv_follows WHERE following_id = ?", (target_user_id,))
        f_cnt = int((cur.fetchone() or [0])[0])
        conn.commit()
    finally:
        conn.close()

    if following:
        try:
            import db as _db
            _db.create_notification(
                title=f"🤝 {fname} started following you",
                message="Visit DevCircle to view their profile and posts.",
                link_url="/devcircle",
                n_type="follow",
                user_id=target_user_id
            )
        except Exception:
            pass
    _invalidate_cache()
    return {"success": True, "following": following, "followers_count": f_cnt, "target_user_id": target_user_id}


def _compute_network_score(d, post_count, last_post_iso, now_utc):
    """
    Ranks DevCircle Network members by real engagement & recency:
      1. Posts in DevCircle (count + recent post boost)
      2. Active streak (streak_count)
      3. App activity (questions_solved_total)
      4. Updated / complete profile (avatar, bio, college, education, skills, tagline, socials)
      5. Most recent activity on the website (last_active_date or latest post timestamp)
    """
    score = 0.0

    # 1. Posts in DevCircle (highest priority signal)
    if post_count > 0:
        score += 120.0 + min(250.0, post_count * 25.0)
    if last_post_iso:
        age_h = _age_hours(last_post_iso)
        if age_h <= 24.0:
            score += 95.0
        elif age_h <= 72.0:
            score += 55.0
        elif age_h <= 168.0:
            score += 25.0

    # 2. Streak
    streak = max(0, int(d.get('streak_count') or 0))
    if streak > 0:
        score += min(120.0, streak * 10.0)

    # 3. More active in our app (DSA solved + general engagement)
    solved = max(0, int(d.get('questions_solved_total') or 0))
    if solved > 0:
        score += min(90.0, solved * 1.5)

    # 4. Updated / complete profile (avatar, bio, education/college, tagline, skills, socials)
    av = str(d.get('avatar_url') or '').strip()
    if (av and 'default-guest' not in av) or str(d.get('avatar_preset') or '').strip():
        score += 28.0
    if len(str(d.get('bio') or '').strip()) >= 15:
        score += 18.0
    if len(str(d.get('tagline') or '').strip()) >= 5:
        score += 12.0
    col = str(d.get('college_name') or '').strip()
    if col and col.lower() not in ('engineering institute', 'all colleges'):
        score += 14.0
    for jcol in ('education_json', 'certifications_json', 'achievements_json', 'experience_json'):
        raw_j = str(d.get(jcol) or '').strip()
        if raw_j and raw_j != '[]':
            score += 12.0
    if str(d.get('skills') or '').strip() and str(d.get('skills') or '').strip() != 'Python, JavaScript, React, DSA, SQL, Git':
        score += 10.0
    if str(d.get('linkedin_url') or '').strip() or str(d.get('github_handle') or '').strip():
        score += 8.0

    # 5. Just did something on the website (recency of last_active_date)
    lad = str(d.get('last_active_date') or '').strip()[:10]
    if lad:
        try:
            lad_dt = datetime.fromisoformat(lad).date()
            days_ago = max(0, (now_utc.date() - lad_dt).days)
            if days_ago == 0:
                score += 85.0
            elif days_ago == 1:
                score += 55.0
            elif days_ago <= 3:
                score += 35.0
            elif days_ago <= 7:
                score += 18.0
            elif days_ago <= 30:
                score += 6.0
        except Exception:
            pass

    return round(score, 2)


def get_people_directory(search='', limit=50, offset=0, viewer_id=''):
    limit = min(100, max(1, int(limit or 50)))
    offset = max(0, int(offset or 0))
    cache_key = (str(search or '').strip().lower(), limit, offset)
    cached_entry = _PEOPLE_CACHE.get(cache_key)
    if cached_entry and (time.time() - cached_entry[0]) < _PEOPLE_CACHE_TTL_SEC:
        base_cards, total = cached_entry[1]
        following_set = set()
        if viewer_id:
            conn_f = get_connection()
            try:
                cur_f = conn_f.cursor()
                _ensure_follows_table(cur_f)
                cur_f.execute("SELECT following_id FROM sv_follows WHERE follower_id = ?", (viewer_id,))
                following_set = {r[0] for r in cur_f.fetchall()}
            finally:
                conn_f.close()
        return [{**c, 'is_following': c.get('id') in following_set} for c in base_cards], total

    conn = get_connection()
    try:
        cur = conn.cursor()
        _ensure_follows_table(cur)
        base_cols = """
            id, name, avatar_url, avatar_preset, banner_url, tagline, bio,
            college_name, grad_year, branch, course, user_type, company_name,
            job_title, target_role, skills, streak_count, questions_solved_total,
            last_active_date, linkedin_url, github_handle,
            education_json, certifications_json, achievements_json, experience_json,
            profile_verified
        """
        if search and search.strip():
            q = f"%{search.strip().lower()}%"
            cur.execute(f"""
                SELECT {base_cols} FROM users
                WHERE LOWER(name) LIKE ? OR LOWER(college_name) LIKE ? OR LOWER(skills) LIKE ? OR LOWER(tagline) LIKE ?
            """, (q, q, q, q))
        else:
            cur.execute(f"SELECT {base_cols} FROM users")
        all_rows = [dict(r) for r in cur.fetchall()]
        total = len(all_rows)

        # Aggregate DevCircle posts per author (count + latest timestamp)
        post_stats = {}
        try:
            cur.execute("""
                SELECT user_id, COUNT(*) AS cnt, MAX(created_at) AS last_at
                FROM sv_posts
                WHERE status = 'published' AND COALESCE(is_anonymous, 0) = 0 AND user_id != ''
                GROUP BY user_id
            """)
            for pr in cur.fetchall():
                post_stats[pr[0]] = (int(pr[1] or 0), pr[2] or '')
        except Exception:
            pass

        now_utc = datetime.now(timezone.utc)
        for d in all_rows:
            pcnt, lpost = post_stats.get(d.get('id'), (0, ''))
            d['_post_count'] = pcnt
            d['_last_post'] = lpost
            d['_net_score'] = _compute_network_score(d, pcnt, lpost, now_utc)

        all_rows.sort(key=lambda x: (-x['_net_score'], -x['_post_count'], (x.get('name') or '').lower()))
        page_rows = all_rows[offset:offset + limit]

        cur.execute("SELECT following_id, COUNT(*) FROM sv_follows GROUP BY following_id")
        counts_map = {r[0]: int(r[1]) for r in cur.fetchall()}
        following_set = set()
        if viewer_id:
            cur.execute("SELECT following_id FROM sv_follows WHERE follower_id = ?", (viewer_id,))
            following_set = {r[0] for r in cur.fetchall()}
        cards = []
        for r in page_rows:
            card = _user_row_to_public_card(r)
            uid = card.get('id')
            card['followers_count'] = counts_map.get(uid, 0)
            card['posts_count'] = r.get('_post_count', 0)
            card['is_following'] = False
            cards.append(card)
        if len(_PEOPLE_CACHE) > 40:
            _PEOPLE_CACHE.clear()
        _PEOPLE_CACHE[cache_key] = (time.time(), (cards, total))
        return [{**c, 'is_following': c.get('id') in following_set} for c in cards], total
    finally:
        conn.close()


def get_my_circle_stats(user_id):
    if not user_id:
        return {"followers_count": 0, "posts_count": 0, "post_streak": 0, "badges_count": 0, "streak_dates": []}
    conn = get_connection()
    try:
        cur = conn.cursor()
        _ensure_follows_table(cur)
        cur.execute("SELECT COUNT(*) FROM sv_follows WHERE following_id = ?", (user_id,))
        followers_count = int((cur.fetchone() or [0])[0])
        cur.execute("SELECT created_at FROM sv_posts WHERE user_id = ? AND status = 'published' ORDER BY created_at DESC", (user_id,))
        dates = sorted({str(r[0])[:10] for r in cur.fetchall() if r[0]}, reverse=True)
        posts_count = len(dates)
        # Re-count total published posts (not just distinct dates)
        cur.execute("SELECT COUNT(*) FROM sv_posts WHERE user_id = ? AND status = 'published'", (user_id,))
        posts_count = int((cur.fetchone() or [0])[0])

        # Compute consecutive daily posting streak
        from datetime import datetime, timedelta
        date_set = set(dates)
        streak = 0
        cursor_dt = datetime.utcnow().date()
        if cursor_dt.isoformat() not in date_set:
            cursor_dt = cursor_dt - timedelta(days=1)
        while cursor_dt.isoformat() in date_set:
            streak += 1
            cursor_dt = cursor_dt - timedelta(days=1)

        badges_count = streak // 7
        return {
            "followers_count": followers_count,
            "posts_count": posts_count,
            "post_streak": streak,
            "badges_count": badges_count,
            "streak_dates": dates[:14]
        }
    finally:
        conn.close()


def get_trending_summary():
    cached = _cache_get('trending_summary')
    if cached:
        return cached
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT tags, college FROM sv_posts WHERE status = 'published' ORDER BY created_at DESC LIMIT 120")
        tag_counts = {}
        college_counts = {}
        for r in cur.fetchall():
            for t in str(r['tags'] or '').split(','):
                t = t.strip()
                if t:
                    tag_counts[t] = tag_counts.get(t, 0) + 1
            col = str(r['college'] or '').strip()
            if col and col.lower() not in ('all colleges', 'engineering institute'):
                college_counts[col] = college_counts.get(col, 0) + 1

        top_tags = [k for k, _ in sorted(tag_counts.items(), key=lambda x: -x[1])[:6]]
        for default_tag in ('100DaysOfCode', 'Hackathon', 'WebDevelopment', 'DSA', 'Internships'):
            if len(top_tags) >= 6:
                break
            if default_tag not in top_tags:
                top_tags.append(default_tag)

        top_colleges = [
            {"college": k, "posts": v}
            for k, v in sorted(college_counts.items(), key=lambda x: -x[1])[:6]
        ]

        summary = {
            "tags": top_tags,
            "colleges": top_colleges,
            "updated_at": _now_iso(),
        }
        _cache_set('trending_summary', summary)
        return summary
    finally:
        conn.close()


def delete_post(post_id, user_id=None, is_admin=False):
    if not post_id:
        return {"success": False, "error": "Invalid post ID.", "status": 400}
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM sv_posts WHERE id = ?", (post_id,))
        row = cur.fetchone()
        if not row:
            return {"success": False, "error": "Post not found.", "status": 404}
        if not is_admin and (not user_id or str(row["user_id"]) != str(user_id)):
            return {"success": False, "error": "You can only delete your own post.", "status": 403}
        cur.execute("DELETE FROM sv_replies WHERE post_id = ?", (post_id,))
        cur.execute("DELETE FROM sv_helpful_votes WHERE target_type = 'post' AND target_id = ?", (post_id,))
        cur.execute("DELETE FROM sv_posts WHERE id = ?", (post_id,))
        deleted = cur.rowcount
        conn.commit()
        _invalidate_cache()
        return {"success": True, "deleted": deleted}
    finally:
        conn.close()


def delete_poll(poll_id, user_id=None, is_admin=False):
    if not poll_id:
        return {"success": False, "error": "Invalid poll ID.", "status": 400}
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT user_id FROM sv_polls WHERE id = ?", (poll_id,))
        row = cur.fetchone()
        if not row:
            return {"success": False, "error": "Poll not found.", "status": 404}
        if not is_admin and (not user_id or str(row["user_id"]) != str(user_id)):
            return {"success": False, "error": "You can only delete your own poll.", "status": 403}
        cur.execute("DELETE FROM sv_poll_votes WHERE poll_id = ?", (poll_id,))
        cur.execute("DELETE FROM sv_polls WHERE id = ?", (poll_id,))
        deleted = cur.rowcount
        conn.commit()
        _invalidate_cache()
        return {"success": True, "deleted": deleted}
    finally:
        conn.close()
