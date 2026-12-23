"""
Refer Rank Service for Devengers Platform.
Handles event management, user UID generation, Unstop link enrollment,
verified registration tracking (excluding simple link clicks),
10-minute live Google Sheet / Unstop CSV leaderboard sync,
and silent admin rank/score overrides.
"""

import base64
import csv
import hashlib
import io
import json
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone, timedelta

from db import get_connection


SYNC_INTERVAL_SECONDS = 600  # 10 minutes
_scheduler_started = False
_sync_lock = threading.Lock()
_syncing_event_ids = set()

# High-concurrency TTL caches & batched click accumulator (handles 1,000+ simultaneous visitors cleanly)
_cache_lock = threading.Lock()
_EVENTS_CACHE_TTL = 180.0
_LEADERBOARD_CACHE_TTL = 180.0
_REFERRER_CACHE_TTL = 300.0
_events_cache = {"ts": 0.0, "public": None}
_leaderboard_cache = {}
_referrer_cache = {}

_clicks_lock = threading.Lock()
_pending_clicks = {}
_last_click_flush_ts = 0.0
_click_flush_in_progress = False


def invalidate_refer_rank_cache():
    """Clears short-lived read caches immediately after any admin edit or new enrollment."""
    with _cache_lock:
        _events_cache["ts"] = 0.0
        _events_cache["public"] = None
        _leaderboard_cache.clear()
        _referrer_cache.clear()


def flush_pending_clicks():
    """Flushes accumulated in-memory referral click counts in one batched pass without blocking requests."""
    with _clicks_lock:
        if not _pending_clicks:
            return 0
        snapshot = dict(_pending_clicks)
        _pending_clicks.clear()

    flushed = 0
    conn = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        event_cache = {}
        for (event_key, code), delta in snapshot.items():
            if delta <= 0 or not code:
                continue
            if event_key not in event_cache:
                evt = _resolve_event_by_id_or_slug(cursor, event_key)
                event_cache[event_key] = evt["id"] if evt else None
            evt_id = event_cache[event_key]
            if not evt_id:
                continue
            cursor.execute("""
                UPDATE refer_rank_participants
                SET raw_clicks = raw_clicks + ?
                WHERE event_id = ? AND uid_code = ?
            """, (int(delta), evt_id, code))
            flushed += 1
        conn.commit()
    except Exception:
        # Restore any un-flushed counts safely on transient failure
        with _clicks_lock:
            for k, delta in snapshot.items():
                _pending_clicks[k] = _pending_clicks.get(k, 0) + delta
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass
    return flushed


def _maybe_flush_clicks_async():
    """Triggers a background click flush at most once every 10 seconds."""
    global _last_click_flush_ts, _click_flush_in_progress
    now = time.monotonic()
    with _clicks_lock:
        if not _pending_clicks or _click_flush_in_progress or (now - _last_click_flush_ts) < 10.0:
            return
        _click_flush_in_progress = True
        _last_click_flush_ts = now

    def _run():
        global _click_flush_in_progress
        try:
            flush_pending_clicks()
        finally:
            with _clicks_lock:
                _click_flush_in_progress = False

    threading.Thread(target=_run, daemon=True).start()


def init_refer_rank_tables():
    """Creates Refer Rank tables and adds referral_uid column to users safely."""
    conn = get_connection()
    cursor = conn.cursor()
    try:
        try:
            cursor.execute("PRAGMA table_info(users);")
            user_cols = {row["name"].lower() for row in cursor.fetchall()}
            if not user_cols or "referral_uid" not in user_cols:
                cursor.execute("ALTER TABLE users ADD COLUMN referral_uid TEXT DEFAULT '';")
        except Exception:
            pass

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS refer_rank_events (
                id TEXT PRIMARY KEY,
                slug TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                subtitle TEXT DEFAULT '',
                unstop_url TEXT NOT NULL,
                sheet_csv_url TEXT DEFAULT '',
                prize_label TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Active' CHECK(status IN ('Active', 'Paused', 'Ended')),
                last_synced_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS refer_rank_participants (
                id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL,
                user_id TEXT,
                uid_code TEXT NOT NULL,
                display_name TEXT NOT NULL,
                email TEXT DEFAULT '',
                avatar_url TEXT DEFAULT '',
                user_unstop_link TEXT DEFAULT '',
                verified_registrations INTEGER NOT NULL DEFAULT 0,
                raw_clicks INTEGER NOT NULL DEFAULT 0,
                admin_bonus INTEGER NOT NULL DEFAULT 0,
                admin_rank_override INTEGER,
                is_admin_managed INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(event_id, uid_code)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS refer_rank_conversions (
                id TEXT PRIMARY KEY,
                event_id TEXT NOT NULL,
                referrer_uid TEXT NOT NULL,
                referred_user_id TEXT DEFAULT '',
                referred_email TEXT DEFAULT '',
                referred_name TEXT DEFAULT '',
                referred_unstop_link TEXT DEFAULT '',
                status TEXT NOT NULL DEFAULT 'Registered' CHECK(status IN ('Registered', 'Verified')),
                source TEXT NOT NULL DEFAULT 'referral_flow',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)

        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rre_slug ON refer_rank_events(slug);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rrp_event ON refer_rank_participants(event_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rrp_uid ON refer_rank_participants(uid_code);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rrp_user ON refer_rank_participants(user_id);")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rrc_event_ref ON refer_rank_conversions(event_id, referrer_uid);")
        try:
            cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_rrc_event_referred_uniq ON refer_rank_conversions(event_id, referred_user_id) WHERE referred_user_id != '';")
        except Exception as idx_err:
            print(f"[ReferRank] Could not create unique index idx_rrc_event_referred_uniq: {idx_err}")
        try:
            cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_referral_uid_uniq ON users(referral_uid) WHERE referral_uid != '';")
        except Exception as idx_err:
            print(f"[ReferRank] Could not create unique index idx_users_referral_uid_uniq: {idx_err}")

        # Safe additive migrations for Unstop Metabase BI & Trackier sub-tracking
        cursor.execute("PRAGMA table_info(refer_rank_events);")
        ev_cols = {r["name"].lower() for r in cursor.fetchall()}
        if "ref_prefix" not in ev_cols:
            cursor.execute("ALTER TABLE refer_rank_events ADD COLUMN ref_prefix TEXT DEFAULT '';")

        cursor.execute("PRAGMA table_info(refer_rank_participants);")
        part_cols = {r["name"].lower() for r in cursor.fetchall()}
        if "custom_ref_tag" not in part_cols:
            cursor.execute("ALTER TABLE refer_rank_participants ADD COLUMN custom_ref_tag TEXT DEFAULT '';")
        if "external_bi_count" not in part_cols:
            cursor.execute("ALTER TABLE refer_rank_participants ADD COLUMN external_bi_count INTEGER NOT NULL DEFAULT 0;")

        # Final one-time epoch reset: wipe leaderboard rows AND clear every user's old referral_uid
        # so everyone gets a brand-new referral link from now on.
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS refer_rank_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        cursor.execute("SELECT value FROM refer_rank_meta WHERE key = 'leaderboard_reset_2026_12_16_v2'")
        if not cursor.fetchone():
            cursor.execute("DELETE FROM refer_rank_conversions")
            cursor.execute("DELETE FROM refer_rank_participants")
            cursor.execute("UPDATE users SET referral_uid = ''")
            cursor.execute(
                "INSERT OR REPLACE INTO refer_rank_meta (key, value) VALUES ('leaderboard_reset_2026_12_16_v2', ?)",
                (datetime.now(timezone.utc).isoformat(),)
            )

        # Backfill any existing participants stuck with placeholder names like "Devengers Builder"
        cursor.execute("SELECT value FROM refer_rank_meta WHERE key = 'backfill_placeholder_names_v1'")
        if not cursor.fetchone():
            cursor.execute("""
                SELECT p.id, p.display_name, p.email, u.name AS u_name, u.email AS u_email
                FROM refer_rank_participants p
                LEFT JOIN users u ON u.id = p.user_id
                WHERE TRIM(COALESCE(p.display_name, '')) = ''
                   OR LOWER(TRIM(p.display_name)) IN ('devengers builder', 'devengers member', 'unknown', 'user', 'null', 'none', 'n/a')
            """)
            bad_rows = cursor.fetchall()
            now_iso = datetime.now(timezone.utc).isoformat()
            updates = []
            for br in bad_rows:
                fixed = _resolve_display_name(br["display_name"] or "", br["u_name"] or "", br["email"] or br["u_email"] or "")
                if fixed and fixed.lower() not in _PLACEHOLDER_NAMES:
                    updates.append(("UPDATE refer_rank_participants SET display_name = ?, updated_at = ? WHERE id = ?", (fixed, now_iso, br["id"])))
            if updates:
                _exec_write_batch(conn, cursor, updates, chunk_size=100)
            cursor.execute(
                "INSERT OR REPLACE INTO refer_rank_meta (key, value) VALUES ('backfill_placeholder_names_v1', ?)",
                (now_iso,)
            )

        conn.commit()
    finally:
        conn.close()


def seed_default_refer_rank_event():
    """Seeds Hack Devengers 3.0 if no Refer Rank events exist yet (and migrates initial seed title)."""
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT COUNT(*) FROM refer_rank_events")
        if cursor.fetchone()[0] == 0:
            now_iso = datetime.now(timezone.utc).isoformat()
            cursor.execute("""
                INSERT INTO refer_rank_events (
                    id, slug, title, subtitle, unstop_url, sheet_csv_url,
                    prize_label, status, last_synced_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Active', ?, ?, ?)
            """, (
                "rre_hackdevengers30",
                "hackdevengers-30",
                "Hack Devengers 3.0",
                "Refer builders via your unique UID. Verified registrations climb the live leaderboard.",
                "https://unstop.com/hackathons/hack-devengers-30-devengers-1857389",
                "",
                "Win Mac Headphones, Apple Watch, AirPods & Unstop Goodies",
                now_iso,
                now_iso,
                now_iso,
            ))
            conn.commit()
        else:
            cursor.execute("""
                UPDATE refer_rank_events
                SET title = 'Hack Devengers 3.0',
                    slug = 'hackdevengers-30',
                    unstop_url = 'https://unstop.com/hackathons/hack-devengers-30-devengers-1857389'
                WHERE id IN ('rre_hacktivengers', 'rre_hackdevengers30')
                   OR LOWER(title) = 'hackdevengers 3.0'
            """)
            if cursor.rowcount:
                conn.commit()
    finally:
        conn.close()


_PLACEHOLDER_NAMES = {
    "", "devengers builder", "devengers member", "unknown", "user", "null", "none", "n/a", "na"
}


def _humanize_email_name(email: str) -> str:
    """Derives a clean, readable display name from an email's local part (never exposes the domain)."""
    local = (email or "").strip().split("@")[0]
    if not local:
        return ""
    cleaned = re.sub(r'[._\-+]+', ' ', local).strip()
    no_digits = re.sub(r'\s*\d+$', '', cleaned).strip()
    if len(re.sub(r'[^a-zA-Z]', '', no_digits)) >= 3:
        cleaned = no_digits
    cleaned = re.sub(r'\s+', ' ', cleaned)
    if not cleaned:
        return ""
    return " ".join(part.capitalize() for part in cleaned.split(" "))


def _resolve_display_name(primary_name: str = "", user_name: str = "", email: str = "") -> str:
    """Returns the best real display name, avoiding 'Devengers Builder' placeholders whenever possible."""
    p = (primary_name or "").strip()
    if p.lower() not in _PLACEHOLDER_NAMES:
        return p
    u = (user_name or "").strip()
    if u.lower() not in _PLACEHOLDER_NAMES:
        return u
    e_name = _humanize_email_name(email)
    if e_name:
        return e_name
    return "Devengers Builder"


def _slugify(text: str) -> str:
    s = re.sub(r'[^a-z0-9]+', '-', (text or '').strip().lower()).strip('-')
    return s or f"event-{uuid.uuid4().hex[:6]}"


def _normalize_google_sheet_csv_url(url: str) -> str:
    raw = (url or '').strip()
    if not raw:
        return ''
    if 'docs.google.com/spreadsheets' in raw and '/export' not in raw and 'output=csv' not in raw:
        m = re.search(r'/d/([a-zA-Z0-9_-]+)', raw)
        if m:
            sheet_id = m.group(1)
            gid_m = re.search(r'gid=(\d+)', raw)
            gid = gid_m.group(1) if gid_m else '0'
            return f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv&gid={gid}"
    return raw


def _extract_unstop_slug(url: str) -> str:
    raw = (url or '').strip().lower()
    if not raw:
        return ''
    m = re.search(r'unstop\.com/(?:u|p)/([a-zA-Z0-9._-]+)', raw)
    if m:
        return m.group(1).strip()
    parsed = urllib.parse.urlparse(raw)
    path_parts = [p for p in parsed.path.split('/') if p]
    return path_parts[-1] if path_parts else raw


def get_or_create_user_uid(user_id: str) -> str:
    """Returns a stable, unique DEV-XXXXXX referral UID for a user."""
    if not user_id:
        return ''
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT referral_uid FROM users WHERE id = ?", (user_id,))
        row = cursor.fetchone()
        existing = (row["referral_uid"] or "").strip() if row else ""
        if existing:
            return existing

        # Generate a brand-new unique DEV-XXXXXX code after reset (not tied to old SHA256 hashes)
        import secrets
        uid_code = f"DEV-{secrets.token_hex(3).upper()}"
        for _ in range(8):
            cursor.execute("SELECT id FROM users WHERE referral_uid = ? AND id != ?", (uid_code, user_id))
            if not cursor.fetchone():
                break
            uid_code = f"DEV-{secrets.token_hex(3).upper()}"

        cursor.execute("UPDATE users SET referral_uid = ? WHERE id = ?", (uid_code, user_id))
        conn.commit()
        return uid_code
    finally:
        conn.close()


def sync_registered_users_to_event(cursor, event_id: str) -> int:
    """
    Ensures every genuine registered Devengers user appears on the Refer Rank
    leaderboard (even with 0 verified registrations), excluding synthetic test/admin rows.
    """
    if not event_id:
        return 0
    now_iso = datetime.now(timezone.utc).isoformat()
    cursor.execute("""
        SELECT id, name, email, avatar_url, referral_uid, created_at
        FROM users
        WHERE COALESCE(role, 'user') != 'admin'
          AND LOWER(COALESCE(email, '')) NOT LIKE 'e2e_%'
          AND LOWER(COALESCE(email, '')) NOT LIKE 'sec_test_%'
          AND LOWER(COALESCE(email, '')) NOT LIKE '%@devengers.test'
          AND LOWER(COALESCE(email, '')) NOT IN ('student@devengers.org', 'student_verify_2026@devengers.org')
    """)
    users = cursor.fetchall()
    inserted = 0
    for u in users:
        u_id = u["id"]
        uid_code = (u["referral_uid"] or "").strip().upper()
        if not uid_code:
            digest = hashlib.sha256(f"devengers:{u_id}".encode("utf-8")).hexdigest().upper()
            uid_code = f"DEV-{digest[:6]}"
            cursor.execute("SELECT id FROM users WHERE referral_uid = ? AND id != ?", (uid_code, u_id))
            if cursor.fetchone():
                uid_code = f"DEV-{uuid.uuid4().hex[:6].upper()}"
            cursor.execute("UPDATE users SET referral_uid = ? WHERE id = ?", (uid_code, u_id))

        cursor.execute(
            "SELECT id, display_name FROM refer_rank_participants WHERE event_id = ? AND (user_id = ? OR uid_code = ?) LIMIT 1",
            (event_id, u_id, uid_code)
        )
        existing_row = cursor.fetchone()
        resolved_name = _resolve_display_name(u["name"] or "", "", u["email"] or "")
        if existing_row:
            cur_name = (existing_row["display_name"] or "").strip()
            if cur_name.lower() in _PLACEHOLDER_NAMES and resolved_name.lower() not in _PLACEHOLDER_NAMES:
                cursor.execute(
                    "UPDATE refer_rank_participants SET display_name = ?, updated_at = ? WHERE id = ?",
                    (resolved_name, now_iso, existing_row["id"])
                )
            continue

        cursor.execute("""
            INSERT OR IGNORE INTO refer_rank_participants (
                id, event_id, user_id, uid_code, display_name, email, avatar_url,
                user_unstop_link, verified_registrations, raw_clicks,
                admin_bonus, admin_rank_override, is_admin_managed, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, 0, 0, NULL, 0, ?, ?)
        """, (
            f"rrp_{uuid.uuid4().hex[:10]}",
            event_id,
            u_id,
            uid_code,
            resolved_name,
            (u["email"] or "").strip().lower(),
            u["avatar_url"] or "",
            u["created_at"] or now_iso,
            now_iso,
        ))
        inserted += 1
    return inserted


def ensure_user_enrolled_in_active_events(user: dict) -> None:
    """Auto-enrolls a newly registered or signed-in user into all active Refer Rank events."""
    if not user or not user.get("id") or user.get("role") == "admin":
        return
    email_lower = (user.get("email") or "").strip().lower()
    if email_lower.startswith(("e2e_", "sec_test_")) or email_lower.endswith("@devengers.test"):
        return
    uid_code = get_or_create_user_uid(user["id"])
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT id FROM refer_rank_events WHERE status = 'Active'")
        events = cursor.fetchall()
        inserted_any = False
        resolved_name = _resolve_display_name(user.get("name") or "", "", email_lower)
        for ev in events:
            cursor.execute(
                "SELECT id, display_name FROM refer_rank_participants WHERE event_id = ? AND (user_id = ? OR uid_code = ?) LIMIT 1",
                (ev["id"], user["id"], uid_code)
            )
            existing_ev = cursor.fetchone()
            if existing_ev:
                if (existing_ev["display_name"] or "").strip().lower() in _PLACEHOLDER_NAMES and resolved_name.lower() not in _PLACEHOLDER_NAMES:
                    cursor.execute(
                        "UPDATE refer_rank_participants SET display_name = ?, updated_at = ? WHERE id = ?",
                        (resolved_name, now_iso, existing_ev["id"])
                    )
                    inserted_any = True
                continue
            cursor.execute("""
                INSERT OR IGNORE INTO refer_rank_participants (
                    id, event_id, user_id, uid_code, display_name, email, avatar_url,
                    user_unstop_link, verified_registrations, raw_clicks,
                    admin_bonus, admin_rank_override, is_admin_managed, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, 0, 0, NULL, 0, ?, ?)
            """, (
                f"rrp_{uuid.uuid4().hex[:10]}",
                ev["id"],
                user["id"],
                uid_code,
                resolved_name,
                email_lower,
                user.get("avatar_url") or "",
                now_iso,
                now_iso,
            ))
            inserted_any = True
        conn.commit()
        if inserted_any:
            invalidate_refer_rank_cache()
    except Exception:
        pass
    finally:
        conn.close()


def _resolve_event_by_id_or_slug(cursor, id_or_slug: str):
    key = (id_or_slug or '').strip()
    if key:
        cursor.execute("SELECT * FROM refer_rank_events WHERE id = ? OR slug = ?", (key, key.lower()))
        row = cursor.fetchone()
        if row:
            return row
    cursor.execute("SELECT * FROM refer_rank_events WHERE status = 'Active' ORDER BY created_at DESC LIMIT 1")
    return cursor.fetchone()


def list_events(include_admin: bool = False) -> list:
    now_mono = time.monotonic()
    if not include_admin:
        with _cache_lock:
            cached = _events_cache.get("public")
            if cached is not None and (now_mono - _events_cache["ts"]) < _EVENTS_CACHE_TTL:
                return cached

    conn = get_connection()
    cursor = conn.cursor()
    try:
        where_clause = "" if include_admin else "WHERE e.status = 'Active'"
        cursor.execute(f"""
            SELECT e.*, COALESCE(p.cnt, 0) AS participant_count
            FROM refer_rank_events e
            LEFT JOIN (
                SELECT event_id, COUNT(*) AS cnt
                FROM refer_rank_participants
                GROUP BY event_id
            ) p ON p.event_id = e.id
            {where_clause}
            ORDER BY e.created_at DESC
        """)
        rows = cursor.fetchall()
        results = []
        for r in rows:
            p_count = int(r["participant_count"] or 0)
            last_sync = r["last_synced_at"] or r["updated_at"]
            next_sync = _compute_next_sync_iso(last_sync)
            item = {
                "id": r["id"],
                "slug": r["slug"],
                "title": r["title"],
                "subtitle": r["subtitle"] or "",
                "unstop_url": r["unstop_url"],
                "prize_label": r["prize_label"] or "",
                "status": r["status"],
                "participant_count": p_count,
                "last_synced_at": last_sync,
                "next_sync_at": next_sync,
                "sync_interval_minutes": SYNC_INTERVAL_SECONDS // 60,
            }
            if include_admin:
                item["sheet_csv_url"] = r["sheet_csv_url"] or ""
                item["ref_prefix"] = r["ref_prefix"] if "ref_prefix" in r.keys() else ""
                item["created_at"] = r["created_at"]
            results.append(item)
        if not include_admin:
            with _cache_lock:
                _events_cache["ts"] = time.monotonic()
                _events_cache["public"] = results
        return results
    finally:
        conn.close()


def _compute_next_sync_iso(last_sync_iso: str) -> str:
    try:
        dt = datetime.fromisoformat(last_sync_iso.replace("Z", "+00:00"))
        nxt = dt + timedelta(seconds=SYNC_INTERVAL_SECONDS)
        return nxt.isoformat()
    except Exception:
        return (datetime.now(timezone.utc) + timedelta(seconds=SYNC_INTERVAL_SECONDS)).isoformat()


def admin_upsert_event(payload: dict) -> dict:
    event_id = (payload.get("id") or "").strip()
    title = (payload.get("title") or "").strip()
    unstop_url = (payload.get("unstop_url") or "").strip()
    subtitle = (payload.get("subtitle") or "").strip()
    sheet_csv_url = (payload.get("sheet_csv_url") or "").strip()
    ref_prefix = (payload.get("ref_prefix") or "").strip()
    prize_label = (payload.get("prize_label") or "").strip()
    status = (payload.get("status") or "Active").strip()
    if status not in ("Active", "Paused", "Ended"):
        status = "Active"

    if not title or not unstop_url:
        raise ValueError("Event title and Unstop URL are required.")
    if not re.match(r'^https?://', unstop_url, re.I):
        raise ValueError("Unstop URL must start with http:// or https://")

    now_iso = datetime.now(timezone.utc).isoformat()
    slug_base = _slugify(payload.get("slug") or title)

    conn = get_connection()
    cursor = conn.cursor()
    try:
        if event_id:
            cursor.execute("SELECT id, slug FROM refer_rank_events WHERE id = ?", (event_id,))
            existing = cursor.fetchone()
            if existing:
                cursor.execute("""
                    UPDATE refer_rank_events
                    SET title = ?, subtitle = ?, unstop_url = ?, sheet_csv_url = ?,
                        ref_prefix = ?, prize_label = ?, status = ?, updated_at = ?
                    WHERE id = ?
                """, (title, subtitle, unstop_url, sheet_csv_url, ref_prefix, prize_label, status, now_iso, event_id))
                conn.commit()
                invalidate_refer_rank_cache()
                return {"id": event_id, "slug": existing["slug"]}

        new_id = f"rre_{slug_base}_{uuid.uuid4().hex[:5]}"
        slug = slug_base
        cursor.execute("SELECT id FROM refer_rank_events WHERE slug = ?", (slug,))
        if cursor.fetchone():
            slug = f"{slug_base}-{uuid.uuid4().hex[:4]}"

        cursor.execute("""
            INSERT INTO refer_rank_events (
                id, slug, title, subtitle, unstop_url, sheet_csv_url, ref_prefix,
                prize_label, status, last_synced_at, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (new_id, slug, title, subtitle, unstop_url, sheet_csv_url, ref_prefix, prize_label, status, now_iso, now_iso, now_iso))
        conn.commit()
        invalidate_refer_rank_cache()
        return {"id": new_id, "slug": slug}
    finally:
        conn.close()


def admin_delete_event(event_id: str) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM refer_rank_conversions WHERE event_id = ?", (event_id,))
        cursor.execute("DELETE FROM refer_rank_participants WHERE event_id = ?", (event_id,))
        cursor.execute("DELETE FROM refer_rank_events WHERE id = ?", (event_id,))
        deleted = cursor.rowcount > 0
        conn.commit()
        if deleted:
            invalidate_refer_rank_cache()
        return deleted
    finally:
        conn.close()


def _recount_participant_verified(cursor, event_id: str, uid_code: str):
    cursor.execute("""
        SELECT COUNT(*) FROM refer_rank_conversions
        WHERE event_id = ? AND referrer_uid = ? AND status IN ('Registered', 'Verified')
    """, (event_id, uid_code))
    conv_cnt = int(cursor.fetchone()[0] or 0)
    cursor.execute("""
        SELECT external_bi_count FROM refer_rank_participants
        WHERE event_id = ? AND uid_code = ?
        LIMIT 1
    """, (event_id, uid_code))
    row = cursor.fetchone()
    bi_cnt = int(row["external_bi_count"] or 0) if row and "external_bi_count" in row.keys() else 0
    best_cnt = max(conv_cnt, bi_cnt)
    cursor.execute("""
        UPDATE refer_rank_participants
        SET verified_registrations = ?, updated_at = ?
        WHERE event_id = ? AND uid_code = ?
    """, (best_cnt, datetime.now(timezone.utc).isoformat(), event_id, uid_code))


def _exec_write_batch(conn, cursor, queries: list, chunk_size: int = 100):
    """Executes write SQL statements in batched Turso pipeline requests (or cursor on SQLite)."""
    if not queries:
        return
    if hasattr(conn, "execute_batch"):
        for idx in range(0, len(queries), chunk_size):
            conn.execute_batch(queries[idx:idx + chunk_size])
    else:
        for sql_stmt, params in queries:
            cursor.execute(sql_stmt, params)


def _apply_aggregated_ref_counts(conn, cursor, evt, counts_map: dict, now_iso: str, replace_counts: bool = False) -> dict:
    """
    Matches aggregated {ref_code: count} totals against event participants using batched queries
    (1-3 Turso pipeline requests total instead of N+1 per participant) without storing CSV rows.
    """
    normalized_counts = {}
    for k, v in (counts_map or {}).items():
        key = str(k or "").strip().lower()
        if not key or key in ("-", "null", "none", "n/a", "na", "undefined"):
            continue
        try:
            cnt_val = max(0, int(v or 0))
        except (TypeError, ValueError):
            continue
        normalized_counts[key] = normalized_counts.get(key, 0) + cnt_val

    ref_prefix = (evt["ref_prefix"] if "ref_prefix" in evt.keys() else "") or ""

    # Upfront reads (3 queries total regardless of 10 or 5,000 participants)
    cursor.execute("SELECT * FROM refer_rank_participants WHERE event_id = ?", (evt["id"],))
    parts = [dict(r) for r in cursor.fetchall()]

    cursor.execute("""
        SELECT UPPER(referrer_uid) AS uid, COUNT(*) AS cnt
        FROM refer_rank_conversions
        WHERE event_id = ? AND source != 'sheet_sync' AND status IN ('Registered', 'Verified')
        GROUP BY UPPER(referrer_uid)
    """, (evt["id"],))
    conv_cnt_by_uid = {str(r["uid"] or "").upper(): int(r["cnt"] or 0) for r in cursor.fetchall()}

    write_queries = [
        ("DELETE FROM refer_rank_conversions WHERE event_id = ? AND source = 'sheet_sync'", (evt["id"],))
    ]

    # Auto-materialize any registered Devengers user whose referral_uid appears in Unstop Ref Code
    existing_uids = {(p.get("uid_code") or "").upper() for p in parts}
    if normalized_counts:
        cursor.execute("SELECT id, name, email, avatar_url, referral_uid FROM users WHERE COALESCE(referral_uid, '') != ''")
        ref_keys = list(normalized_counts.keys())
        for u in cursor.fetchall():
            u_uid = (u["referral_uid"] or "").upper().strip()
            if not u_uid or u_uid in existing_uids:
                continue
            compact_u = u_uid.replace("-", "").lower()
            u_low = u_uid.lower()
            pref_u = f"{ref_prefix.strip()}{compact_u}".lower() if ref_prefix.strip() else ""
            if (
                u_low in normalized_counts
                or compact_u in normalized_counts
                or (pref_u and pref_u in normalized_counts)
                or any(u_low in rk or compact_u in rk for rk in ref_keys)
            ):
                new_pid = f"rrp_{uuid.uuid4().hex[:10]}"
                disp_name = _resolve_display_name(u["name"] or "", "", u["email"] or "")
                u_email = (u["email"] or "").lower()
                u_avatar = u["avatar_url"] or ""
                write_queries.append((
                    """
                    INSERT OR IGNORE INTO refer_rank_participants (
                        id, event_id, user_id, uid_code, display_name, email, avatar_url,
                        user_unstop_link, verified_registrations, raw_clicks,
                        admin_bonus, admin_rank_override, is_admin_managed, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, 0, 0, NULL, 0, ?, ?)
                    """,
                    (new_pid, evt["id"], u["id"], u_uid, disp_name, u_email, u_avatar, now_iso, now_iso),
                ))
                parts.append({
                    "id": new_pid,
                    "event_id": evt["id"],
                    "user_id": u["id"],
                    "uid_code": u_uid,
                    "custom_ref_tag": "",
                    "external_bi_count": 0,
                    "verified_registrations": 0,
                })
                existing_uids.add(u_uid)

    matched = 0
    for p in parts:
        uid_code = (p.get("uid_code") or "").upper()
        compact_uid = uid_code.replace("-", "")
        c_tag = (p.get("custom_ref_tag") or "").strip().lower()
        candidates = []
        if c_tag:
            candidates.append(c_tag)
        if ref_prefix.strip():
            candidates.append(f"{ref_prefix.strip()}{compact_uid}".lower())
            candidates.append(f"{ref_prefix.strip()}{uid_code}".lower())
        candidates.append(uid_code.lower())
        candidates.append(compact_uid.lower())

        synced_total = 0
        matched_here = False
        for cand in dict.fromkeys(candidates):
            if cand in normalized_counts:
                synced_total = max(synced_total, normalized_counts[cand])
                matched_here = True
        if not matched_here:
            for ref_k, ref_val in normalized_counts.items():
                if uid_code.lower() in ref_k or compact_uid.lower() in ref_k:
                    synced_total += ref_val
                    matched_here = True

        conv_cnt = conv_cnt_by_uid.get(uid_code, 0)
        old_bi = int(p.get("external_bi_count") or 0)
        old_ver = int(p.get("verified_registrations") or 0)

        if matched_here:
            new_ver = max(conv_cnt, synced_total)
            matched += 1
            if old_bi != synced_total or old_ver != new_ver:
                write_queries.append((
                    "UPDATE refer_rank_participants SET external_bi_count = ?, verified_registrations = ?, updated_at = ? WHERE id = ?",
                    (synced_total, new_ver, now_iso, p["id"]),
                ))
        elif replace_counts:
            new_ver = conv_cnt
            if old_bi != 0 or old_ver != new_ver:
                write_queries.append((
                    "UPDATE refer_rank_participants SET external_bi_count = 0, verified_registrations = ?, updated_at = ? WHERE id = ?",
                    (new_ver, now_iso, p["id"]),
                ))

    write_queries.append(("UPDATE refer_rank_events SET last_synced_at = ? WHERE id = ?", (now_iso, evt["id"])))
    _exec_write_batch(conn, cursor, write_queries, chunk_size=100)

    return {
        "matched": matched,
        "skipped": max(0, len(normalized_counts) - matched),
        "ref_rows": len(normalized_counts),
    }


def build_outbound_unstop_url(unstop_url: str, uid_code: str, ref_prefix: str = "", custom_ref_tag: str = "") -> str:
    """
    Builds the exact outbound tracking URL for Unstop / Trackier (gotrackier.io):
    - Supports `{UID}` placeholder directly inside Admin's URL.
    - Preserves Trackier campaign_id/pub_id/source while attaching p1/sub1.
    - Attaches `lb=<ref_prefix><uid>` (and `ref=<...>`) so Unstop stores the UID in Ref Id / Ref Code automatically.
    """
    base = (unstop_url or "").strip()
    if not base:
        return ""
    clean_uid = re.sub(r'[^A-Za-z0-9_-]', '', (uid_code or "").upper())
    compact_uid = clean_uid.replace("-", "")
    tag = (custom_ref_tag or "").strip() or (f"{ref_prefix.strip()}{compact_uid}" if (ref_prefix or "").strip() else clean_uid)

    if "{UID}" in base or "{uid}" in base:
        return base.replace("{UID}", urllib.parse.quote(tag)).replace("{uid}", urllib.parse.quote(tag))

    parsed = urllib.parse.urlparse(base)
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    if "gotrackier.io" in parsed.netloc.lower():
        qs["p1"] = [tag]
        qs["sub1"] = [tag]
        qs["sub_id"] = [clean_uid]
    else:
        qs["lb"] = [tag]
        if "ref" not in qs:
            qs["ref"] = [tag]
        qs["utm_source"] = ["devengers"]
        qs["utm_medium"] = ["refer"]
        qs["utm_campaign"] = [clean_uid]
    new_query = urllib.parse.urlencode(qs, doseq=True)
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment))


def enroll_user_in_event(user: dict, event_id_or_slug: str, user_unstop_link: str = "") -> dict:
    """Enrolls the signed-in user in a Refer Rank event, saves their Unstop link, and builds their referral URL."""
    user_id = user["id"]
    uid_code = get_or_create_user_uid(user_id)
    now_iso = datetime.now(timezone.utc).isoformat()
    clean_link = (user_unstop_link or "").strip()

    if clean_link and not re.match(r'^https?://', clean_link, re.I):
        raise ValueError("Please paste a valid Unstop link starting with https://")

    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            raise ValueError("No active Refer Rank event found.")
        event_id = evt["id"]

        cursor.execute("SELECT name, email, avatar_url FROM users WHERE id = ?", (user_id,))
        u_row = cursor.fetchone()
        email = ((u_row["email"] if u_row else user.get("email")) or "").strip().lower()
        display_name = _resolve_display_name(u_row["name"] if u_row else "", user.get("name") or "", email)
        avatar_url = (u_row["avatar_url"] if u_row else "") or ""

        cursor.execute("""
            SELECT * FROM refer_rank_participants
            WHERE event_id = ? AND (user_id = ? OR uid_code = ?)
        """, (event_id, user_id, uid_code))
        existing = cursor.fetchone()

        if existing:
            next_unstop = clean_link if clean_link else (existing["user_unstop_link"] or "")
            cursor.execute("""
                UPDATE refer_rank_participants
                SET display_name = ?, email = ?, avatar_url = ?, user_unstop_link = ?, updated_at = ?
                WHERE id = ?
            """, (display_name, email, avatar_url, next_unstop, now_iso, existing["id"]))
        else:
            p_id = f"rrp_{uuid.uuid4().hex[:10]}"
            cursor.execute("""
                INSERT INTO refer_rank_participants (
                    id, event_id, user_id, uid_code, display_name, email, avatar_url,
                    user_unstop_link, verified_registrations, raw_clicks,
                    admin_bonus, admin_rank_override, is_admin_managed, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, NULL, 0, ?, ?)
            """, (p_id, event_id, user_id, uid_code, display_name, email, avatar_url, clean_link, now_iso, now_iso))

        conn.commit()
        invalidate_refer_rank_cache()
    finally:
        conn.close()

    return get_user_refer_status(user, event_id_or_slug)


def get_user_refer_status(user: dict | None, event_id_or_slug: str = "") -> dict:
    """Returns signed-in user's UID, saved Unstop link, share link, and live public rank for the event."""
    evt_key = (event_id_or_slug or "").strip().lower()
    if not user:
        # Fast path for anonymous visitors & referral link clickers using cached public events
        events = list_events(include_admin=False)
        matched_evt = None
        if evt_key:
            matched_evt = next(
                (e for e in events if (e.get("id") or "").lower() == evt_key or (e.get("slug") or "").lower() == evt_key),
                None
            )
        if not matched_evt and events:
            matched_evt = events[0]
        if matched_evt:
            return {
                "authenticated": False,
                "event": {
                    "id": matched_evt["id"],
                    "slug": matched_evt["slug"],
                    "title": matched_evt["title"],
                    "subtitle": matched_evt.get("subtitle") or "",
                    "unstop_url": matched_evt["unstop_url"],
                    "last_synced_at": matched_evt["last_synced_at"],
                    "next_sync_at": matched_evt["next_sync_at"],
                },
            }

    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            return {"authenticated": bool(user), "event": None}

        event_dict = {
            "id": evt["id"],
            "slug": evt["slug"],
            "title": evt["title"],
            "subtitle": evt["subtitle"] or "",
            "unstop_url": evt["unstop_url"],
            "last_synced_at": evt["last_synced_at"] or evt["updated_at"],
            "next_sync_at": _compute_next_sync_iso(evt["last_synced_at"] or evt["updated_at"]),
        }

        if not user:
            return {"authenticated": False, "event": event_dict}

        user_id = user["id"]
        uid_code = get_or_create_user_uid(user_id)
        cursor.execute("SELECT name, email, avatar_url FROM users WHERE id = ?", (user_id,))
        u_row = cursor.fetchone()
        display_name = _resolve_display_name(
            u_row["name"] if u_row else "",
            user.get("name") or "",
            (u_row["email"] if u_row else user.get("email")) or "",
        )

        cursor.execute("""
            SELECT user_unstop_link FROM refer_rank_participants
            WHERE event_id = ? AND (user_id = ? OR uid_code = ?)
            LIMIT 1
        """, (evt["id"], user_id, uid_code))
        entry = cursor.fetchone()

        # Check current public rank from cached sorted leaderboard
        board = get_public_leaderboard(evt["id"])
        my_row = next((r for r in board["leaderboard"] if r["uid_code"] == uid_code), None)

        return {
            "authenticated": True,
            "event": event_dict,
            "uid_code": uid_code,
            "display_name": display_name,
            "email": (u_row["email"] if u_row else user.get("email")) or "",
            "enrolled": bool(entry),
            "user_unstop_link": (entry["user_unstop_link"] or "") if entry else "",
            "my_rank": my_row["rank"] if my_row else None,
            "my_registrations": my_row["registrations"] if my_row else 0,
            "share_path": f"/r/{urllib.parse.quote(uid_code)}",
        }
    finally:
        conn.close()


def get_referrer_preview(uid_code: str, event_id_or_slug: str = "") -> dict | None:
    """Looks up referrer display info for landing visitors arriving via /r/DEV-XXXXXX (TTL cached for 1,000+ bursts)."""
    code = (uid_code or "").strip().upper()
    if not code:
        return None
    cache_key = ((event_id_or_slug or "").strip().lower(), code)
    now_mono = time.monotonic()
    with _cache_lock:
        cached = _referrer_cache.get(cache_key)
        if cached is not None and (now_mono - cached["ts"]) < _REFERRER_CACHE_TTL:
            return cached["data"]

    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            return None
        cursor.execute("""
            SELECT display_name, uid_code, custom_ref_tag FROM refer_rank_participants
            WHERE event_id = ? AND uid_code = ?
            LIMIT 1
        """, (evt["id"], code))
        row = cursor.fetchone()
        ref_prefix = evt["ref_prefix"] if "ref_prefix" in evt.keys() else ""
        preview = None
        if row:
            c_tag = row["custom_ref_tag"] if "custom_ref_tag" in row.keys() else ""
            preview = {
                "uid_code": row["uid_code"],
                "display_name": row["display_name"],
                "event_id": evt["id"],
                "event_slug": evt["slug"],
                "event_title": evt["title"],
                "unstop_url": evt["unstop_url"],
                "outbound_unstop_url": build_outbound_unstop_url(evt["unstop_url"], row["uid_code"], ref_prefix, c_tag),
            }
        else:
            cursor.execute("SELECT name, referral_uid FROM users WHERE referral_uid = ? LIMIT 1", (code,))
            u = cursor.fetchone()
            if u:
                preview = {
                    "uid_code": u["referral_uid"],
                    "display_name": u["name"] or "Devengers Member",
                    "event_id": evt["id"],
                    "event_slug": evt["slug"],
                    "event_title": evt["title"],
                    "unstop_url": evt["unstop_url"],
                    "outbound_unstop_url": build_outbound_unstop_url(evt["unstop_url"], u["referral_uid"], ref_prefix, ""),
                }

        with _cache_lock:
            if len(_referrer_cache) > 2000:
                _referrer_cache.clear()
            _referrer_cache[cache_key] = {"ts": time.monotonic(), "data": preview}
        return preview
    finally:
        conn.close()


def record_raw_click(event_id_or_slug: str, referrer_uid: str):
    """Records link clicks in RAM and flushes batched updates asynchronously so 1,000+ concurrent clicks never block."""
    code = (referrer_uid or "").strip().upper()
    if not code:
        return
    evt_key = (event_id_or_slug or "").strip().lower()
    with _clicks_lock:
        _pending_clicks[(evt_key, code)] = _pending_clicks.get((evt_key, code), 0) + 1
    _maybe_flush_clicks_async()


def confirm_verified_referral(referred_user: dict, event_id_or_slug: str, referrer_uid: str, referred_unstop_link: str = "") -> dict:
    """
    Records a real registration attribution once the referred friend signs in
    with their own account and confirms registration for the campaign.
    Prevents self-referrals and duplicate counting per event + user.
    """
    code = (referrer_uid or "").strip().upper()
    if not code:
        raise ValueError("Missing referral UID code.")
    ref_link = (referred_unstop_link or "").strip()
    if ref_link and not re.match(r'^https?://', ref_link, re.I):
        ref_link = ""

    my_uid = get_or_create_user_uid(referred_user["id"])
    if my_uid.upper() == code:
        raise ValueError("Self-referrals are not allowed. Share your link with friends to rank up.")

    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            raise ValueError("Active Refer Rank event not found.")
        event_id = evt["id"]

        # Verify referrer exists (or materialize from users table if they have a UID)
        cursor.execute("SELECT * FROM refer_rank_participants WHERE event_id = ? AND uid_code = ?", (event_id, code))
        ref_part = cursor.fetchone()
        if not ref_part:
            cursor.execute("SELECT id, name, email, avatar_url FROM users WHERE referral_uid = ?", (code,))
            ref_user = cursor.fetchone()
            if not ref_user:
                raise ValueError("Invalid referral UID.")
            cursor.execute("""
                INSERT INTO refer_rank_participants (
                    id, event_id, user_id, uid_code, display_name, email, avatar_url,
                    user_unstop_link, verified_registrations, raw_clicks,
                    admin_bonus, admin_rank_override, is_admin_managed, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, 0, 0, NULL, 0, ?, ?)
            """, (
                f"rrp_{uuid.uuid4().hex[:10]}",
                event_id,
                ref_user["id"],
                code,
                ref_user["name"] or "Devengers Member",
                (ref_user["email"] or "").lower(),
                ref_user["avatar_url"] or "",
                now_iso,
                now_iso,
            ))

        # Prevent duplicate registration by same user/email on same event across ANY referrer
        cursor.execute("""
            SELECT id, referrer_uid FROM refer_rank_conversions
            WHERE event_id = ? AND (referred_user_id = ? OR (referred_email != '' AND referred_email = ?))
        """, (event_id, referred_user["id"], (referred_user.get("email") or "").lower()))
        dup = cursor.fetchone()
        if dup:
            raise ValueError("Your registration for this event is already verified.")

        cursor.execute("""
            INSERT INTO refer_rank_conversions (
                id, event_id, referrer_uid, referred_user_id, referred_email,
                referred_name, referred_unstop_link, status, source, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Registered', 'referral_flow', ?, ?)
        """, (
            f"rrc_{uuid.uuid4().hex[:10]}",
            event_id,
            code,
            referred_user["id"],
            (referred_user.get("email") or "").lower(),
            referred_user.get("name") or "",
            ref_link,
            now_iso,
            now_iso,
        ))
        _recount_participant_verified(cursor, event_id, code)
        conn.commit()
        invalidate_refer_rank_cache()
        return {"success": True, "message": "Registration verified and attributed!"}
    finally:
        conn.close()


def _compute_ranked_entries(rows) -> list:
    """
    Computes exact deterministic leaderboard order:
    - Pinned entries (admin_rank_override = 1..N) claim their exact target rank slots cleanly.
      Any colliding override is placed at/after its requested slot (never jumping forward into #1).
    - Unpinned entries fill remaining slots sorted strictly by:
      effective_score DESC -> verified_registrations DESC -> created_at ASC -> display_name ASC -> id ASC.
    """
    enriched = []
    for r in rows:
        verified_cnt = max(0, int(r["verified_registrations"] or 0))
        bonus_cnt = int(r["admin_bonus"] or 0)
        effective_score = max(0, verified_cnt + bonus_cnt)
        override = r["admin_rank_override"]
        ovr_int = int(override) if override is not None and str(override).strip() != "" and int(override) > 0 else None
        enriched.append({
            "row": r,
            "verified_cnt": verified_cnt,
            "effective_score": effective_score,
            "override": ovr_int,
        })

    pinned = [x for x in enriched if x["override"] is not None]
    pinned.sort(key=lambda x: (x["override"], -x["effective_score"], -x["verified_cnt"], x["row"]["created_at"] or "", x["row"]["id"]))
    unpinned = [x for x in enriched if x["override"] is None]
    unpinned.sort(key=lambda x: (-x["effective_score"], -x["verified_cnt"], x["row"]["created_at"] or "", (x["row"]["display_name"] or "").lower(), x["row"]["id"]))

    total = len(enriched)
    slots = [None] * total
    overflow = []
    for item in pinned:
        idx = min(total - 1, max(0, item["override"] - 1)) if total > 0 else 0
        if total > 0 and slots[idx] is None:
            slots[idx] = item
        else:
            overflow.append(item)

    # Place any overflow pinned entries at or after their requested slot (never jumping above)
    for item in overflow:
        req_idx = min(total - 1, max(0, item["override"] - 1))
        placed = False
        for j in range(req_idx, total):
            if slots[j] is None:
                slots[j] = item
                placed = True
                break
        if not placed:
            for j in range(req_idx - 1, -1, -1):
                if slots[j] is None:
                    slots[j] = item
                    placed = True
                    break

    u_idx = 0
    for i in range(total):
        if slots[i] is None and u_idx < len(unpinned):
            slots[i] = unpinned[u_idx]
            u_idx += 1

    out = []
    for rank_pos, item in enumerate(slots, 1):
        if not item:
            continue
        r = item["row"]
        out.append({
            "rank": rank_pos,
            "entry": r,
            "effective_score": item["effective_score"],
        })
    return out


def get_public_leaderboard(event_id_or_slug: str = "") -> dict:
    """
    Returns clean public leaderboard ONLY (TTL cached for 45s for 1,000+ concurrent traffic).
    Strictly omits admin_bonus, admin_rank_override, is_admin_managed, email, and raw_clicks.
    """
    cache_key = (event_id_or_slug or "").strip().lower()
    now_mono = time.monotonic()
    with _cache_lock:
        cached = _leaderboard_cache.get(cache_key)
        if cached is not None and (now_mono - cached["ts"]) < _LEADERBOARD_CACHE_TTL:
            return cached["data"]

    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            return {"event": None, "leaderboard": []}

        cursor.execute("""
            SELECT p.*, u.name AS _u_name, u.email AS _u_email, u.avatar_url AS _u_avatar
            FROM refer_rank_participants p
            LEFT JOIN users u ON u.id = p.user_id
            WHERE p.event_id = ?
        """, (evt["id"],))
        rows = cursor.fetchall()
        ranked = _compute_ranked_entries(rows)

        public_rows = []
        for item in ranked:
            r = item["entry"]
            r_keys = r.keys()
            resolved_name = _resolve_display_name(
                r["display_name"] or "",
                r["_u_name"] if "_u_name" in r_keys and r["_u_name"] else "",
                (r["email"] or "") or (r["_u_email"] if "_u_email" in r_keys and r["_u_email"] else ""),
            )
            public_rows.append({
                "rank": item["rank"],
                "uid_code": r["uid_code"],
                "display_name": resolved_name,
                "avatar_url": (r["avatar_url"] or "") or (r["_u_avatar"] if "_u_avatar" in r_keys and r["_u_avatar"] else ""),
                "registrations": item["effective_score"],
                "joined_at": r["created_at"],
            })

        last_sync = evt["last_synced_at"] or evt["updated_at"]
        _maybe_trigger_stale_sync(evt["id"], evt["status"], evt["sheet_csv_url"] or "", last_sync)
        payload = {
            "event": {
                "id": evt["id"],
                "slug": evt["slug"],
                "title": evt["title"],
                "subtitle": evt["subtitle"] or "",
                "unstop_url": evt["unstop_url"],
                "prize_label": evt["prize_label"] or "",
                "status": evt["status"],
                "last_synced_at": last_sync,
                "next_sync_at": _compute_next_sync_iso(last_sync),
            },
            "leaderboard": public_rows,
        }
        with _cache_lock:
            _leaderboard_cache[cache_key] = {"ts": time.monotonic(), "data": payload}
            _leaderboard_cache[evt["id"].lower()] = {"ts": time.monotonic(), "data": payload}
            _leaderboard_cache[evt["slug"].lower()] = {"ts": time.monotonic(), "data": payload}
        return payload
    finally:
        conn.close()


def admin_list_participants(event_id_or_slug: str = "") -> dict:
    """Admin-only view including raw clicks, admin bonus, rank override, and emails."""
    flush_pending_clicks()
    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            return {"event": None, "participants": []}

        cursor.execute("""
            SELECT p.*, u.name AS _u_name, u.email AS _u_email
            FROM refer_rank_participants p
            LEFT JOIN users u ON u.id = p.user_id
            WHERE p.event_id = ?
        """, (evt["id"],))
        rows = cursor.fetchall()
        ranked = _compute_ranked_entries(rows)

        items = []
        for item in ranked:
            r = item["entry"]
            r_keys = r.keys()
            resolved_name = _resolve_display_name(
                r["display_name"] or "",
                r["_u_name"] if "_u_name" in r_keys and r["_u_name"] else "",
                (r["email"] or "") or (r["_u_email"] if "_u_email" in r_keys and r["_u_email"] else ""),
            )
            items.append({
                "id": r["id"],
                "rank": item["rank"],
                "uid_code": r["uid_code"],
                "display_name": resolved_name,
                "email": r["email"] or (r["_u_email"] if "_u_email" in r_keys and r["_u_email"] else ""),
                "user_unstop_link": r["user_unstop_link"] or "",
                "custom_ref_tag": r["custom_ref_tag"] if "custom_ref_tag" in r.keys() else "",
                "external_bi_count": int(r["external_bi_count"] or 0) if "external_bi_count" in r.keys() else 0,
                "verified_registrations": int(r["verified_registrations"] or 0),
                "raw_clicks": int(r["raw_clicks"] or 0),
                "admin_bonus": int(r["admin_bonus"] or 0),
                "admin_rank_override": r["admin_rank_override"],
                "effective_score": item["effective_score"],
                "is_admin_managed": bool(r["is_admin_managed"]),
                "updated_at": r["updated_at"],
            })
        return {
            "event": {"id": evt["id"], "title": evt["title"], "slug": evt["slug"], "sheet_csv_url": evt["sheet_csv_url"] or ""},
            "participants": items,
        }
    finally:
        conn.close()


def admin_upsert_participant(payload: dict) -> dict:
    """Admin can silently add any user or update bonus points / forced rank slot."""
    event_id_or_slug = (payload.get("event_id") or "").strip()
    display_name = (payload.get("display_name") or "").strip()
    uid_code = (payload.get("uid_code") or "").strip().upper()
    email = (payload.get("email") or "").strip().lower()
    user_unstop_link = (payload.get("user_unstop_link") or "").strip()
    custom_ref_tag = (payload.get("custom_ref_tag") or "").strip()
    admin_bonus = int(payload.get("admin_bonus") or 0)
    raw_override = payload.get("admin_rank_override")
    rank_override = None
    if raw_override is not None and str(raw_override).strip() != "":
        val = int(raw_override)
        if val > 0:
            rank_override = val

    if not display_name:
        raise ValueError("Display name is required.")

    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            raise ValueError("Refer Rank event not found.")
        event_id = evt["id"]

        entry_id = (payload.get("id") or "").strip()
        if not uid_code:
            uid_code = f"DEV-{uuid.uuid4().hex[:6].upper()}"

        if entry_id:
            cursor.execute("SELECT id FROM refer_rank_participants WHERE id = ?", (entry_id,))
            if cursor.fetchone():
                cursor.execute("""
                    UPDATE refer_rank_participants
                    SET display_name = ?, uid_code = ?, email = ?, user_unstop_link = ?, custom_ref_tag = ?,
                        admin_bonus = ?, admin_rank_override = ?, is_admin_managed = 1, updated_at = ?
                    WHERE id = ?
                """, (display_name, uid_code, email, user_unstop_link, custom_ref_tag, admin_bonus, rank_override, now_iso, entry_id))
                conn.commit()
                invalidate_refer_rank_cache()
                return {"id": entry_id, "uid_code": uid_code}

        # Check if uid_code already exists on this event
        cursor.execute("SELECT id FROM refer_rank_participants WHERE event_id = ? AND uid_code = ?", (event_id, uid_code))
        dup = cursor.fetchone()
        if dup:
            cursor.execute("""
                UPDATE refer_rank_participants
                SET display_name = ?, email = ?, user_unstop_link = ?, custom_ref_tag = ?,
                    admin_bonus = ?, admin_rank_override = ?, is_admin_managed = 1, updated_at = ?
                WHERE id = ?
            """, (display_name, email, user_unstop_link, custom_ref_tag, admin_bonus, rank_override, now_iso, dup["id"]))
            conn.commit()
            invalidate_refer_rank_cache()
            return {"id": dup["id"], "uid_code": uid_code}

        new_id = f"rrp_{uuid.uuid4().hex[:10]}"
        cursor.execute("""
            INSERT INTO refer_rank_participants (
                id, event_id, user_id, uid_code, display_name, email, avatar_url,
                user_unstop_link, custom_ref_tag, external_bi_count, verified_registrations, raw_clicks,
                admin_bonus, admin_rank_override, is_admin_managed, created_at, updated_at
            ) VALUES (?, ?, NULL, ?, ?, ?, '', ?, ?, 0, 0, 0, ?, ?, 1, ?, ?)
        """, (new_id, event_id, uid_code, display_name, email, user_unstop_link, custom_ref_tag, admin_bonus, rank_override, now_iso, now_iso))
        conn.commit()
        invalidate_refer_rank_cache()
        return {"id": new_id, "uid_code": uid_code}
    finally:
        conn.close()


def admin_delete_participant(entry_id: str) -> bool:
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM refer_rank_participants WHERE id = ?", (entry_id,))
        deleted = cursor.rowcount > 0
        conn.commit()
        if deleted:
            invalidate_refer_rank_cache()
        return deleted
    finally:
        conn.close()


def admin_move_participant_rank(event_id_or_slug: str, participant_id: str, direction: str) -> dict:
    """Moves a participant 1 position Up or Down on the leaderboard using deterministic swap overrides."""
    dir_clean = (direction or "").strip().lower()
    if dir_clean not in ("up", "down"):
        raise ValueError("Direction must be 'up' or 'down'.")

    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            raise ValueError("Refer Rank event not found.")
        cursor.execute("SELECT * FROM refer_rank_participants WHERE event_id = ?", (evt["id"],))
        rows = cursor.fetchall()
        ranked = _compute_ranked_entries(rows)
        if len(ranked) < 2:
            return {"success": True, "moved": False}

        idx = next((i for i, item in enumerate(ranked) if item["entry"]["id"] == participant_id), None)
        if idx is None:
            raise ValueError("Participant not found in campaign.")

        target_idx = idx - 1 if dir_clean == "up" else idx + 1
        if target_idx < 0 or target_idx >= len(ranked):
            return {"success": True, "moved": False}

        # Swap current rendered items at idx and target_idx
        ordered = [item["entry"] for item in ranked]
        ordered[idx], ordered[target_idx] = ordered[target_idx], ordered[idx]

        # Re-anchor the two swapped rows (and resolve any slot collisions) so visual order holds exactly
        new_pos_moved = target_idx + 1
        new_pos_other = idx + 1
        moved_id = ordered[target_idx]["id"]
        other_id = ordered[idx]["id"]

        cursor.execute(
            "UPDATE refer_rank_participants SET admin_rank_override = NULL WHERE event_id = ? AND admin_rank_override IN (?, ?)",
            (evt["id"], new_pos_moved, new_pos_other)
        )
        cursor.execute(
            "UPDATE refer_rank_participants SET admin_rank_override = ?, is_admin_managed = 1, updated_at = ? WHERE id = ?",
            (new_pos_moved, now_iso, moved_id)
        )
        cursor.execute(
            "UPDATE refer_rank_participants SET admin_rank_override = ?, is_admin_managed = 1, updated_at = ? WHERE id = ?",
            (new_pos_other, now_iso, other_id)
        )
        conn.commit()
        invalidate_refer_rank_cache()
        return {"success": True, "moved": True, "new_rank": new_pos_moved}
    finally:
        conn.close()


def admin_reset_all_rank_overrides(event_id_or_slug: str) -> dict:
    """Clears all manual rank locks on a campaign so every participant ranks strictly by score."""
    now_iso = datetime.now(timezone.utc).isoformat()
    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            raise ValueError("Refer Rank event not found.")
        cursor.execute(
            "UPDATE refer_rank_participants SET admin_rank_override = NULL, updated_at = ? WHERE event_id = ?",
            (now_iso, evt["id"])
        )
        conn.commit()
        invalidate_refer_rank_cache()
        return {"success": True, "reset": cursor.rowcount}
    finally:
        conn.close()


def _fetch_unstop_metabase_bi_counts(bi_url: str) -> dict:
    """
    Queries an Unstop Metabase public question (e.g.
    https://public-bi.unstop.works/public/question/<uuid>?Start=2026-11-01&End=2026-12-31)
    and returns {ref_id_lower: registration_count} from Unstop's referral_details (action='register').
    Zero authentication required; uses Metabase's official public card query API.
    """
    parsed = urllib.parse.urlparse((bi_url or "").strip())
    m_uuid = re.search(r'/(?:question|card)/([a-f0-9-]{16,})', parsed.path, re.I)
    if not m_uuid:
        raise ValueError("Invalid Unstop public BI / Metabase URL (missing question UUID).")
    card_uuid = m_uuid.group(1)
    base_origin = f"{parsed.scheme or 'https'}://{parsed.netloc}"

    qs_raw = urllib.parse.parse_qs(parsed.query)
    qs_lower = {k.lower(): v[0] for k, v in qs_raw.items() if v}

    # Fetch public card metadata to resolve parameter definitions (e.g. Start / End date tags)
    meta_req = urllib.request.Request(
        f"{base_origin}/api/public/card/{card_uuid}",
        headers={"User-Agent": "DevengersReferSync/1.0"}
    )
    meta = json.loads(urllib.request.urlopen(meta_req, timeout=15).read().decode("utf-8"))
    params_payload = []
    for p in meta.get("parameters") or []:
        p_slug = (p.get("slug") or p.get("name") or "").strip()
        p_val = qs_raw.get(p_slug, [None])[0] or qs_lower.get(p_slug.lower()) or p.get("default")
        if p_val:
            params_payload.append({
                "id": p.get("id"),
                "type": p.get("type") or "date/single",
                "target": p.get("target"),
                "value": p_val,
            })

    query_url = f"{base_origin}/api/public/card/{card_uuid}/query/json"
    if params_payload:
        query_url += "?parameters=" + urllib.parse.quote(json.dumps(params_payload))
    data_req = urllib.request.Request(query_url, headers={"User-Agent": "DevengersReferSync/1.0"})
    rows = json.loads(urllib.request.urlopen(data_req, timeout=20).read().decode("utf-8"))
    if not isinstance(rows, list):
        return {}

    counts_map = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        ref_val = None
        reg_num = None
        for k, v in row.items():
            kl = str(k).lower()
            if ref_val is None and (kl in ("ref_id", "source", "referral_code", "ref", "sub1", "p1", "utm_campaign") or isinstance(v, str)):
                if isinstance(v, str) and v.strip():
                    ref_val = v.strip()
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                reg_num = int(v)
        if ref_val and reg_num is not None:
            key = ref_val.lower()
            counts_map[key] = counts_map.get(key, 0) + reg_num
    return counts_map


def _xlsx_col_to_index(cell_ref: str) -> int | None:
    m = re.match(r'^([A-Za-z]+)', str(cell_ref or '').strip())
    if not m:
        return None
    idx = 0
    for ch in m.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord('A') + 1)
    return max(0, idx - 1)


def _rows_to_dicts_smart(raw_rows: list) -> list:
    """Finds the best header row (in case of banner rows) and returns list of {col: val} dicts."""
    clean_rows = [r for r in raw_rows if any(str(c or "").strip() for c in r)]
    if len(clean_rows) < 2:
        return []
    hdr_idx = 0
    best_score = -1
    for i, row in enumerate(clean_rows[:6]):
        joined = " ".join(str(c or "").lower() for c in row)
        score = sum(1 for kw in ("status", "ref", "email", "name", "team", "utm", "source") if kw in joined)
        if score > best_score:
            best_score = score
            hdr_idx = i
    if hdr_idx >= len(clean_rows) - 1:
        return []
    hdrs = [str(h or "").strip() or f"col_{i}" for i, h in enumerate(clean_rows[hdr_idx])]
    rows_out = []
    for r in clean_rows[hdr_idx + 1:]:
        row_dict = {}
        for i, h in enumerate(hdrs):
            row_dict[h] = str(r[i]).strip() if i < len(r) and r[i] is not None else ""
        rows_out.append(row_dict)
    return rows_out


def _parse_csv_text_smart(raw_text: str) -> list:
    """Parses CSV/TSV/semicolon-separated text (or HTML-table .xls) cleanly with smart header detection."""
    clean = str(raw_text or "").lstrip("\ufeff").strip()
    if not clean:
        return []
    # Handle Unstop/Excel legacy HTML-table .xls exports if encountered
    if "<table" in clean[:4096].lower() and "<tr" in clean[:8192].lower():
        raw_rows = []
        for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', clean, re.S | re.I):
            cells = re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', tr, re.S | re.I)
            if cells:
                raw_rows.append([re.sub(r'<[^>]+>', '', c).strip() for c in cells])
        return _rows_to_dicts_smart(raw_rows)

    sample = "\n".join(clean.splitlines()[:8])
    delim = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delim = dialect.delimiter
    except Exception:
        first_line = clean.splitlines()[0] if clean.splitlines() else ""
        if first_line.count("\t") > first_line.count(","):
            delim = "\t"
        elif first_line.count(";") > first_line.count(","):
            delim = ";"

    raw_rows = list(csv.reader(io.StringIO(clean), delimiter=delim))
    return _rows_to_dicts_smart(raw_rows)


def _parse_xlsx_dict_rows(file_bytes: bytes) -> list:
    """Extracts list of {header: value} dicts from an .xlsx workbook (handles sharedStrings, inlineStr, and sparse cells)."""
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as z:
        shared_strings = []
        if 'xl/sharedStrings.xml' in z.namelist():
            ss_tree = ET.fromstring(z.read('xl/sharedStrings.xml'))
            ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
            for si in ss_tree.findall('.//x:si', ns) or ss_tree.findall('.//{*}si'):
                t_nodes = si.findall('.//x:t', ns) or si.findall('.//{*}t')
                shared_strings.append("".join(t.text or "" for t in t_nodes))
        ws_names = [n for n in z.namelist() if n.startswith('xl/worksheets/sheet') and n.endswith('.xml')]
        if not ws_names:
            return []
        ws_tree = ET.fromstring(z.read(sorted(ws_names)[0]))
        ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        raw_rows = []
        for r_node in ws_tree.findall('.//x:row', ns) or ws_tree.findall('.//{*}row'):
            cells = []
            for c in r_node.findall('.//x:c', ns) or r_node.findall('.//{*}c'):
                col_idx = _xlsx_col_to_index(c.get('r'))
                c_type = (c.get('t') or '').strip()
                val = ""
                if c_type == 'inlineStr':
                    t_nodes = c.findall('.//x:is//x:t', ns) or c.findall('.//{*}is//{*}t')
                    val = "".join(t.text or "" for t in t_nodes).strip()
                else:
                    v_node = c.find('.//x:v', ns) or c.find('.//{*}v')
                    if v_node is not None and v_node.text:
                        rv = v_node.text.strip()
                        if c_type == 's':
                            try:
                                val = shared_strings[int(rv)]
                            except (IndexError, ValueError):
                                val = rv
                        else:
                            val = rv
                if col_idx is None:
                    cells.append(val)
                else:
                    while len(cells) <= col_idx:
                        cells.append("")
                    cells[col_idx] = val
            if any(str(x).strip() for x in cells):
                raw_rows.append(cells)
        return _rows_to_dicts_smart(raw_rows)


def sync_event_from_sheet_or_csv(
    event_id_or_slug: str,
    csv_text: str | None = None,
    rows_list: list | None = None,
    file_base64: str | None = None,
    filename: str = "",
    reconcile_strict: bool = False,
    counts_map: dict | None = None,
) -> dict:
    """
    Syncs verified event registrations from:
    1) Aggregated Ref Code counts (e.g. from Devengers 1-hr Chrome Extension webhook),
    2) Unstop Public BI / Metabase URL (public-bi.unstop.works),
    3) A linked Google Sheet CSV export URL, or
    4) Admin-uploaded Unstop All-Registrations Excel (.xlsx) / CSV export (with optional strict reconciliation).
    Counts ONLY actual Complete registrations (never link clicks or Incomplete drafts).
    """
    conn = get_connection()
    cursor = conn.cursor()
    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            return {"success": False, "error": "Event not found."}

        # Path 0: Zero-storage pre-aggregated {ref_code: complete_count} payload
        if isinstance(counts_map, dict):
            stats = _apply_aggregated_ref_counts(conn, cursor, evt, counts_map, now_iso, replace_counts=bool(reconcile_strict))
            conn.commit()
            invalidate_refer_rank_cache()
            return {
                "success": True,
                "matched": stats["matched"],
                "skipped": stats["skipped"],
                "ref_rows": stats["ref_rows"],
                "last_synced_at": now_iso,
            }

        raw_source = (evt["sheet_csv_url"] or "").strip()

        # Path A: Live Unstop Metabase Public BI Sync (e.g. public-bi.unstop.works/public/question/<uuid>)
        if csv_text is None and rows_list is None and not file_base64 and (
            "metabase" in raw_source.lower() or "unstop.works/public/" in raw_source.lower() or "/public/question/" in raw_source.lower()
        ):
            bi_counts = _fetch_unstop_metabase_bi_counts(raw_source)
            stats = _apply_aggregated_ref_counts(conn, cursor, evt, bi_counts, now_iso)
            conn.commit()
            invalidate_refer_rank_cache()
            return {"success": True, "matched": stats["matched"], "skipped": stats["skipped"], "bi_rows": stats["ref_rows"], "last_synced_at": now_iso}

        parsed_rows = []
        if isinstance(rows_list, list) and rows_list:
            parsed_rows = [r for r in rows_list if isinstance(r, dict)]
        elif file_base64:
            b64_clean = file_base64.split("base64,", 1)[-1].strip()
            file_bytes = base64.b64decode(b64_clean)
            if filename.lower().endswith(".xlsx") or file_bytes.startswith(b"PK\x03\x04"):
                parsed_rows = _parse_xlsx_dict_rows(file_bytes)
            else:
                text_data = ""
                for enc in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
                    try:
                        text_data = file_bytes.decode(enc)
                        break
                    except Exception:
                        continue
                parsed_rows = _parse_csv_text_smart(text_data)
        else:
            raw_csv = csv_text
            if raw_csv is None:
                sheet_url = _normalize_google_sheet_csv_url(raw_source)
                if not sheet_url:
                    cursor.execute("UPDATE refer_rank_events SET last_synced_at = ? WHERE id = ?", (now_iso, evt["id"]))
                    conn.commit()
                    return {"success": True, "matched": 0, "skipped": 0, "message": "Heartbeat synced (no external Sheet/BI URL linked)."}
                req = urllib.request.Request(sheet_url, headers={"User-Agent": "DevengersReferSync/1.0"})
                raw_csv = urllib.request.urlopen(req, timeout=15).read().decode("utf-8", errors="ignore")
            parsed_rows = _parse_csv_text_smart(raw_csv)

        if not parsed_rows:
            return {"success": False, "error": "Spreadsheet/CSV appears empty or lacks data rows."}

        # Zero-Storage Aggregation: compute Complete counts by Ref Code in memory ONLY, then discard raw rows immediately
        cursor.execute("SELECT * FROM refer_rank_participants WHERE event_id = ?", (evt["id"],))
        parts = cursor.fetchall()
        email_to_uid = {(p["email"] or "").strip().lower(): p["uid_code"] for p in parts if (p["email"] or "").strip()}
        unstop_to_uid = {_extract_unstop_slug(p["user_unstop_link"] or ""): p["uid_code"] for p in parts if (p["user_unstop_link"] or "").strip()}

        cursor.execute("SELECT referred_email, referrer_uid FROM refer_rank_conversions WHERE event_id = ?", (evt["id"],))
        known_ref_by_email = {
            (c["referred_email"] or "").strip().lower(): c["referrer_uid"]
            for c in cursor.fetchall()
            if (c["referred_email"] or "").strip()
        }

        aggregated_counts = {}
        confirmed_emails = set()
        complete_rows = 0
        incomplete_skipped = 0

        for row in parsed_rows:
            norm = {re.sub(r'[._\s]+', ' ', (str(k) or "").replace("'s", "").replace("\u2019s", "")).strip().lower(): (str(v) if v is not None else "").strip() for k, v in row.items()}
            status_val = (
                norm.get("status")
                or norm.get("registration status")
                or norm.get("reg status")
                or norm.get("candidate status")
                or norm.get("team status")
                or norm.get("participation status")
                or norm.get("form status")
                or "complete"
            ).lower()
            if any(bad in status_val for bad in ("cancel", "draft", "reject", "incomplete", "click only", "click_only", "not registered")):
                incomplete_skipped += 1
                continue
            complete_rows += 1

            reg_email = (
                norm.get("email")
                or norm.get("candidate email")
                or norm.get("user email")
                or norm.get("participant email")
                or norm.get("registered email")
                or norm.get("leader email")
                or ""
            ).lower()
            if reg_email:
                confirmed_emails.add(reg_email)

            ref_candidate = (
                norm.get("referrer uid")
                or norm.get("ref")
                or norm.get("ref id")
                or norm.get("ref code")
                or norm.get("referral code")
                or norm.get("referral id")
                or norm.get("referer code")
                or norm.get("referrer code")
                or norm.get("tracking id")
                or norm.get("utm campaign")
                or norm.get("utm source")
                or norm.get("source")
                or norm.get("p1")
                or norm.get("sub1")
                or norm.get("sub id")
                or norm.get("lb")
                or norm.get("referral")
                or ""
            ).strip()

            if not ref_candidate or ref_candidate == "-":
                ref_email = (norm.get("referrer email") or "").lower()
                ref_unstop = _extract_unstop_slug(norm.get("referrer unstop") or "")
                if ref_email and ref_email in email_to_uid:
                    ref_candidate = email_to_uid[ref_email]
                elif ref_unstop and ref_unstop in unstop_to_uid:
                    ref_candidate = unstop_to_uid[ref_unstop]
                elif reg_email and reg_email in known_ref_by_email:
                    ref_candidate = known_ref_by_email[reg_email]

            if ref_candidate and ref_candidate != "-":
                k_low = ref_candidate.lower()
                aggregated_counts[k_low] = aggregated_counts.get(k_low, 0) + 1

        # Immediately discard parsed CSV/Excel rows from RAM (zero disk/DB storage)
        del parsed_rows

        stats = _apply_aggregated_ref_counts(conn, cursor, evt, aggregated_counts, now_iso, replace_counts=True)

        removed = 0
        if reconcile_strict and confirmed_emails:
            cursor.execute("SELECT id, referred_email, referrer_uid, source FROM refer_rank_conversions WHERE event_id = ?", (evt["id"],))
            del_queries = []
            recount_uids = set()
            for c in cursor.fetchall():
                em = (c["referred_email"] or "").strip().lower()
                if em and em not in confirmed_emails and c["source"] == "referral_flow":
                    del_queries.append(("DELETE FROM refer_rank_conversions WHERE id = ?", (c["id"],)))
                    recount_uids.add(c["referrer_uid"])
                    removed += 1
            if del_queries:
                _exec_write_batch(conn, cursor, del_queries, chunk_size=100)
                for r_uid in recount_uids:
                    _recount_participant_verified(cursor, evt["id"], r_uid)

        conn.commit()
        invalidate_refer_rank_cache()
        return {
            "success": True,
            "matched": stats["matched"],
            "skipped": incomplete_skipped,
            "complete_rows": complete_rows,
            "ref_rows": stats["ref_rows"],
            "removed": removed,
            "last_synced_at": now_iso,
        }
    except Exception as e:
        return {"success": False, "error": str(e)}
    finally:
        conn.close()


def _maybe_trigger_stale_sync(event_id: str, status: str, source_url: str, last_sync_iso: str):
    """Triggers non-blocking background sync if server slept past the 10-min interval."""
    if status != "Active" or not (source_url or "").strip():
        return
    try:
        last_dt = datetime.fromisoformat((last_sync_iso or "").replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - last_dt).total_seconds()
        if age < SYNC_INTERVAL_SECONDS:
            return
    except Exception:
        return

    with _sync_lock:
        if event_id in _syncing_event_ids:
            return
        _syncing_event_ids.add(event_id)

    def _bg():
        try:
            sync_event_from_sheet_or_csv(event_id, csv_text=None)
        finally:
            with _sync_lock:
                _syncing_event_ids.discard(event_id)

    threading.Thread(target=_bg, daemon=True).start()


def sync_all_active_events():
    for evt in list_events(include_admin=True):
        if evt.get("status") == "Active":
            sync_event_from_sheet_or_csv(evt["id"], csv_text=None)


class ReferRankSyncScheduler(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)

    def run(self):
        print("[REFER RANK SCHEDULER] Started background 10-minute leaderboard sync.")
        time.sleep(2)
        try:
            list_events(include_admin=False)
            get_public_leaderboard("")
        except Exception:
            pass
        time.sleep(13)
        try:
            sync_all_active_events()
        except Exception as e:
            print(f"[REFER RANK SYNC] Initial catch-up error: {e}")
        while True:
            time.sleep(SYNC_INTERVAL_SECONDS)
            try:
                flush_pending_clicks()
                sync_all_active_events()
            except Exception as e:
                print(f"[REFER RANK SYNC] Background error: {e}")


def start_refer_rank_scheduler():
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True
    ReferRankSyncScheduler().start()
