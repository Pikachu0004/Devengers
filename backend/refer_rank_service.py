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
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_rrc_event_ref ON refer_rank_conversions(event_id, referrer_uid);")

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

        conn.commit()
    finally:
        conn.close()


def seed_default_refer_rank_event():
    """Seeds Hackdevengers 3.0 if no Refer Rank events exist yet (and migrates initial seed title)."""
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
                "Hackdevengers 3.0",
                "Refer builders via your unique UID. Verified registrations climb the live 10-min leaderboard.",
                "https://unstop.com/hackathons/hack-devengers-30-devengers-1857389",
                "",
                "Top Referrers Win Exclusive Devengers Swags & Prizes",
                now_iso,
                now_iso,
                now_iso,
            ))
            conn.commit()
        else:
            cursor.execute("""
                UPDATE refer_rank_events
                SET title = 'Hackdevengers 3.0',
                    slug = 'hackdevengers-30',
                    unstop_url = 'https://unstop.com/hackathons/hack-devengers-30-devengers-1857389'
                WHERE (id IN ('rre_hacktivengers', 'rre_hackdevengers30') AND unstop_url LIKE '%1607572%')
                   OR (id = 'rre_hacktivengers' AND title = 'Hacktivengers')
            """)
            if cursor.rowcount:
                conn.commit()
    finally:
        conn.close()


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

        digest = hashlib.sha256(f"devengers:{user_id}".encode("utf-8")).hexdigest().upper()
        uid_code = f"DEV-{digest[:6]}"
        # Handle extreme collision gracefully
        cursor.execute("SELECT id FROM users WHERE referral_uid = ? AND id != ?", (uid_code, user_id))
        if cursor.fetchone():
            uid_code = f"DEV-{uuid.uuid4().hex[:6].upper()}"

        cursor.execute("UPDATE users SET referral_uid = ? WHERE id = ?", (uid_code, user_id))
        conn.commit()
        return uid_code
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
    conn = get_connection()
    cursor = conn.cursor()
    try:
        if include_admin:
            cursor.execute("SELECT * FROM refer_rank_events ORDER BY created_at DESC")
        else:
            cursor.execute("SELECT * FROM refer_rank_events WHERE status = 'Active' ORDER BY created_at DESC")
        rows = cursor.fetchall()
        results = []
        for r in rows:
            cursor.execute("SELECT COUNT(*) FROM refer_rank_participants WHERE event_id = ?", (r["id"],))
            p_count = cursor.fetchone()[0]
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


def _apply_aggregated_ref_counts(cursor, evt, counts_map: dict, now_iso: str) -> dict:
    """Matches aggregated {ref_code: count} totals against event participants (and known users) cleanly."""
    normalized_counts = {}
    for k, v in (counts_map or {}).items():
        key = str(k or "").strip().lower()
        if not key:
            continue
        try:
            cnt_val = max(0, int(v or 0))
        except (TypeError, ValueError):
            continue
        normalized_counts[key] = normalized_counts.get(key, 0) + cnt_val

    cursor.execute("SELECT * FROM refer_rank_participants WHERE event_id = ?", (evt["id"],))
    parts = cursor.fetchall()
    existing_uids = {(p["uid_code"] or "").upper() for p in parts}
    ref_prefix = (evt["ref_prefix"] if "ref_prefix" in evt.keys() else "") or ""

    # Auto-materialize any user whose referral_uid appears in Unstop Ref Code even before manual enroll
    if normalized_counts:
        cursor.execute("SELECT id, name, email, avatar_url, referral_uid FROM users WHERE COALESCE(referral_uid, '') != ''")
        for u in cursor.fetchall():
            u_uid = (u["referral_uid"] or "").upper().strip()
            if not u_uid or u_uid in existing_uids:
                continue
            compact_u = u_uid.replace("-", "")
            pref_u = f"{ref_prefix.strip()}{compact_u}".lower() if ref_prefix.strip() else ""
            if u_uid.lower() in normalized_counts or compact_u.lower() in normalized_counts or (pref_u and pref_u in normalized_counts):
                cursor.execute("""
                    INSERT OR IGNORE INTO refer_rank_participants (
                        id, event_id, user_id, uid_code, display_name, email, avatar_url,
                        user_unstop_link, verified_registrations, raw_clicks,
                        admin_bonus, admin_rank_override, is_admin_managed, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, 0, 0, NULL, 0, ?, ?)
                """, (
                    f"rrp_{uuid.uuid4().hex[:10]}",
                    evt["id"],
                    u["id"],
                    u_uid,
                    u["name"] or "Devengers Member",
                    (u["email"] or "").lower(),
                    u["avatar_url"] or "",
                    now_iso,
                    now_iso,
                ))
                existing_uids.add(u_uid)

    cursor.execute("SELECT * FROM refer_rank_participants WHERE event_id = ?", (evt["id"],))
    parts = cursor.fetchall()
    matched = 0
    for p in parts:
        uid_code = (p["uid_code"] or "").upper()
        compact_uid = uid_code.replace("-", "")
        c_tag = ((p["custom_ref_tag"] if "custom_ref_tag" in p.keys() else "") or "").strip().lower()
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
        if matched_here:
            cursor.execute(
                "UPDATE refer_rank_participants SET external_bi_count = ?, updated_at = ? WHERE id = ?",
                (synced_total, now_iso, p["id"])
            )
            _recount_participant_verified(cursor, evt["id"], uid_code)
            matched += 1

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
        display_name = ((u_row["name"] if u_row else user.get("name")) or "").strip() or "Devengers Builder"
        email = ((u_row["email"] if u_row else user.get("email")) or "").strip().lower()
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
    finally:
        conn.close()

    return get_user_refer_status(user, event_id_or_slug)


def get_user_refer_status(user: dict | None, event_id_or_slug: str = "") -> dict:
    """Returns signed-in user's UID, saved Unstop link, share link, and live public rank for the event."""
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
        display_name = ((u_row["name"] if u_row else user.get("name")) or "").strip() or "Devengers Builder"

        cursor.execute("""
            SELECT * FROM refer_rank_participants
            WHERE event_id = ? AND (user_id = ? OR uid_code = ?)
        """, (evt["id"], user_id, uid_code))
        entry = cursor.fetchone()

        # Check current public rank from sorted leaderboard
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
    """Looks up referrer display info for landing visitors arriving via ?ref=DEV-XXXXXX."""
    code = (uid_code or "").strip().upper()
    if not code:
        return None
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
        if row:
            c_tag = row["custom_ref_tag"] if "custom_ref_tag" in row.keys() else ""
            return {
                "uid_code": row["uid_code"],
                "display_name": row["display_name"],
                "event_id": evt["id"],
                "event_slug": evt["slug"],
                "event_title": evt["title"],
                "unstop_url": evt["unstop_url"],
                "outbound_unstop_url": build_outbound_unstop_url(evt["unstop_url"], row["uid_code"], ref_prefix, c_tag),
            }

        cursor.execute("SELECT name, referral_uid FROM users WHERE referral_uid = ? LIMIT 1", (code,))
        u = cursor.fetchone()
        if u:
            return {
                "uid_code": u["referral_uid"],
                "display_name": u["name"] or "Devengers Member",
                "event_id": evt["id"],
                "event_slug": evt["slug"],
                "event_title": evt["title"],
                "unstop_url": evt["unstop_url"],
                "outbound_unstop_url": build_outbound_unstop_url(evt["unstop_url"], u["referral_uid"], ref_prefix, ""),
            }
        return None
    finally:
        conn.close()


def record_raw_click(event_id_or_slug: str, referrer_uid: str):
    """Logs click count strictly for internal audit only — does NOT award rank points."""
    code = (referrer_uid or "").strip().upper()
    if not code:
        return
    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            return
        cursor.execute("""
            UPDATE refer_rank_participants
            SET raw_clicks = raw_clicks + 1
            WHERE event_id = ? AND uid_code = ?
        """, (evt["id"], code))
        conn.commit()
    finally:
        conn.close()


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
        return {"success": True, "message": "Registration verified and attributed!"}
    finally:
        conn.close()


def _compute_ranked_entries(rows) -> list:
    """
    Applies hidden admin overrides cleanly:
    - Entries with admin_rank_override (1-indexed integer) lock those explicit rank slots.
    - Remaining entries fill remaining rank positions sorted by (verified_registrations + admin_bonus) DESC.
    """
    enriched = []
    for r in rows:
        effective_score = max(0, int(r["verified_registrations"] or 0) + int(r["admin_bonus"] or 0))
        override = r["admin_rank_override"]
        enriched.append({
            "row": r,
            "effective_score": effective_score,
            "override": int(override) if override is not None and str(override).strip() != "" and int(override) > 0 else None,
        })

    pinned = [x for x in enriched if x["override"] is not None]
    pinned.sort(key=lambda x: (x["override"], -x["effective_score"]))
    unpinned = [x for x in enriched if x["override"] is None]
    unpinned.sort(key=lambda x: (-x["effective_score"], x["row"]["created_at"] or ""))

    total = len(enriched)
    slots = [None] * total
    overflow = []
    for item in pinned:
        idx = item["override"] - 1
        if 0 <= idx < total and slots[idx] is None:
            slots[idx] = item
        else:
            overflow.append(item)

    unpinned_queue = overflow + unpinned
    u_idx = 0
    for i in range(total):
        if slots[i] is None and u_idx < len(unpinned_queue):
            slots[i] = unpinned_queue[u_idx]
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
    Returns clean public leaderboard ONLY.
    Strictly omits admin_bonus, admin_rank_override, is_admin_managed, email, and raw_clicks.
    """
    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            return {"event": None, "leaderboard": []}

        cursor.execute("SELECT * FROM refer_rank_participants WHERE event_id = ?", (evt["id"],))
        rows = cursor.fetchall()
        ranked = _compute_ranked_entries(rows)

        public_rows = []
        for item in ranked:
            r = item["entry"]
            public_rows.append({
                "rank": item["rank"],
                "uid_code": r["uid_code"],
                "display_name": r["display_name"],
                "avatar_url": r["avatar_url"] or "",
                "registrations": item["effective_score"],
                "joined_at": r["created_at"],
            })

        last_sync = evt["last_synced_at"] or evt["updated_at"]
        _maybe_trigger_stale_sync(evt["id"], evt["status"], evt["sheet_csv_url"] or "", last_sync)
        return {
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
    finally:
        conn.close()


def admin_list_participants(event_id_or_slug: str = "") -> dict:
    """Admin-only view including raw clicks, admin bonus, rank override, and emails."""
    conn = get_connection()
    cursor = conn.cursor()
    try:
        evt = _resolve_event_by_id_or_slug(cursor, event_id_or_slug)
        if not evt:
            return {"event": None, "participants": []}

        cursor.execute("SELECT * FROM refer_rank_participants WHERE event_id = ?", (evt["id"],))
        rows = cursor.fetchall()
        ranked = _compute_ranked_entries(rows)

        items = []
        for item in ranked:
            r = item["entry"]
            items.append({
                "id": r["id"],
                "rank": item["rank"],
                "uid_code": r["uid_code"],
                "display_name": r["display_name"],
                "email": r["email"] or "",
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
        return deleted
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


def _parse_xlsx_dict_rows(file_bytes: bytes) -> list:
    """Extracts list of {header: value} dicts from an .xlsx workbook using Python stdlib only."""
    rows_out = []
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
                c_type = c.get('t')
                v_node = c.find('.//x:v', ns) or c.find('.//{*}v')
                val = ""
                if v_node is not None and v_node.text:
                    rv = v_node.text.strip()
                    if c_type == 's':
                        try:
                            val = shared_strings[int(rv)]
                        except (IndexError, ValueError):
                            val = rv
                    else:
                        val = rv
                cells.append(val)
            if any(str(x).strip() for x in cells):
                raw_rows.append(cells)
        if len(raw_rows) < 2:
            return []
        hdrs = [str(h).strip() or f"col_{i}" for i, h in enumerate(raw_rows[0])]
        for r in raw_rows[1:]:
            row_dict = {}
            for i, h in enumerate(hdrs):
                row_dict[h] = str(r[i]).strip() if i < len(r) else ""
            rows_out.append(row_dict)
    return rows_out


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

        # Path 0: Pre-aggregated {ref_code: complete_count} payload (from Organizer Auto-Sync extension)
        if isinstance(counts_map, dict):
            stats = _apply_aggregated_ref_counts(cursor, evt, counts_map, now_iso)
            cursor.execute("UPDATE refer_rank_events SET last_synced_at = ? WHERE id = ?", (now_iso, evt["id"]))
            conn.commit()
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
            stats = _apply_aggregated_ref_counts(cursor, evt, bi_counts, now_iso)
            cursor.execute("UPDATE refer_rank_events SET last_synced_at = ? WHERE id = ?", (now_iso, evt["id"]))
            conn.commit()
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
                for enc in ("utf-8", "utf-8-sig", "latin-1", "cp1252"):
                    try:
                        text_data = file_bytes.decode(enc)
                        break
                    except Exception:
                        continue
                parsed_rows = list(csv.DictReader(io.StringIO(text_data)))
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
            parsed_rows = list(csv.DictReader(io.StringIO(raw_csv)))

        if not parsed_rows:
            return {"success": False, "error": "Spreadsheet/CSV appears empty or lacks data rows."}

        # Build lookup maps from current participants AND existing referral conversions
        cursor.execute("SELECT * FROM refer_rank_participants WHERE event_id = ?", (evt["id"],))
        parts = cursor.fetchall()
        uid_set = {p["uid_code"].upper(): p["uid_code"] for p in parts}
        compact_to_uid = {p["uid_code"].upper().replace("-", ""): p["uid_code"] for p in parts}
        email_to_uid = {(p["email"] or "").strip().lower(): p["uid_code"] for p in parts if (p["email"] or "").strip()}
        unstop_to_uid = {_extract_unstop_slug(p["user_unstop_link"] or ""): p["uid_code"] for p in parts if (p["user_unstop_link"] or "").strip()}
        ref_prefix = ((evt["ref_prefix"] if "ref_prefix" in evt.keys() else "") or "").strip().lower()

        cursor.execute("SELECT id, referrer_uid, referred_email, source FROM refer_rank_conversions WHERE event_id = ?", (evt["id"],))
        existing_convs = cursor.fetchall()
        known_ref_by_email = {
            (c["referred_email"] or "").strip().lower(): c["referrer_uid"]
            for c in existing_convs
            if (c["referred_email"] or "").strip()
        }

        matched = 0
        skipped = 0
        confirmed_emails = set()
        touched_uids = set()

        for row in parsed_rows:
            norm = {re.sub(r'[._\s]+', ' ', (str(k) or "").replace("'s", "").replace("\u2019s", "")).strip().lower(): (str(v) if v is not None else "").strip() for k, v in row.items()}
            status_val = (
                norm.get("status")
                or norm.get("registration status")
                or norm.get("reg status")
                or norm.get("candidate status")
                or norm.get("team status")
                or "registered"
            ).lower()
            if any(bad in status_val for bad in ("cancel", "draft", "reject", "incomplete", "click only", "click_only", "not registered")):
                skipped += 1
                continue

            reg_email = (
                norm.get("email")
                or norm.get("candidate email")
                or norm.get("user email")
                or norm.get("participant email")
                or norm.get("registered email")
                or norm.get("leader email")
                or ""
            ).lower()
            reg_name = (
                norm.get("name")
                or norm.get("candidate name")
                or norm.get("full name")
                or norm.get("participant name")
                or norm.get("player name")
                or norm.get("user name")
                or "Registered Participant"
            )
            reg_unstop = norm.get("unstop") or norm.get("unstop link") or norm.get("profile link") or norm.get("username") or ""
            if reg_email:
                confirmed_emails.add(reg_email)

            # Find matching referrer UID from UTM / referral column
            ref_candidate = (
                norm.get("referrer uid")
                or norm.get("ref")
                or norm.get("ref id")
                or norm.get("ref code")
                or norm.get("referral code")
                or norm.get("utm campaign")
                or norm.get("utm source")
                or norm.get("source")
                or norm.get("p1")
                or norm.get("sub1")
                or norm.get("referral")
                or ""
            ).upper()
            m_uid = re.search(r'(DEV-[A-Z0-9]{4,10})', ref_candidate)
            matched_uid = m_uid.group(1) if m_uid else None
            if not matched_uid:
                m_compact = re.search(r'(DEV[A-Z0-9]{4,10})', ref_candidate)
                if m_compact and m_compact.group(1) in compact_to_uid:
                    matched_uid = compact_to_uid[m_compact.group(1)]
            if not matched_uid and ref_candidate in uid_set:
                matched_uid = ref_candidate
            if not matched_uid and ref_prefix and ref_prefix in ref_candidate.lower():
                tail = ref_candidate.lower().split(ref_prefix, 1)[-1].upper().replace("-", "")
                matched_uid = compact_to_uid.get(tail)

            if not matched_uid:
                ref_email = (norm.get("referrer email") or "").lower()
                ref_unstop = _extract_unstop_slug(norm.get("referrer unstop") or "")
                if ref_email and ref_email in email_to_uid:
                    matched_uid = email_to_uid[ref_email]
                elif ref_unstop and ref_unstop in unstop_to_uid:
                    matched_uid = unstop_to_uid[ref_unstop]
                elif reg_email and reg_email in known_ref_by_email:
                    # Cross-match friend who arrived on devengers.org/r/UID and then completed Unstop registration!
                    matched_uid = known_ref_by_email[reg_email]

            if not matched_uid and ref_candidate:
                # Auto-enroll any Devengers user whose UID appeared in Unstop Ref Code cleanly
                u_match = None
                if m_uid:
                    cursor.execute("SELECT id, name, email, avatar_url, referral_uid FROM users WHERE UPPER(referral_uid) = ?", (m_uid.group(1),))
                    u_match = cursor.fetchone()
                if u_match:
                    matched_uid = u_match["referral_uid"].upper()
                    cursor.execute("""
                        INSERT OR IGNORE INTO refer_rank_participants (
                            id, event_id, user_id, uid_code, display_name, email, avatar_url,
                            user_unstop_link, verified_registrations, raw_clicks,
                            admin_bonus, admin_rank_override, is_admin_managed, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, '', 0, 0, 0, NULL, 0, ?, ?)
                    """, (
                        f"rrp_{uuid.uuid4().hex[:10]}",
                        evt["id"],
                        u_match["id"],
                        matched_uid,
                        u_match["name"] or "Devengers Member",
                        (u_match["email"] or "").lower(),
                        u_match["avatar_url"] or "",
                        now_iso,
                        now_iso,
                    ))
                    uid_set[matched_uid] = matched_uid
                    compact_to_uid[matched_uid.replace("-", "")] = matched_uid

            if not matched_uid or matched_uid not in uid_set:
                skipped += 1
                continue

            dedupe_key = reg_email or _extract_unstop_slug(reg_unstop) or f"row:{reg_name.lower()}:{matched_uid}"
            cursor.execute("""
                SELECT id, status FROM refer_rank_conversions
                WHERE event_id = ? AND (
                    (referred_email != '' AND referred_email = ?) OR
                    (referred_unstop_link != '' AND referred_unstop_link = ?)
                )
            """, (evt["id"], reg_email, reg_unstop or dedupe_key))
            existing_conv = cursor.fetchone()
            if existing_conv:
                if existing_conv["status"] != "Verified":
                    cursor.execute("UPDATE refer_rank_conversions SET status = 'Verified', updated_at = ? WHERE id = ?", (now_iso, existing_conv["id"]))
                    touched_uids.add(matched_uid)
                    matched += 1
                else:
                    skipped += 1
                continue

            cursor.execute("""
                INSERT INTO refer_rank_conversions (
                    id, event_id, referrer_uid, referred_user_id, referred_email,
                    referred_name, referred_unstop_link, status, source, created_at, updated_at
                ) VALUES (?, ?, ?, '', ?, ?, ?, 'Verified', 'sheet_sync', ?, ?)
            """, (
                f"rrc_{uuid.uuid4().hex[:10]}",
                evt["id"],
                matched_uid,
                reg_email,
                reg_name,
                reg_unstop or dedupe_key,
                now_iso,
                now_iso,
            ))
            touched_uids.add(matched_uid)
            matched += 1

        removed = 0
        if reconcile_strict and confirmed_emails:
            for c in existing_convs:
                em = (c["referred_email"] or "").strip().lower()
                if em and em not in confirmed_emails and c["source"] == "referral_flow":
                    cursor.execute("DELETE FROM refer_rank_conversions WHERE id = ?", (c["id"],))
                    touched_uids.add(c["referrer_uid"])
                    removed += 1

        for uid_c in touched_uids:
            _recount_participant_verified(cursor, evt["id"], uid_c)

        cursor.execute("UPDATE refer_rank_events SET last_synced_at = ? WHERE id = ?", (now_iso, evt["id"]))
        conn.commit()
        return {"success": True, "matched": matched, "skipped": skipped, "removed": removed, "last_synced_at": now_iso}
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
        time.sleep(15)
        try:
            sync_all_active_events()
        except Exception as e:
            print(f"[REFER RANK SYNC] Initial catch-up error: {e}")
        while True:
            time.sleep(SYNC_INTERVAL_SECONDS)
            try:
                sync_all_active_events()
            except Exception as e:
                print(f"[REFER RANK SYNC] Background error: {e}")


def start_refer_rank_scheduler():
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True
    ReferRankSyncScheduler().start()
