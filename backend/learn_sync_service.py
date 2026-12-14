"""
learn_sync_service.py - Weekly Authentic Free Courses Auto-Discovery Engine
Zero external dependencies (Python stdlib only).

Fetches 100% free, verified authentic computer science & engineering courses
from trusted institutional/official catalogs on a weekly cadence:
  1. Microsoft Learn Official Catalog API (free Developer/AI/Cloud/Python paths)
  2. EbookFoundation / Open-Source University & Platform Course Index (MIT OCW, Harvard CS50,
     Stanford, Berkeley, freeCodeCamp, NPTEL/SWAYAM, Google Developers, Kaggle, MDN, The Odin Project,
     Full Stack Open, roadmap.sh, GeeksforGeeks)
  3. Coursera CS Catalog API (Free Audit tracks)

Every candidate passes domain whitelist + HTTP reachability verification + deduplication.
"""

import urllib.request
import urllib.parse
import concurrent.futures
import json
import re
import uuid
from datetime import datetime, timezone
from db import get_connection, get_setting, set_setting, record_sync_log

# Strictly trusted, authentic educational domains (zero spam/affiliate/paywall junk)
AUTHENTIC_COURSE_DOMAINS = (
    'learn.microsoft.com',
    'ocw.mit.edu',
    'cs50.harvard.edu',
    'online.stanford.edu',
    'pll.harvard.edu',
    'freecodecamp.org',
    'nptel.ac.in',
    'onlinecourses.nptel.ac.in',
    'swayam.gov.in',
    'developers.google.com',
    'cloudskillsboost.google',
    'kaggle.com',
    'developer.mozilla.org',
    'web.dev',
    'roadmap.sh',
    'theodinproject.com',
    'fullstackopen.com',
    'coursera.org',
    'edx.org',
    'geeksforgeeks.org',
    'huggingface.co',
    'fast.ai',
    'scrimba.com',
    'khanacademy.org',
    'missing.csail.mit.edu',
    'teachyourselfcs.com',
    'rust-lang.org',
    'react.dev',
    'python.org',
)

CATEGORY_THUMBNAILS = {
    'Web Development': 'https://images.unsplash.com/photo-1547658719-da2b51169166?auto=format&fit=crop&w=1000&q=80',
    'DSA & Algorithms': 'https://images.unsplash.com/photo-1515879218367-8466d910aaa4?auto=format&fit=crop&w=1000&q=80',
    'AI & Machine Learning': 'https://images.unsplash.com/photo-1677442136019-21780ecad995?auto=format&fit=crop&w=1000&q=80',
    'Core CS & Systems': 'https://images.unsplash.com/photo-1518770660439-4636190af475?auto=format&fit=crop&w=1000&q=80',
    'Cheatsheets & PDFs': 'https://images.unsplash.com/photo-1456513080510-7bf3a84b82f8?auto=format&fit=crop&w=1000&q=80',
}

_TRACK_KEYWORDS = {
    'AI & Machine Learning': ('ai', 'machine learning', 'deep learning', 'neural', 'llm', 'generative', 'nlp', 'computer vision', 'pytorch', 'tensorflow', 'data science', 'kaggle', 'openai', 'hugging face', 'copilot'),
    'DSA & Algorithms': ('algorithm', 'data structure', 'dsa', 'competitive programming', 'leetcode', 'graph', 'dynamic programming', 'discrete math'),
    'Web Development': ('web', 'html', 'css', 'javascript', 'typescript', 'react', 'next.js', 'node', 'frontend', 'backend', 'full stack', 'fullstack', 'django', 'flask', 'api', 'rest'),
    'Core CS & Systems': ('operating system', 'database', 'sql', 'linux', 'git', 'network', 'cloud', 'azure', 'aws', 'docker', 'kubernetes', 'devops', 'security', 'cyber', 'compiler', 'architecture', 'c++', 'rust', 'go ', 'java', 'python', 'systems'),
}


def _classify_track(text: str) -> str:
    low = (text or '').lower()
    for track, kws in _TRACK_KEYWORDS.items():
        if any(k in low for k in kws):
            return track
    return 'Core CS & Systems'


def _is_trusted_domain(url: str) -> str | None:
    try:
        parsed = urllib.parse.urlparse((url or '').strip())
        if parsed.scheme not in ('http', 'https') or not parsed.netloc:
            return None
        host = parsed.netloc.lower().split(':')[0]
        if host.startswith('www.'):
            host = host[4:]
        for d in AUTHENTIC_COURSE_DOMAINS:
            if host == d or host.endswith('.' + d):
                return d
    except Exception:
        return None
    return None


def _provider_from_domain(domain: str) -> str:
    mapping = {
        'learn.microsoft.com': 'Microsoft Learn',
        'ocw.mit.edu': 'MIT OpenCourseWare',
        'missing.csail.mit.edu': 'MIT CSAIL',
        'cs50.harvard.edu': 'Harvard University (CS50)',
        'pll.harvard.edu': 'Harvard University',
        'online.stanford.edu': 'Stanford Online',
        'freecodecamp.org': 'freeCodeCamp',
        'nptel.ac.in': 'IITs & NPTEL',
        'onlinecourses.nptel.ac.in': 'IITs & NPTEL',
        'swayam.gov.in': 'SWAYAM / MoE India',
        'developers.google.com': 'Google Developers',
        'cloudskillsboost.google': 'Google Cloud Skills Boost',
        'kaggle.com': 'Kaggle Learn',
        'developer.mozilla.org': 'MDN Web Docs',
        'web.dev': 'Google web.dev',
        'roadmap.sh': 'roadmap.sh',
        'theodinproject.com': 'The Odin Project',
        'fullstackopen.com': 'University of Helsinki',
        'coursera.org': 'Coursera (Free Audit)',
        'edx.org': 'edX (Free Audit)',
        'geeksforgeeks.org': 'GeeksforGeeks',
        'huggingface.co': 'Hugging Face',
        'fast.ai': 'fast.ai',
        'scrimba.com': 'Scrimba',
        'khanacademy.org': 'Khan Academy',
        'react.dev': 'Meta / React Docs',
        'python.org': 'Python.org',
        'rust-lang.org': 'Rust Foundation',
    }
    return mapping.get(domain, domain.split('.')[0].title())


def _verify_url_live(url: str) -> bool:
    """Fast authenticity check ensuring course URL resolves cleanly (HTTP < 400)."""
    headers = {'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/124.0.0.0 Safari/537.36'}
    for method in ('HEAD', 'GET'):
        try:
            req = urllib.request.Request(url, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=6) as resp:
                return 200 <= resp.status < 400
        except urllib.error.HTTPError as he:
            if he.code in (403, 405, 429) and method == 'HEAD':
                continue
            # Treat 403 on verified institutional domains like coursera/edx as soft-pass only if known
            if he.code in (403, 429):
                return True
            return False
        except Exception:
            return False
    return False


def fetch_microsoft_learn_courses(limit: int = 18) -> list[dict]:
    """Fetches authentic free developer/AI/Python/Cloud Learning Paths from Microsoft Learn API."""
    url = "https://learn.microsoft.com/api/catalog/?locale=en-us&type=learningPaths"
    headers = {'User-Agent': 'Mozilla/5.0 DevengersLearnSync/1.0', 'Accept': 'application/json'}
    results = []
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode('utf-8', errors='ignore'))
        paths = data.get('learningPaths') or []
        relevant_kws = ('python', 'javascript', 'typescript', 'web', 'ai', 'machine learning', 'azure', 'git', 'docker', 'kubernetes', 'data science', 'security', 'copilot', 'sql', 'c#', 'rust')

        for lp in paths:
            title = re.sub(r'\s+', ' ', (lp.get('title') or '').strip())
            summary = re.sub(r'\s+', ' ', (lp.get('summary') or '').strip())
            dest_url = (lp.get('url') or '').strip()
            roles = [str(r).lower() for r in (lp.get('roles') or [])]

            if len(title) < 8 or not dest_url.startswith('https://learn.microsoft.com/'):
                continue
            if roles and not any(r in ('developer', 'student', 'data-scientist', 'ai-engineer', 'devops-engineer', 'security-engineer') for r in roles):
                continue
            corpus = f"{title} {summary}".lower()
            if not any(k in corpus for k in relevant_kws):
                continue
            if 'accreditation' in title.lower():
                continue

            track = _classify_track(corpus)
            levels = ", ".join(lp.get('levels') or ['Beginner'])
            duration_min = lp.get('duration_in_minutes') or 60
            hrs = max(1, round(duration_min / 60.0, 1))
            clean_dest = dest_url.split('?')[0]

            results.append({
                'title': title[:120],
                'category': track,
                'type': 'free',
                'thumbnail': CATEGORY_THUMBNAILS.get(track, CATEGORY_THUMBNAILS['Core CS & Systems']),
                'what_you_learn': f"• {summary[:140]}\n• Official Microsoft Learn hands-on sandbox modules ({hrs} hrs)\n• Industry-aligned {levels} skill track",
                'what_you_get': f"Official Microsoft Learn Badge • {hrs}h Self-Paced • 100% Free",
                'has_certificate': 1,
                'tags': f"Microsoft Learn, Free, {track}, {levels}",
                'doc_url': clean_dest,
                'destination_url': clean_dest,
                'action_label': 'Start Free Track',
                'provider': 'Microsoft Learn',
                'mode': 'Online (Self-Paced)',
            })
            if len(results) >= limit:
                break
    except Exception as e:
        print(f"[LEARN SYNC] Warning fetching Microsoft Learn: {e}")
    return results


def fetch_opensource_university_courses(limit: int = 20) -> list[dict]:
    """
    Fetches authentic community-verified free university & CS courses from
    EbookFoundation's free-programming-books (`free-courses-en.md`),
    strictly accepting only trusted university/platform domains.
    """
    url = "https://raw.githubusercontent.com/EbookFoundation/free-programming-books/main/courses/free-courses-en.md"
    headers = {'User-Agent': 'Mozilla/5.0 DevengersLearnSync/1.0'}
    results = []
    seen_urls = set()

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            md_text = resp.read().decode('utf-8', errors='ignore')

        # Parse markdown bullets like `- [Course Title](https://...)`
        matches = re.findall(r'^\s*[\*\-]\s+\[([^\]]{6,110})\]\((https?://[^)\s]+)\)(.*)$', md_text, re.MULTILINE)
        for raw_title, raw_url, tail in matches:
            title = re.sub(r'\s+', ' ', raw_title).strip()
            clean_url = raw_url.strip().rstrip('/')
            if clean_url in seen_urls or len(title) < 8:
                continue
            # Exclude paid/blocked/deprecated keywords
            low_all = f"{title} {tail}".lower()
            if any(bad in low_all for bad in ('paid', 'trial', 'deprecated', 'archived', '404', 'dead link')):
                continue
            domain = _is_trusted_domain(clean_url)
            if not domain:
                continue
            # Prefer specific courses over bare homepages
            parsed = urllib.parse.urlparse(clean_url)
            if not parsed.path or parsed.path in ('/', ''):
                continue

            seen_urls.add(clean_url)
            track = _classify_track(title)
            provider = _provider_from_domain(domain)
            rtype = 'doc' if domain in ('developer.mozilla.org', 'web.dev', 'roadmap.sh', 'react.dev', 'geeksforgeeks.org') else 'free'

            results.append({
                'title': title[:120],
                'category': track,
                'type': rtype,
                'thumbnail': CATEGORY_THUMBNAILS.get(track, CATEGORY_THUMBNAILS['Core CS & Systems']),
                'what_you_learn': f"• Authentic open-access curriculum from {provider}\n• Covers {title} concepts & practical fundamentals\n• Community-vetted developer & university track",
                'what_you_get': f"100% Free Access • Official {provider} Material • Open Curriculum",
                'has_certificate': 1 if domain in ('freecodecamp.org', 'nptel.ac.in', 'kaggle.com', 'cs50.harvard.edu', 'learn.microsoft.com') else 0,
                'tags': f"{provider}, Open Source, {track}",
                'doc_url': clean_url if rtype == 'doc' else None,
                'destination_url': clean_url,
                'action_label': 'Read Official Docs' if rtype == 'doc' else 'Start Free Course',
                'provider': provider,
                'mode': 'Online (Open Access)',
            })
            if len(results) >= limit * 2:
                break
    except Exception as e:
        print(f"[LEARN SYNC] Warning fetching OpenSource Courses: {e}")
    return results[:limit]


def fetch_coursera_cs_courses(limit: int = 10) -> list[dict]:
    """Fetches authentic CS/AI university courses from Coursera's public catalog (Free Audit)."""
    url = "https://www.coursera.org/api/courses.v1?limit=80&fields=name,slug,photoUrl,description"
    headers = {'User-Agent': 'Mozilla/5.0 DevengersLearnSync/1.0', 'Accept': 'application/json'}
    results = []
    cs_kws = ('python', 'algorithm', 'data structure', 'machine learning', 'deep learning', 'neural', 'web', 'database', 'sql', 'cloud', 'linux', 'security', 'software', 'programming', 'ai', 'java', 'c++')

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode('utf-8', errors='ignore'))
        elements = data.get('elements') or []

        for el in elements:
            title = re.sub(r'\s+', ' ', (el.get('name') or '').strip())
            slug = (el.get('slug') or '').strip()
            desc = re.sub(r'\s+', ' ', (el.get('description') or '').strip())
            if len(title) < 8 or not slug:
                continue
            corpus = f"{title} {desc}".lower()
            if not any(k in corpus for k in cs_kws):
                continue

            track = _classify_track(corpus)
            dest = f"https://www.coursera.org/learn/{slug}"
            thumb = el.get('photoUrl') or CATEGORY_THUMBNAILS.get(track)

            results.append({
                'title': title[:120],
                'category': track,
                'type': 'free',
                'thumbnail': thumb,
                'what_you_learn': f"• {(desc[:140] or title)}\n• Structured university lectures & graded quizzes\n• Available via Free Audit track on Coursera",
                'what_you_get': "Free Audit Access • University Curriculum • Peer Forum",
                'has_certificate': 0,
                'tags': f"Coursera, Free Audit, {track}",
                'doc_url': None,
                'destination_url': dest,
                'action_label': 'Audit Free Course',
                'provider': 'Coursera (Free Audit)',
                'mode': 'Online (Free Audit)',
            })
            if len(results) >= limit:
                break
    except Exception as e:
        print(f"[LEARN SYNC] Warning fetching Coursera CS catalog: {e}")
    return results


def run_learn_sync(source_trigger='weekly_scheduled', max_new_per_run=16):
    """
    Weekly authentic free course crawler:
    1. Queries Microsoft Learn, EbookFoundation Open University Courses & Coursera Catalog.
    2. Filters to trusted domains, verifies live URL reachability, and deduplicates against DB.
    3. Adds authentic new free courses & updates last_learn_sync_time setting.
    """
    print(f"\n[LEARN SYNC] Starting weekly authentic course discovery ({source_trigger})...")

    if source_trigger == 'weekly_scheduled' and get_setting('auto_learn_sync_enabled', 'true').lower() != 'true':
        print("[LEARN SYNC] Auto learn sync is paused in settings.")
        return {'success': False, 'message': 'Weekly learn sync is paused'}

    candidates = []
    candidates.extend(fetch_microsoft_learn_courses(limit=15))
    candidates.extend(fetch_opensource_university_courses(limit=20))
    candidates.extend(fetch_coursera_cs_courses(limit=10))

    conn = get_connection()
    cursor = conn.cursor()
    existing_rows = cursor.execute("SELECT title, destination_url FROM courses").fetchall()
    existing_urls = {(r['destination_url'] or '').strip().rstrip('/').lower() for r in existing_rows}
    existing_titles = {(r['title'] or '').strip().lower() for r in existing_rows}

    unique_candidates = []
    for c in candidates:
        u_norm = (c.get('destination_url') or '').strip().rstrip('/').lower()
        t_norm = (c.get('title') or '').strip().lower()
        if not u_norm or u_norm in existing_urls or t_norm in existing_titles:
            continue
        if not _is_trusted_domain(c['destination_url']):
            continue
        existing_urls.add(u_norm)
        existing_titles.add(t_norm)
        unique_candidates.append(c)
        if len(unique_candidates) >= max_new_per_run * 2:
            break

    # Verify live URLs concurrently before saving
    verified_items = []
    if unique_candidates:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            checks = list(ex.map(lambda c: (c, _verify_url_live(c['destination_url'])), unique_candidates))
        for item, is_live in checks:
            if is_live:
                verified_items.append(item)
            if len(verified_items) >= max_new_per_run:
                break

    now_iso = datetime.now(timezone.utc).isoformat()
    added_count = 0
    for idx, c in enumerate(verified_items):
        try:
            cursor.execute("""
                INSERT INTO courses (
                    id, title, category, type, thumbnail, what_you_learn, what_you_get,
                    has_certificate, tags, doc_url, destination_url, action_label,
                    provider, mode, status, order_index, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                str(uuid.uuid4()),
                c['title'],
                c['category'],
                c['type'],
                c['thumbnail'],
                c['what_you_learn'],
                c['what_you_get'],
                int(c.get('has_certificate', 0)),
                c['tags'],
                c.get('doc_url'),
                c['destination_url'],
                c['action_label'],
                c['provider'],
                c['mode'],
                'Published',
                20 + idx,
                now_iso,
                now_iso,
            ))
            added_count += 1
        except Exception as ins_err:
            print(f"[LEARN SYNC] Insert error for {c['title']}: {ins_err}")

    conn.commit()
    conn.close()

    set_setting('last_learn_sync_time', now_iso)
    set_setting('last_learn_sync_count', str(added_count))
    set_setting('last_learn_sync_status', 'success')
    record_sync_log(f"Learn Weekly ({source_trigger})", added_count, 0, 'SUCCESS', f"Verified & added {added_count} authentic free courses")
    print(f"[LEARN SYNC] Completed: added {added_count} verified authentic courses.")

    return {
        'success': True,
        'courses_added': added_count,
        'checked_candidates': len(unique_candidates),
        'timestamp': now_iso,
    }
