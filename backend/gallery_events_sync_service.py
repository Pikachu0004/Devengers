"""
gallery_events_sync_service.py - Monthly Devengers Event Auto-Discovery & Verification
Zero external dependencies (Python stdlib only).

Runs automatically every month (30 days) via JobSyncScheduler and manually via Admin Gallery.
Searches Unstop's official API + local completed events for official Devengers events,
verifies organizer identity, completion status, HTTP link validity, registration counts,
and 16:9 poster fit before adding or updating records in Gallery -> Previous Events.
"""

import os
import re
import json
import html
import struct
import urllib.request
import urllib.parse
import concurrent.futures
from datetime import datetime, timezone
from db import get_connection, get_setting, set_setting, record_sync_log

# Verified Unstop organisation ID for Devengers (https://unstop.com/c/devengers-1962389)
DEVENGERS_UNSTOP_ORG_ID = 1962389

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*"
}

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_EVENTS_ASSET_DIR = os.path.join(_ROOT_DIR, "okay-dev-vanilla", "Assets", "events")

# Known verified 16:9 local artwork keyed by Unstop opportunity ID or normalized title tokens
LOCAL_POSTER_BY_UNSTOP_ID = {
    "1857389": "Assets/events/hack-devengers-30.webp",
    "1774613": "Assets/events/dsa-war-2026-16x9.webp",
    "1774177": "Assets/events/chatgpt-ai-quizoff-16x9.webp",
    "1760867": "Assets/events/gemini-quizwar-2026-16x9.webp",
    "1749441": "Assets/events/hack-devengers-20.webp",
    "1735538": "Assets/events/codecraft-2026-16x9.webp",
    "1740270": "Assets/events/eureka-devengers-16x9.webp",
    "493535": "Assets/events/know-your-india-2026-16x9.webp",
    "1720006": "Assets/events/hack-devengers-10-16x9.webp",
    "488378": "Assets/events/hack-devengers-10-16x9.webp",
    "1715305": "Assets/events/devquest-20-16x9.webp",
    "1709488": "Assets/events/promptwars-2026-16x9.webp",
    "1695445": "Assets/events/devquest-2026-16x9.webp",
}


def _normalize_title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (title or "").lower())


def _extract_unstop_id(url: str) -> str | None:
    if not url:
        return None
    clean = str(url).split("?")[0].rstrip("/")
    m = re.search(r"-(\d{4,10})$", clean)
    return m.group(1) if m else None


def _parse_iso_dt(raw: str) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    txt = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(txt[:19], fmt).replace(tzinfo=timezone.utc)
        except Exception:
            continue
    return None


def _format_event_date_range(start_dt: datetime | None, end_dt: datetime | None) -> str:
    if not end_dt and not start_dt:
        return ""
    if start_dt and end_dt:
        if start_dt.year == end_dt.year:
            if start_dt.month == end_dt.month and start_dt.day == end_dt.day:
                return end_dt.strftime("%b %d, %Y")
            return f"{start_dt.strftime('%b %d')} – {end_dt.strftime('%b %d, %Y')}"
        return f"{start_dt.strftime('%b %d, %Y')} – {end_dt.strftime('%b %d, %Y')}"
    target = end_dt or start_dt
    return target.strftime("%b %d, %Y")


def _probe_image_dimensions(img_bytes: bytes) -> tuple[int, int] | None:
    """Inspect PNG, JPEG, or WebP dimensions using stdlib only."""
    if not img_bytes or len(img_bytes) < 24:
        return None
    # PNG
    if img_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        try:
            w, h = struct.unpack(">II", img_bytes[16:24])
            return (w, h)
        except Exception:
            return None
    # WEBP (RIFF....WEBP)
    if img_bytes[:4] == b"RIFF" and img_bytes[8:12] == b"WEBP":
        chunk = img_bytes[12:16]
        if chunk == b"VP8X" and len(img_bytes) >= 30:
            w = 1 + int.from_bytes(img_bytes[24:27], "little")
            h = 1 + int.from_bytes(img_bytes[27:30], "little")
            return (w, h)
        if chunk == b"VP8 " and len(img_bytes) >= 30:
            w = struct.unpack("<H", img_bytes[26:28])[0] & 0x3FFF
            h = struct.unpack("<H", img_bytes[28:30])[0] & 0x3FFF
            return (w, h)
        if chunk == b"VP8L" and len(img_bytes) >= 25:
            b0, b1, b2, b3 = img_bytes[21:25]
            w = 1 + (((b1 & 0x3F) << 8) | b0)
            h = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
            return (w, h)
    # JPEG
    if img_bytes[:2] == b"\xff\xd8":
        idx = 2
        while idx + 4 < len(img_bytes):
            if img_bytes[idx] != 0xFF:
                idx += 1
                continue
            marker = img_bytes[idx + 1]
            if marker in (0xC0, 0xC1, 0xC2, 0xC3):
                if idx + 9 <= len(img_bytes):
                    h, w = struct.unpack(">HH", img_bytes[idx + 5:idx + 9])
                    return (w, h)
                break
            if marker in (0xD8, 0xD9, 0x00) or (0xD0 <= marker <= 0xD7):
                idx += 2
                continue
            if idx + 4 > len(img_bytes):
                break
            seg_len = struct.unpack(">H", img_bytes[idx + 2:idx + 4])[0]
            if seg_len < 2:
                break
            idx += 2 + seg_len
    return None


def _is_fit_16_9(w: int, h: int) -> bool:
    if not w or not h:
        return False
    ratio = w / float(h)
    # Accept ~16:9 / 700x400 card banners (avoid ultra-wide 1920x557 or narrow tall strips)
    return 1.45 <= ratio <= 2.15


def _generate_16_9_poster_svg(slug: str, title: str, category: str, date_label: str, regs: int) -> str:
    """Create a crisp 16:9 (1280x720) branded SVG poster when official Unstop banner is missing or ultra-wide."""
    os.makedirs(_EVENTS_ASSET_DIR, exist_ok=True)
    safe_slug = re.sub(r"[^a-z0-9\-]+", "-", (slug or "devengers-event").lower()).strip("-")[:50] or "devengers-event"
    filename = f"{safe_slug}-16x9.svg"
    dest_path = os.path.join(_EVENTS_ASSET_DIR, filename)

    is_hack = "hack" in (category or "").lower()
    bg_a, bg_b, accent = ("#0E101E", "#26124A", "#CDFF29") if is_hack else ("#0A1624", "#0E3342", "#38BDF8")
    esc_title = html.escape(title[:62] + ("…" if len(title) > 62 else ""))
    esc_cat = html.escape((category or "EVENT").upper())
    esc_date = html.escape(date_label or "VERIFIED ARCHIVE")
    reg_text = f"{int(regs):,}+ REGISTERED" if regs and int(regs) > 0 else "DEVENGERS OFFICIAL"

    # Split title across max 2 lines cleanly for 1280x720 framing
    words = title.split()
    line1, line2 = "", ""
    for w in words:
        if len(line1) + len(w) + 1 <= 24:
            line1 = (line1 + " " + w).strip()
        elif len(line2) + len(w) + 1 <= 28:
            line2 = (line2 + " " + w).strip()
        else:
            line2 = (line2 + "…").strip()
            break

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="{bg_a}"/>
      <stop offset="100%" stop-color="{bg_b}"/>
    </linearGradient>
    <pattern id="grid" width="48" height="48" patternUnits="userSpaceOnUse">
      <path d="M 48 0 L 0 0 0 48" fill="none" stroke="rgba(255,255,255,0.06)" stroke-width="1"/>
    </pattern>
  </defs>
  <rect width="1280" height="720" fill="url(#bg)"/>
  <rect width="1280" height="720" fill="url(#grid)"/>
  <circle cx="1080" cy="140" r="220" fill="{accent}" fill-opacity="0.12"/>
  <circle cx="190" cy="590" r="190" fill="#7B42F6" fill-opacity="0.18"/>
  <rect x="72" y="68" width="248" height="46" rx="23" fill="{accent}"/>
  <text x="196" y="98" text-anchor="middle" font-family="Inter,Arial,sans-serif" font-weight="900" font-size="20" fill="#0B0B0E">DEVENGERS • {esc_cat}</text>
  <text x="72" y="295" font-family="Inter,Arial,sans-serif" font-weight="900" font-size="68" fill="#FFFFFF">{html.escape(line1)}</text>
  <text x="72" y="382" font-family="Inter,Arial,sans-serif" font-weight="900" font-size="68" fill="{accent}">{html.escape(line2)}</text>
  <rect x="72" y="530" width="380" height="64" rx="16" fill="rgba(255,255,255,0.08)" stroke="rgba(255,255,255,0.2)" stroke-width="2"/>
  <text x="100" y="570" font-family="monospace" font-weight="700" font-size="24" fill="#FFFFFF">{html.escape(reg_text)}</text>
  <rect x="476" y="530" width="360" height="64" rx="16" fill="rgba(255,255,255,0.08)" stroke="rgba(255,255,255,0.2)" stroke-width="2"/>
  <text x="504" y="570" font-family="monospace" font-weight="700" font-size="24" fill="#E4E4E7">{esc_date}</text>
  <text x="1208" y="672" text-anchor="end" font-family="monospace" font-weight="700" font-size="18" fill="rgba(255,255,255,0.55)">DEVENGERS.ORG • VERIFIED EVENT</text>
</svg>
"""
    with open(dest_path, "w", encoding="utf-8") as f:
        f.write(svg)
    return f"Assets/events/{filename}"


def _resolve_best_16_9_poster(opp_id: str, comp: dict, title: str, category: str, date_label: str, regs: int) -> str:
    """
    Use local 16:9 artwork if present; otherwise download Unstop mobile_banner/banner ONLY if its aspect fits ~16:9.
    If unavailable or ultra-wide (e.g. 1920x557), generate crisp 16:9 vector poster so cards never crop/stretch.
    """
    if opp_id and str(opp_id) in LOCAL_POSTER_BY_UNSTOP_ID:
        rel = LOCAL_POSTER_BY_UNSTOP_ID[str(opp_id)]
        if os.path.exists(os.path.join(_ROOT_DIR, "okay-dev-vanilla", rel)):
            return rel

    # Try Unstop mobile_banner first, then banner
    banner_candidates = []
    for key in ("mobile_banner", "banner"):
        b = comp.get(key)
        if isinstance(b, dict) and b.get("image_url"):
            banner_candidates.append(b["image_url"])
        elif isinstance(b, str) and b.startswith("http"):
            banner_candidates.append(b)

    slug = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")[:45] or f"event-{opp_id or 'dev'}"
    for b_url in banner_candidates:
        try:
            req = urllib.request.Request(b_url, headers={"User-Agent": HEADERS["User-Agent"]})
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    img_data = resp.read()
                    dims = _probe_image_dimensions(img_data)
                    if dims and _is_fit_16_9(*dims):
                        os.makedirs(_EVENTS_ASSET_DIR, exist_ok=True)
                        ext = "png" if img_data[:8] == b"\x89PNG\r\n\x1a\n" else ("webp" if img_data[:4] == b"RIFF" else "jpg")
                        fname = f"{slug}-16x9.{ext}"
                        with open(os.path.join(_EVENTS_ASSET_DIR, fname), "wb") as f:
                            f.write(img_data)
                        return f"Assets/events/{fname}"
        except Exception:
            continue

    return _generate_16_9_poster_svg(slug, title, category, date_label, regs)


def _map_unstop_category(comp_type: str, title: str) -> str:
    low_type = (comp_type or "").lower()
    low_title = (title or "").lower()
    if "quiz" in low_type or "quiz" in low_title or "quest" in low_title or "dsa war" in low_title:
        return "Quiz"
    if "hackathon" in low_type or "hack" in low_title or "eureka" in low_title or "promptwar" in low_title:
        return "Hackathon"
    if "workshop" in low_type or "webinar" in low_type:
        return "Workshop"
    return "Event"


def _fetch_unstop_devengers_candidates() -> list[dict]:
    """Query Unstop's public search API across categories/statuses for Devengers events."""
    found = {}
    queries = [
        ("all", "all"),
        ("hackathons", "all"),
        ("quizzes", "all"),
        ("all", "closed"),
        ("all", "expired"),
    ]
    for opp_type, opp_status in queries:
        for page in (1, 2):
            url = (
                f"https://unstop.com/api/public/opportunity/search-result"
                f"?opportunity={opp_type}&searchTerm=Devengers&oppstatus={opp_status}&per_page=50&page={page}"
            )
            try:
                req = urllib.request.Request(url, headers=HEADERS)
                with urllib.request.urlopen(req, timeout=12) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                    items = payload.get("data", {}).get("data", []) or []
                    for it in items:
                        eid = str(it.get("id") or "")
                        if eid:
                            found[eid] = it
                    if len(items) < 50:
                        break
            except Exception:
                break
    return list(found.values())


def _verify_unstop_candidate(summary_item: dict, now_utc: datetime) -> dict | None:
    """
    Strictly verify a candidate Unstop event is:
      1) Owned officially by Devengers (organization_id == 1962389 or verified Devengers org name)
      2) Valid HTTP 200 competition record with public_url / seo_url
      3) Already completed (end_date < now_utc)
      4) Equipped with valid registrations_count and crisp 16:9 poster
    """
    opp_id = str(summary_item.get("id") or "")
    if not opp_id:
        return None

    org_id = summary_item.get("organization_id")
    org_name = ((summary_item.get("organisation") or {}).get("name") or "").strip().lower()
    if str(org_id) != str(DEVENGERS_UNSTOP_ORG_ID) and org_name not in ("devengers", "devengers club", "devengers community"):
        return None

    # Fetch authoritative full competition payload from Unstop API (verifies link + fetches start_date/banner)
    comp = {}
    try:
        detail_url = f"https://unstop.com/api/public/competition/{opp_id}"
        req = urllib.request.Request(detail_url, headers=HEADERS)
        with urllib.request.urlopen(req, timeout=12) as resp:
            if resp.status != 200:
                return None
            comp = json.loads(resp.read().decode("utf-8")).get("data", {}).get("competition", {}) or {}
    except Exception:
        return None

    if not comp:
        return None

    # Re-verify organization on authoritative competition object
    comp_org = comp.get("organisation") if isinstance(comp.get("organisation"), dict) else {}
    comp_org_id = comp_org.get("id") or comp.get("organization_id") or org_id
    comp_org_name = (comp_org.get("name") or org_name).strip().lower()
    if str(comp_org_id) != str(DEVENGERS_UNSTOP_ORG_ID) and comp_org_name not in ("devengers", "devengers club", "devengers community"):
        return None

    title = (comp.get("title") or summary_item.get("title") or "").strip()
    if not title or len(title) < 3:
        return None

    end_dt = _parse_iso_dt(comp.get("end_date") or summary_item.get("end_date"))
    start_dt = _parse_iso_dt(comp.get("start_date") or summary_item.get("start_date"))
    # Strict completion rule: live / upcoming events MUST NOT be added to Previous Events yet
    if not end_dt or end_dt >= now_utc:
        return None

    seo_url = (comp.get("seo_url") or summary_item.get("seo_url") or "").strip()
    pub_url = (comp.get("public_url") or summary_item.get("public_url") or "").strip().lstrip("/")
    link_url = seo_url if seo_url.startswith("http") else (f"https://unstop.com/{pub_url}" if pub_url else "")
    if not link_url.startswith("https://unstop.com/"):
        return None

    regs_raw = comp.get("registerCount")
    if regs_raw is None:
        regs_raw = summary_item.get("registerCount") or 0
    try:
        registrations_count = max(0, int(regs_raw))
    except Exception:
        registrations_count = 0

    category = _map_unstop_category(comp.get("type") or summary_item.get("type"), title)
    event_date = _format_event_date_range(start_dt, end_dt)
    thumbnail = _resolve_best_16_9_poster(opp_id, comp, title, category, event_date, registrations_count)

    return {
        "unstop_id": opp_id,
        "title": title,
        "organization": "DEVENGERS • Unstop",
        "thumbnail": thumbnail,
        "event_date": event_date,
        "event_end_iso": end_dt.isoformat(),
        "category": category,
        "link_url": link_url,
        "registrations_count": registrations_count,
    }


def _resolve_unstop_redirect(url: str) -> str:
    """Resolve short Unstop links (e.g. unstop.com/o/xyz) to canonical URL if reachable."""
    if not url or not url.startswith("http"):
        return ""
    if "unstop.com/o/" not in url:
        return url
    try:
        req = urllib.request.Request(url, headers={"User-Agent": HEADERS["User-Agent"]})
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.geturl() or url
    except Exception:
        return ""


def _verify_internal_unstop_links(now_utc: datetime, already_seen_ids: set[str]) -> list[dict]:
    """
    Inspect `events` rows attributed to Devengers; resolve any Unstop links not already returned
    by search, and pass them through the SAME strict Unstop competition API verifier
    (`organization_id == 1962389`, completed, HTTP 200). Test/fake/non-Devengers URLs are rejected.
    """
    verified = []
    conn = get_connection()
    rows = conn.execute("""
        SELECT DISTINCT destination_url
        FROM events
        WHERE LOWER(TRIM(COALESCE(organizer, ''))) IN ('devengers', 'devengers community', 'devengers club')
          AND COALESCE(destination_url, '') LIKE '%unstop.com/%'
    """).fetchall()
    conn.close()

    for r in rows:
        raw_url = (r["destination_url"] or "").strip()
        resolved = _resolve_unstop_redirect(raw_url)
        opp_id = _extract_unstop_id(resolved)
        if not opp_id or opp_id in already_seen_ids:
            continue
        already_seen_ids.add(opp_id)
        v = _verify_unstop_candidate({"id": opp_id}, now_utc)
        if v:
            verified.append(v)
    return verified


def _reorder_previous_events(cursor):
    """Arrange all Previous Events chronologically Most Recent first, tie-broken by registrations_count DESC."""
    cursor.execute("SELECT id, event_end_iso, registrations_count, order_index, created_at FROM previous_events")
    rows = [dict(r) for r in cursor.fetchall()]

    def sort_key(row):
        dt = _parse_iso_dt(row.get("event_end_iso"))
        ts = dt.timestamp() if dt else 0.0
        regs = int(row.get("registrations_count") or 0)
        return (-ts, -regs, int(row.get("order_index") or 999))

    rows.sort(key=sort_key)
    for idx, row in enumerate(rows, start=1):
        cursor.execute("UPDATE previous_events SET order_index = ? WHERE id = ?", (idx, row["id"]))


def run_gallery_events_sync(source_trigger: str = "monthly_scheduled") -> dict:
    """
    Discover, verify, and merge newly completed official Devengers events into gallery `previous_events`.
    Returns structured summary dict.
    """
    from gallery_service import init_gallery_tables
    init_gallery_tables()

    now_utc = datetime.now(timezone.utc)
    now_iso = now_utc.isoformat()
    set_setting("last_gallery_events_sync_status", "running")

    added_count = 0
    updated_count = 0
    verified_candidates = []

    try:
        raw_unstop = _fetch_unstop_devengers_candidates()
        seen_ids = {str(it.get("id") or "") for it in raw_unstop if it.get("id")}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(_verify_unstop_candidate, item, now_utc) for item in raw_unstop]
            for fut in concurrent.futures.as_completed(futures):
                try:
                    res = fut.result()
                    if res:
                        verified_candidates.append(res)
                except Exception:
                    pass

        for internal_ev in _verify_internal_unstop_links(now_utc, seen_ids):
            verified_candidates.append(internal_ev)

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM previous_events")
        existing_rows = [dict(r) for r in cursor.fetchall()]

        by_unstop_id = {}
        by_title_key = {}
        by_url = {}
        for row in existing_rows:
            uid = _extract_unstop_id(row.get("link_url"))
            if uid:
                by_unstop_id[uid] = row
            tkey = _normalize_title_key(row.get("title"))
            if tkey:
                by_title_key[tkey] = row
            u = (row.get("link_url") or "").strip().lower()
            if u:
                by_url[u] = row

        for cand in verified_candidates:
            match = (
                (cand.get("unstop_id") and by_unstop_id.get(cand["unstop_id"]))
                or by_url.get(cand["link_url"].lower())
                or by_title_key.get(_normalize_title_key(cand["title"]))
            )
            if match:
                new_regs = max(int(match.get("registrations_count") or 0), int(cand.get("registrations_count") or 0))
                new_end_iso = cand.get("event_end_iso") or match.get("event_end_iso") or ""
                new_date = match.get("event_date") or cand.get("event_date") or ""
                new_link = cand.get("link_url") or match.get("link_url") or ""

                changed = (
                    new_regs != int(match.get("registrations_count") or 0)
                    or new_end_iso != (match.get("event_end_iso") or "")
                    or (new_link and new_link != (match.get("link_url") or ""))
                )
                if changed:
                    cursor.execute("""
                        UPDATE previous_events
                        SET registrations_count = ?, event_end_iso = ?, event_date = ?, link_url = ?, updated_at = ?
                        WHERE id = ?
                    """, (new_regs, new_end_iso, new_date, new_link, now_iso, match["id"]))
                    updated_count += 1
            else:
                new_id = f"prev_evt_unstop_{cand['unstop_id']}" if cand.get("unstop_id") else f"prev_evt_auto_{abs(hash(cand['title'])) % 1000000}"
                cursor.execute("""
                    INSERT INTO previous_events (
                        id, title, organization, thumbnail, event_date, event_end_iso,
                        category, link_url, registrations_count, order_index, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    new_id,
                    cand["title"],
                    cand["organization"],
                    cand["thumbnail"],
                    cand["event_date"],
                    cand["event_end_iso"],
                    cand["category"],
                    cand["link_url"],
                    cand["registrations_count"],
                    0,
                    now_iso,
                    now_iso,
                ))
                added_count += 1
                if cand.get("unstop_id"):
                    by_unstop_id[cand["unstop_id"]] = {"id": new_id}
                by_title_key[_normalize_title_key(cand["title"])] = {"id": new_id}

        _reorder_previous_events(cursor)
        conn.commit()
        conn.close()

        set_setting("last_gallery_events_sync_time", now_iso)
        set_setting("last_gallery_events_sync_count", str(added_count))
        set_setting("last_gallery_events_sync_status", "success")
        details = f"Verified {len(verified_candidates)} completed Devengers events: +{added_count} new archived, {updated_count} updated."
        record_sync_log(f"Monthly Gallery Events ({source_trigger})", added_count, updated_count, "Success", details)
        print(f"[MONTHLY GALLERY EVENTS SYNC] {details}")
        return {
            "success": True,
            "verified": len(verified_candidates),
            "added": added_count,
            "updated": updated_count,
            "details": details,
            "timestamp": now_iso,
        }
    except Exception as exc:
        err_msg = str(exc)
        set_setting("last_gallery_events_sync_status", "error")
        record_sync_log(f"Monthly Gallery Events ({source_trigger})", 0, 0, "Error", err_msg[:250])
        print(f"[MONTHLY GALLERY EVENTS SYNC] Error: {err_msg}")
        return {"success": False, "error": err_msg, "added": 0, "updated": 0}
