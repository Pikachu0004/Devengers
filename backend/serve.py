"""
Devengers HTTP & REST API Server.
Zero external dependencies - powered by Python's standard library and SQLite.
Serves static frontend, handles authentication, and powers the Events management system.
"""

import gzip
import hmac
import http.server
import logging
from logging.handlers import RotatingFileHandler
import socketserver
import threading
import os
import sys
import json
import time
import urllib.parse
import urllib.request
import urllib.error
import uuid
import re
import secrets
from datetime import datetime, timezone
from http import cookies

from db import (
    init_db, get_connection, seed_starter_events_if_empty,
    seed_starter_courses_if_empty, get_courses, get_course,
    create_course, update_course, delete_course,
    get_learn_settings, update_learn_settings,
    toggle_user_course_progress, get_user_completed_courses, get_user_completed_course_ids,
    toggle_user_application, get_user_applied_events, get_user_applied_event_ids,
    get_user_full_profile, update_user_profile,
    log_user_questions_solved, log_study_activity, get_user_study_heatmap,
    toggle_user_dsa_problem, get_user_dsa_progress,
    log_daily_user_checkin, calculate_user_streak
)
import db
from auth import (
    authenticate, create_session, get_session_user, get_session_auth, delete_session,
    create_or_update_user, generate_and_store_otp, verify_otp,
    check_otp_valid, authenticate_or_create_google_user,
    authenticate_or_create_oauth_user, reset_user_password, normalize_purpose
)
import campus_service
import dsa_service
import gallery_service
import studentverse_service
import certificate_service
import refer_rank_service
import security_utils
import backup_db
from cloudinary_service import save_media_file
import base64


APP_ENV = (os.environ.get("APP_ENV") or ("development" if os.environ.get("DEVENGERS_DEV_MODE", "true").lower() == "true" else "production")).strip().lower()
IS_DEV_MODE = os.environ.get("DEVENGERS_DEV_MODE", "false").lower() == "true"
MAX_JSON_BODY_BYTES = 15 * 1024 * 1024  # 15 MB payload cap

# Structured Rotating Error & Application Logger
_LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
os.makedirs(_LOG_DIR, exist_ok=True)
_LOGGER = logging.getLogger("devengers")
_LOGGER.setLevel(logging.INFO)
if not _LOGGER.handlers:
    try:
        _fh = RotatingFileHandler(os.path.join(_LOG_DIR, "devengers.log"), maxBytes=2 * 1024 * 1024, backupCount=5, encoding="utf-8")
        _fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        _LOGGER.addHandler(_fh)
    except Exception:
        pass

_SERVER_START_TS = time.time()
_PERF_METRICS = {
    "total_requests": 0,
    "error_4xx": 0,
    "error_5xx": 0,
    "latency_sum_ms": 0.0,
    "max_latency_ms": 0.0,
}

PORT = int(os.environ.get("PORT", "3000"))
ADMIN_VIEWS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "admin_views")
ADMIN_PORTAL_HOME = "dvg-studio-k9x2-events"
_ADMIN_VIEW_ROUTES = {
    "/dvg-studio-k9x2-events": "events.html",
    "/dvg-studio-k9x2-refer-rank": "refer-rank.html",
    "/dvg-studio-k9x2-learn": "learn.html",
    "/dvg-studio-k9x2-campus": "campus.html",
    "/dvg-studio-k9x2-gallery": "gallery.html",
    "/dvg-studio-k9x2-certificates": "certificates.html",
}
DIRECTORY = os.path.dirname(os.path.abspath(__file__))
candidate_static = os.path.abspath(os.path.join(DIRECTORY, "..", "okay-dev-vanilla"))
if os.path.exists(os.path.join(candidate_static, "index.html")):
    DIRECTORY = candidate_static
UPLOADS_DIR = os.path.join(DIRECTORY, "Assets", "uploads")
ALLOWED_CATEGORIES = {'Hackathons', 'Quizzes', 'Internships', 'Jobs'}
ALLOWED_STATUSES = {'Draft', 'Published', 'Unpublished', 'Archived'}

DEFAULT_FIREBASE_CONFIG = {
    "apiKey": os.environ.get("DEVENGERS_FIREBASE_API_KEY", "AIzaSyCF8nhoxIHuAnlT26pdEtWXaAijJAVtP0I").strip(),
    "authDomain": os.environ.get("DEVENGERS_FIREBASE_AUTH_DOMAIN", "www.devengers.org").strip(),
    "projectId": os.environ.get("DEVENGERS_FIREBASE_PROJECT_ID", "devengersbykishan").strip(),
    "storageBucket": os.environ.get("DEVENGERS_FIREBASE_STORAGE_BUCKET", "devengersbykishan.firebasestorage.app").strip(),
    "messagingSenderId": os.environ.get("DEVENGERS_FIREBASE_MESSAGING_SENDER_ID", "301409068754").strip(),
    "appId": os.environ.get("DEVENGERS_FIREBASE_APP_ID", "1:301409068754:web:578c3c129ef88e8c742f0b").strip(),
    "measurementId": os.environ.get("DEVENGERS_FIREBASE_MEASUREMENT_ID", "G-MBTYFFXLW1").strip(),
}

def get_firebase_public_config() -> dict:
    """Returns Firebase Web App public config (env vars override defaults if provided)."""
    return {
        "apiKey": os.environ.get("DEVENGERS_FIREBASE_API_KEY", DEFAULT_FIREBASE_CONFIG["apiKey"]).strip(),
        "authDomain": os.environ.get("DEVENGERS_FIREBASE_AUTH_DOMAIN", DEFAULT_FIREBASE_CONFIG["authDomain"]).strip(),
        "projectId": os.environ.get("DEVENGERS_FIREBASE_PROJECT_ID", DEFAULT_FIREBASE_CONFIG["projectId"]).strip(),
        "storageBucket": os.environ.get("DEVENGERS_FIREBASE_STORAGE_BUCKET", DEFAULT_FIREBASE_CONFIG["storageBucket"]).strip(),
        "messagingSenderId": os.environ.get("DEVENGERS_FIREBASE_MESSAGING_SENDER_ID", DEFAULT_FIREBASE_CONFIG["messagingSenderId"]).strip(),
        "appId": os.environ.get("DEVENGERS_FIREBASE_APP_ID", DEFAULT_FIREBASE_CONFIG["appId"]).strip(),
        "measurementId": os.environ.get("DEVENGERS_FIREBASE_MEASUREMENT_ID", DEFAULT_FIREBASE_CONFIG["measurementId"]).strip(),
    }

def verify_firebase_id_token(id_token: str) -> tuple[dict | None, str | None]:
    """Verifies a Firebase ID Token using Python stdlib against Firebase Identity Toolkit."""
    cfg = get_firebase_public_config()
    api_key = cfg.get("apiKey")
    project_id = cfg.get("projectId")
    if not api_key or not project_id:
        return None, "Firebase Auth is not configured on the server."

    claims = {}
    try:
        parts = id_token.split('.')
        if len(parts) != 3:
            return None, "Malformed Firebase ID token."
        payload_b64 = parts[1] + ("=" * ((4 - len(parts[1]) % 4) % 4))
        claims = json.loads(base64.urlsafe_b64decode(payload_b64).decode('utf-8'))
        if claims.get("aud") != project_id:
            return None, "Firebase token audience mismatch."
        expected_iss = f"https://securetoken.google.com/{project_id}"
        if claims.get("iss") != expected_iss:
            return None, "Firebase token issuer mismatch."
    except Exception:
        return None, "Invalid Firebase token format."

    lookup_url = f"https://identitytoolkit.googleapis.com/v1/accounts:lookup?key={urllib.parse.quote(api_key)}"
    req_data = json.dumps({"idToken": id_token}).encode('utf-8')
    req = urllib.request.Request(
        lookup_url,
        data=req_data,
        headers={"Content-Type": "application/json"},
        method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read().decode('utf-8'))
            err_msg = err_body.get("error", {}).get("message", "INVALID_ID_TOKEN")
        except Exception:
            err_msg = f"HTTP {e.code}"
        return None, f"Firebase verification rejected ({err_msg})."
    except Exception as e:
        print(f"[FIREBASE AUTH] Token verification request failed: {e}")
        return None, "Could not reach Firebase verification service. Please try again."

    users_list = payload.get("users") or []
    if not users_list:
        return None, "No matching Firebase user found for this token."

    fb_user = users_list[0]
    providers = fb_user.get("providerUserInfo") or []
    email = (fb_user.get("email") or "").strip().lower()
    name = fb_user.get("displayName") or claims.get("name")
    picture = fb_user.get("photoUrl") or claims.get("picture")
    github_handle = ""
    sign_in_provider = (claims.get("firebase") or {}).get("sign_in_provider", "")

    for pinfo in providers:
        pid = pinfo.get("providerId", "")
        if not email and pinfo.get("email"):
            email = str(pinfo.get("email")).strip().lower()
        if not name and pinfo.get("displayName"):
            name = pinfo.get("displayName")
        if not picture and pinfo.get("photoUrl"):
            picture = pinfo.get("photoUrl")
        if pid == "github.com" and pinfo.get("screenName"):
            github_handle = str(pinfo.get("screenName")).strip()

    if not email and claims.get("email"):
        email = str(claims.get("email")).strip().lower()

    return {
        "uid": fb_user.get("localId") or claims.get("sub"),
        "email": email,
        "name": name,
        "picture": picture,
        "provider": sign_in_provider or (providers[0].get("providerId") if providers else "firebase"),
        "github_handle": github_handle,
    }, None

def is_safe_url(url: str) -> bool:
    """Validates that a destination URL is http or https, preventing unsafe schemes."""
    if not url:
        return False
    u = url.strip()
    return bool(re.match(r'^https?://', u, re.IGNORECASE))

def validate_image_magic(data: bytes) -> str | None:
    """Validates actual file bytes for common image types without trusting file extension."""
    if len(data) < 12:
        return None
    # PNG
    if data[:8] == b'\x89PNG\r\n\x1a\n':
        return 'png'
    # JPEG
    if data[:3] == b'\xff\xd8\xff':
        return 'jpg'
    # WebP: starts with RIFF, contains WEBP at byte 8-12
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    # GIF (optional support)
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif'
    return None

# ------------------ Cyber Security Hardening & Rate Limiter ------------------
_RATE_LIMIT_STORE = {}

def is_rate_limited(client_ip: str, limit: int = 15, window_sec: int = 60) -> bool:
    """Sliding-window rate limiter with bounded memory cleanup to prevent brute-force & DoS attacks."""
    if client_ip in ("127.0.0.1", "localhost", "::1"):
        limit = max(limit, 120)
    now = datetime.now(timezone.utc).timestamp()
    if len(_RATE_LIMIT_STORE) > 2000:
        stale = [k for k, ts_list in _RATE_LIMIT_STORE.items() if not ts_list or (now - ts_list[-1]) > 3600]
        for k in stale:
            _RATE_LIMIT_STORE.pop(k, None)
    history = _RATE_LIMIT_STORE.get(client_ip, [])
    history = [t for t in history if now - t < window_sec]
    if len(history) >= limit:
        _RATE_LIMIT_STORE[client_ip] = history
        return True
    history.append(now)
    _RATE_LIMIT_STORE[client_ip] = history
    return False

# ------------------ Pre-Compressed Public Catalog RAM Cache ------------------
_PUBLIC_CACHE_LOCK = threading.Lock()
_PUBLIC_API_CACHE = {}  # (path, query_str) -> (expires_monotonic, raw_bytes, gz_bytes)
_PUBLIC_CACHE_TTL_MAP = {
    '/api/events': 180.0,
    '/api/events/featured': 180.0,
    '/api/courses': 300.0,
    '/api/courses/sync-info': 300.0,
    '/api/pyqs': 600.0,
    '/api/dsa/sheet': 600.0,
    '/api/dsa/potd': 300.0,
    '/api/gallery/posters': 300.0,
    '/api/gallery/previous-events': 300.0,
    '/api/gallery/sync-info': 300.0,
    '/api/community/projects': 180.0,
    '/api/community/project-of-the-day': 180.0,
    '/api/certificates/competitions': 300.0,
    '/api/refer-rank/events': 180.0,
    '/api/refer-rank/leaderboard': 120.0,
    '/api/devcircle/trending': 120.0,
}

def invalidate_public_api_cache():
    """Clears pre-serialized public API RAM cache after admin/user write mutations."""
    with _PUBLIC_CACHE_LOCK:
        _PUBLIC_API_CACHE.clear()

def prewarm_public_api_cache(port: int):
    """Warms core public catalog endpoints in RAM + gzip right after server boot."""
    import urllib.request
    time.sleep(0.35)
    warm_paths = [
        '/api/events',
        '/api/events/featured',
        '/api/courses',
        '/api/courses/sync-info',
        '/api/pyqs',
        '/api/dsa/sheet',
        '/api/dsa/potd',
        '/api/gallery/posters',
        '/api/gallery/previous-events',
        '/api/gallery/sync-info',
        '/api/community/projects',
        '/api/community/project-of-the-day',
        '/api/certificates/competitions',
        '/api/refer-rank/events',
        '/api/refer-rank/leaderboard',
    ]
    base = f"http://127.0.0.1:{port}"
    warmed = 0
    t0 = time.perf_counter()
    for wp in warm_paths:
        try:
            req = urllib.request.Request(
                base + wp,
                headers={'Accept-Encoding': 'gzip', 'User-Agent': 'DevengersPrewarm/1.0'}
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                resp.read()
            warmed += 1
        except Exception as exc:
            _LOGGER.warning("Prewarm failed for %s: %s", wp, exc)
    _LOGGER.info("Prewarmed %d/%d public API endpoints in %.1fms", warmed, len(warm_paths), (time.perf_counter() - t0) * 1000)

class DevengersHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        '.webmanifest': 'application/manifest+json; charset=utf-8',
    }

    def __init__(self, *args, **kwargs):
        self._req_start_ns = time.perf_counter_ns()
        self._raw_body_cache = None
        super().__init__(*args, directory=DIRECTORY, **kwargs)

    def setup(self):
        self._req_start_ns = time.perf_counter_ns()
        super().setup()

    def handle_one_request(self):
        self._req_start_ns = time.perf_counter_ns()
        try:
            super().handle_one_request()
        except Exception as exc:
            _LOGGER.exception("Unhandled exception on %s: %s", getattr(self, "path", "?"), exc)
            try:
                if getattr(self, "path", "").startswith("/api/"):
                    self.send_json({"success": False, "error": "Internal server error"}, 500)
                else:
                    self.send_error(500, "Internal Server Error")
            except Exception:
                pass

    def get_client_ip(self) -> str:
        """Extracts client IP forwarded by Vercel edge proxy, Cloudflare, or direct connection."""
        for header in ('X-Forwarded-For', 'CF-Connecting-IP', 'X-Real-IP'):
            val = self.headers.get(header)
            if val:
                ip = val.split(',')[0].strip()
                if ip:
                    return ip
        return self.client_address[0] if self.client_address else "127.0.0.1"

    @staticmethod
    def is_blocked_path(raw_path: str) -> bool:
        """Cyber defense: blocks access to sensitive files, hidden directories, databases, source code, and path traversal."""
        clean = raw_path.replace('\\', '/').split('?')[0].split('#')[0].strip()
        parts = [p.lower() for p in clean.split('/') if p]

        # Block path traversal attempts
        if '..' in clean:
            return True

        # Block hidden files and directories (e.g., .env, .git, .DS_Store, etc.)
        if any(p.startswith('.') for p in parts):
            return True

        # Block SQLite and database files
        if any(clean.lower().endswith(ext) for ext in ('.db', '.sqlite', '.sqlite3', '.sql')):
            return True

        # Block python backend source code and bytecode
        if any(clean.lower().endswith(ext) for ext in ('.py', '.pyc', '.pyo', '.pyd')):
            return True

        # Block environment, credential, and certificate files
        if any(clean.lower().endswith(ext) for ext in ('.env', '.key', '.pem', '.cert', '.crt', '.token', '.bak', '.dump')):
            return True

        # Block python bytecode directories, internal caches, and private dependencies
        if any(p in ('__pycache__', 'venv', '.venv', 'node_modules') for p in parts) or '__pycache__' in clean:
            return True

        return False

    # ------------------ Utility Helpers ------------------

    def apply_cors_headers(self):
        origin = (self.headers.get('Origin') or '').strip()
        if origin and security_utils.is_origin_allowed(origin):
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Vary', 'Origin')
            self.send_header('Access-Control-Allow-Credentials', 'true')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS')
            self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization, X-CSRF-Token, X-Webhook-Secret, X-Webhook-Signature')

    def build_session_cookie(self, token: str, max_age: int = 604800) -> str:
        c = cookies.SimpleCookie()
        c['devengers_session'] = token
        c['devengers_session']['path'] = '/'
        c['devengers_session']['httponly'] = True
        c['devengers_session']['samesite'] = 'Lax'
        c['devengers_session']['max-age'] = max_age
        proto = (self.headers.get('X-Forwarded-Proto') or '').strip().lower()
        if proto == 'https' or (not IS_DEV_MODE and 'localhost' not in (self.headers.get('Host') or 'localhost').lower()):
            c['devengers_session']['secure'] = True
        return c['devengers_session'].OutputString()

    @staticmethod
    def paginate_items(items: list, query: dict) -> tuple[list, dict | None]:
        raw_page = (query.get('page', [''])[0] if query else '').strip()
        raw_limit = (query.get('limit', [''])[0] if query else '').strip()
        if not raw_page and not raw_limit:
            return items, None
        try:
            page = max(1, int(raw_page or 1))
        except ValueError:
            page = 1
        try:
            limit = min(200, max(1, int(raw_limit or 25)))
        except ValueError:
            limit = 25
        total = len(items)
        total_pages = max(1, (total + limit - 1) // limit)
        start = (page - 1) * limit
        return items[start:start + limit], {
            "page": page,
            "limit": limit,
            "total": total,
            "total_pages": total_pages,
        }

    def _try_send_public_cache(self, cache_key):
        now_m = time.monotonic()
        with _PUBLIC_CACHE_LOCK:
            entry = _PUBLIC_API_CACHE.get(cache_key)
        if not entry or entry[0] <= now_m:
            return False
        _, raw_payload, gz_payload = entry
        elapsed_ms = round((time.perf_counter_ns() - getattr(self, '_req_start_ns', time.perf_counter_ns())) / 1_000_000, 2)
        _PERF_METRICS["total_requests"] += 1
        _PERF_METRICS["latency_sum_ms"] += elapsed_ms
        accept_enc = (self.headers.get('Accept-Encoding') or '').lower()
        use_gzip = 'gzip' in accept_enc and gz_payload is not None
        payload = gz_payload if use_gzip else raw_payload
        self.send_response(200)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        if use_gzip:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('X-Response-Time-Ms', str(elapsed_ms))
        self.send_header('X-Cache', 'HIT')
        self.apply_cors_headers()
        self.send_header('Connection', 'close')
        self.send_header('Vary', 'Accept-Encoding')
        self.send_header('Cache-Control', 'public, max-age=60, s-maxage=300, stale-while-revalidate=600')
        self._cache_header_sent = True
        self.end_headers()
        self.wfile.write(payload)

        return True

    def send_json(self, data, status_code=200, extra_headers=None):
        raw_payload = json.dumps(data).encode('utf-8')
        elapsed_ms = round((time.perf_counter_ns() - getattr(self, '_req_start_ns', time.perf_counter_ns())) / 1_000_000, 2)
        _PERF_METRICS["total_requests"] += 1
        _PERF_METRICS["latency_sum_ms"] += elapsed_ms
        if elapsed_ms > _PERF_METRICS["max_latency_ms"]:
            _PERF_METRICS["max_latency_ms"] = elapsed_ms
        if status_code >= 500:
            _PERF_METRICS["error_5xx"] += 1
            _LOGGER.error("API %s -> %s (%sms)", getattr(self, 'path', ''), status_code, elapsed_ms)
        elif status_code >= 400:
            _PERF_METRICS["error_4xx"] += 1

        use_raw_gz = len(raw_payload) >= 512
        gz_payload = gzip.compress(raw_payload, compresslevel=5) if use_raw_gz else None

        cache_key = getattr(self, '_cache_store_key', None)
        cache_ttl = getattr(self, '_cache_store_ttl', 0.0)
        is_public_cached = False
        if status_code == 200 and cache_key and cache_ttl > 0:
            is_public_cached = True
            with _PUBLIC_CACHE_LOCK:
                if len(_PUBLIC_API_CACHE) > 250:
                    now_m = time.monotonic()
                    expired = [k for k, v in _PUBLIC_API_CACHE.items() if v[0] <= now_m]
                    for k in expired:
                        _PUBLIC_API_CACHE.pop(k, None)
                    while len(_PUBLIC_API_CACHE) > 200:
                        _PUBLIC_API_CACHE.pop(next(iter(_PUBLIC_API_CACHE)), None)
                _PUBLIC_API_CACHE[cache_key] = (time.monotonic() + cache_ttl, raw_payload, gz_payload)

        # Clear public catalog cache immediately on successful non-auth write mutations
        req_cmd = getattr(self, 'command', 'GET')
        req_path = getattr(self, 'path', '')
        if req_cmd in ('POST', 'PUT', 'DELETE') and 200 <= status_code < 300 and not req_path.startswith('/api/auth/'):
            invalidate_public_api_cache()

        accept_enc = (self.headers.get('Accept-Encoding') or '').lower()
        use_gzip = 'gzip' in accept_enc and gz_payload is not None
        payload = gz_payload if use_gzip else raw_payload

        self.send_response(status_code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        if use_gzip:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('X-Response-Time-Ms', str(elapsed_ms))
        if status_code == 429:
            self.send_header('Retry-After', '60')
        self.apply_cors_headers()
        self.send_header('Connection', 'close')
        has_custom_cc = bool(extra_headers and any(k.lower() == 'cache-control' for k in extra_headers))
        if is_public_cached:
            self.send_header('X-Cache', 'MISS')
            self.send_header('Vary', 'Accept-Encoding')
            self.send_header('Cache-Control', 'public, max-age=60, s-maxage=300, stale-while-revalidate=600')
        elif not has_custom_cc:
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')
        self._cache_header_sent = True
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(payload)

    def read_json_body(self) -> dict:
        try:
            content_length = int(self.headers.get('Content-Length', 0))
        except ValueError:
            return {}
        if content_length <= 0 or content_length > MAX_JSON_BODY_BYTES:
            return {}
        raw = self.rfile.read(content_length)
        self._raw_body_cache = raw
        try:
            data = json.loads(raw.decode('utf-8'))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _extract_cookie_token(self, cookie_header: str | None) -> str | None:
        if not cookie_header:
            return None
        c = cookies.SimpleCookie()
        try:
            c.load(cookie_header)
            if 'devengers_session' in c and c['devengers_session'].value:
                return c['devengers_session'].value.strip()
        except Exception:
            pass
        m = re.search(r'(?:^|;\s*)devengers_session=([^;\s]+)', cookie_header)
        return urllib.parse.unquote(m.group(1)).strip() if m else None

    def get_auth_token(self) -> str | None:
        """Extracts session token from devengers_session cookie or Authorization Bearer header."""
        token = self._extract_cookie_token(self.headers.get('Cookie'))
        if not token:
            auth_header = self.headers.get('Authorization', '')
            if auth_header.startswith('Bearer '):
                token = auth_header[7:].strip()
        return token or None

    def get_current_user(self, lightweight: bool = False) -> dict | None:
        """Extracts user from devengers_session cookie or Authorization header."""
        token = self.get_auth_token()
        if not token:
            return None
        return get_session_auth(token) if lightweight else get_session_user(token)

    def require_admin(self) -> tuple[dict | None, bool]:
        """Ensures request is authenticated as an administrator."""
        user = self.get_current_user()
        if not user or user.get('role') != 'admin':
            self.send_json({"error": "Unauthorized: Administrator access required."}, 401)
            return None, False
        return user, True

    def handle_admin_view_request(self, path: str, head_only: bool = False) -> bool:
        """Enforces real server-side admin authentication before reading or serving any admin HTML view."""
        clean_path = path[:-5] if path.endswith('.html') else path
        view_file = _ADMIN_VIEW_ROUTES.get(clean_path)
        if not view_file:
            return False

        user = self.get_current_user()
        if not user:
            login_loc = f"/login?redirect={urllib.parse.quote(clean_path.lstrip('/'), safe='')}"
            self.send_response(302)
            self.send_header('Location', login_loc)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return True

        if user.get('role') != 'admin':
            denied_html = (
                '<!DOCTYPE html><html><head><meta charset="utf-8">'
                '<meta name="robots" content="noindex, nofollow">'
                '<title>403 Forbidden</title></head>'
                '<body style="font-family:sans-serif;background:#0d0d0d;color:#fff;padding:48px;text-align:center;">'
                '<h1>403 Forbidden</h1>'
                '<p>Administrator privileges are required to access this page.</p>'
                '<p><a href="/" style="color:#CDFF29;">Return Home</a></p>'
                '</body></html>'
            ).encode('utf-8')
            self.send_response(403)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(denied_html)))
            self.end_headers()
            if not head_only:
                self.wfile.write(denied_html)
            return True

        full_path = os.path.join(ADMIN_VIEWS_DIR, view_file)
        if not os.path.isfile(full_path):
            self.send_error(404, "Not Found")
            return True

        with open(full_path, 'rb') as f:
            content = f.read()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        if not head_only:
            self.wfile.write(content)
        return True

    def send_error(self, code, message=None, explain=None):
        if getattr(self, 'path', '').startswith('/api/'):
            self.send_json({"success": False, "error": message or f"Server error ({code})"}, code)
            return
        if code == 500:
            error_file = os.path.join(DIRECTORY, '500.html')
            if os.path.exists(error_file):
                self.send_response(500)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                with open(error_file, 'rb') as f:
                    content = f.read()
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return
        elif code == 404:
            not_found_file = os.path.join(DIRECTORY, '404.html')
            if os.path.exists(not_found_file):
                self.send_response(404)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                with open(not_found_file, 'rb') as f:
                    content = f.read()
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return
        super().send_error(code, message, explain)

    # ------------------ Overridden Static & Caching ------------------

    def end_headers(self):
        path_only = getattr(self, 'path', '').split('?')[0].lower()
        is_cacheable_asset = (
            not IS_DEV_MODE
            and path_only != '/sw.js'
            and not path_only.startswith('/api/')
            and any(path_only.endswith(ext) for ext in ('.css', '.js', '.png', '.jpg', '.jpeg', '.webp', '.svg', '.ico', '.woff2', '.webmanifest'))
        )
        if path_only == '/sw.js':
            self.send_header('Service-Worker-Allowed', '/')
            self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        elif is_cacheable_asset:
            self.send_header('Cache-Control', 'public, max-age=86400, stale-while-revalidate=3600')
        elif not getattr(self, '_cache_header_sent', False):
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')

        # Cyber Defense & Browser Security Headers
        if path_only.startswith('/dvg-studio-k9x2-') or path_only.startswith('/admin-'):
            self.send_header('X-Robots-Tag', 'noindex, nofollow, noarchive')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'SAMEORIGIN')
        self.send_header('X-XSS-Protection', '1; mode=block')
        self.send_header('Referrer-Policy', 'strict-origin-when-cross-origin')
        self.send_header('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
        self.send_header('Cross-Origin-Opener-Policy', 'same-origin-allow-popups')
        if (self.headers.get('X-Forwarded-Proto') or '').strip().lower() == 'https':
            self.send_header('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.apply_cors_headers()
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_HEAD(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        # Canonical host redirect: bare devengers.org -> https://www.devengers.org
        host_only = (self.headers.get('Host') or '').split(':')[0].strip().lower()
        if host_only == 'devengers.org':
            self.send_response(301)
            self.send_header('Location', f'https://www.devengers.org{self.path}')
            self.end_headers()
            return

        # Cyber attack defense: block sensitive resources
        if self.is_blocked_path(path):
            self.send_error(403, "Access Denied: Protected System Resource")
            return

        # Backward-compatible asset folder alias (/Assest/* -> /Assets/*)
        if path.startswith('/Assest/'):
            self.path = '/Assets/' + self.path[len('/Assest/'):]
            path = urllib.parse.urlparse(self.path).path

        # Proper HEAD responses for WhatsApp / Meta / Telegram link-preview crawlers
        if path.startswith('/api/og/') and path.endswith('.png'):
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Cache-Control', 'public, max-age=1800, s-maxage=3600')
            self.end_headers()
            return
        if path.startswith(('/o/', '/poll/', '/post/', '/u/')):
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'public, max-age=120, s-maxage=300')
            self.end_headers()
            return

        # UptimeRobot / health-check: respond 200 OK for any /api/ HEAD request
        # without executing the full handler (HEAD must not send a body)
        if path.startswith('/api/'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            return

        # Duplicate URL normalization: /index(.html) -> /
        if path in ('/index', '/index.html'):
            self.send_response(301)
            self.send_header('Location', '/')
            self.end_headers()
            return
        if path == '/':
            self.path = '/index.html'
        if self.handle_admin_view_request(path, head_only=True):
            return
        if path.startswith('/admin-'):
            self.send_error(404, "Not Found")
            return
        if path in ('/500', '/error/500', '/simulate-500'):
            error_file = os.path.join(DIRECTORY, '500.html')
            if os.path.exists(error_file):
                self.send_response(500)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(os.path.getsize(error_file)))
                self.end_headers()
                return
        if path in ('/404', '/error/404'):
            not_found_file = os.path.join(DIRECTORY, '404.html')
            if os.path.exists(not_found_file):
                self.send_response(404)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Content-Length', str(os.path.getsize(not_found_file)))
                self.end_headers()
                return
        super().do_HEAD()

    # ------------------ HTTP Method Dispatchers ------------------

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # Canonical host redirect: bare devengers.org -> https://www.devengers.org
        host_only = (self.headers.get('Host') or '').split(':')[0].strip().lower()
        if host_only == 'devengers.org':
            self.send_response(301)
            self.send_header('Location', f'https://www.devengers.org{self.path}')
            self.end_headers()
            return

        # Cyber attack defense: block sensitive files from being read/downloaded
        if self.is_blocked_path(path):
            self.send_error(403, "Access Denied: Protected System Resource")
            return

        # Backward-compatible asset folder alias (/Assest/* -> /Assets/*)
        if path.startswith('/Assest/'):
            self.path = '/Assets/' + self.path[len('/Assest/'):]
            path = urllib.parse.urlparse(self.path).path

        # Fast-path: Serve pre-compressed RAM cache for public catalog GET endpoints
        cache_ttl = _PUBLIC_CACHE_TTL_MAP.get(path)
        if cache_ttl is not None:
            cache_key = (path, parsed.query)
            if self._try_send_public_cache(cache_key):
                return
            self._cache_store_key = cache_key
            self._cache_store_ttl = cache_ttl

        # Protected Admin Studio HTML Views (Real Server-Side Authentication Required)
        if self.handle_admin_view_request(path, head_only=False):
            return

        # Legacy /admin-* paths are permanently disabled (404 with no redirect leak)
        if path.startswith('/admin-'):
            self.send_error(404, "Not Found")
            return

        # 1. Duplicate URL normalization: /index(.html) -> 301 /, and / serves index.html directly (200 OK)
        if path in ('/index', '/index.html'):
            self.send_response(301)
            self.send_header('Location', '/')
            self.end_headers()
            return
        if path == '/':
            self.path = '/index.html'
            super().do_GET()
            return

        # 1a. Explicit 500 error page route / test endpoint
        if path in ('/500', '/error/500', '/simulate-500'):
            error_file = os.path.join(DIRECTORY, '500.html')
            if os.path.exists(error_file):
                self.send_response(500)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                with open(error_file, 'rb') as f:
                    content = f.read()
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return

        # 1b. Explicit 404 error page route
        if path in ('/404', '/error/404'):
            not_found_file = os.path.join(DIRECTORY, '404.html')
            if os.path.exists(not_found_file):
                self.send_response(404)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                with open(not_found_file, 'rb') as f:
                    content = f.read()
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return

        # 2. Public API: Current Session Profile
        if path == '/api/auth/me':
            token = self.get_auth_token()
            user = get_session_user(token) if token else None
            if user:
                self.send_json({"authenticated": True, "user": user, "token": token})
            else:
                self.send_json({"authenticated": False, "user": None})
            return

        # 2a. Public API: Google OAuth Config & Firebase Auth Config
        if path == '/api/auth/google/config':
            self.send_json({"client_id": os.environ.get("DEVENGERS_GOOGLE_CLIENT_ID", "")})
            return

        if path == '/api/auth/firebase/config':
            self.send_json(get_firebase_public_config())
            return

        # 2a-2. Uptime & Performance Health Endpoint
        if path == '/api/health':
            db_ok = False
            try:
                conn = get_connection()
                conn.execute("SELECT 1").fetchone()
                conn.close()
                db_ok = True
            except Exception as exc:
                _LOGGER.error("Health check DB failure: %s", exc)
            total_req = max(1, _PERF_METRICS["total_requests"])
            self.send_json({
                "status": "ok" if db_ok else "degraded",
                "database": "connected" if db_ok else "error",
                "environment": APP_ENV,
                "uptime_seconds": round(time.time() - _SERVER_START_TS, 1),
                "metrics": {
                    "requests": _PERF_METRICS["total_requests"],
                    "errors_4xx": _PERF_METRICS["error_4xx"],
                    "errors_5xx": _PERF_METRICS["error_5xx"],
                    "avg_latency_ms": round(_PERF_METRICS["latency_sum_ms"] / total_req, 2),
                    "max_latency_ms": _PERF_METRICS["max_latency_ms"],
                }
            }, 200 if db_ok else 503)
            return

        if path == '/api/admin/metrics':
            user, ok = self.require_admin()
            if not ok:
                return
            self.send_json({
                "success": True,
                "environment": APP_ENV,
                "uptime_seconds": round(time.time() - _SERVER_START_TS, 1),
                **_PERF_METRICS,
            })
            return

        # 2b. User Profile API
        if path == '/api/user/profile':
            self.handle_get_user_profile()
            return

        # 2c. User Course Completion Tracking
        if path == '/api/user/course-progress':
            self.handle_get_user_course_progress()
            return

        # 2d. User Applications Tracking (Jobs, Internships, Events)
        if path == '/api/user/applications':
            self.handle_get_user_applications()
            return

        # 3. Public API: List Published Events
        if path == '/api/events':
            self._last_query = query
            self.handle_public_events(query)
            return

        # 3a-single. Public API: Single Published Event Detail (includes full_description + related)
        if path.startswith('/api/events/') and path not in ('/api/events/featured',):
            evt_id = urllib.parse.unquote(path[len('/api/events/'):]).strip('/')
            if evt_id and '/' not in evt_id:
                self.handle_public_single_event(evt_id)
                return

        # 3a-og. Dynamic Opportunity Detail Page with Server-Side Open Graph Preview (/o/<id>)
        if path.startswith('/o/'):
            evt_id = urllib.parse.unquote(path[len('/o/'):]).strip('/')
            if evt_id and '/' not in evt_id:
                self.handle_opportunity_page_with_og(evt_id)
                return

        # 3a-og2. Dynamic WhatsApp/Social Preview Cards for Polls, Posts & Profiles
        if path.startswith('/api/og/poll/') and path.endswith('.png'):
            poll_id = urllib.parse.unquote(path[len('/api/og/poll/'):-4]).strip('/')
            self.handle_og_poll_png(poll_id)
            return
        if path.startswith('/api/og/post/') and path.endswith('.png'):
            post_id = urllib.parse.unquote(path[len('/api/og/post/'):-4]).strip('/')
            self.handle_og_post_png(post_id)
            return
        if path.startswith('/poll/'):
            poll_id = urllib.parse.unquote(path[len('/poll/'):]).strip('/')
            if poll_id and '/' not in poll_id:
                self.handle_poll_page_with_og(poll_id)
                return
        if path.startswith('/post/'):
            post_id = urllib.parse.unquote(path[len('/post/'):]).strip('/')
            if post_id and '/' not in post_id:
                self.handle_post_page_with_og(post_id)
                return
        if path.startswith('/u/'):
            user_id = urllib.parse.unquote(path[len('/u/'):]).strip('/')
            if user_id and '/' not in user_id:
                self.handle_profile_page_with_og(user_id)
                return

        # 3a. Public API: Featured Events Sidebar (Admin-curated or Auto Devengers fallback)
        if path == '/api/events/featured':
            self.handle_featured_events()
            return

        # 3b. Public API: List Courses & Learn Resources + Weekly Sync Info
        if path == '/api/courses':
            self.handle_public_courses(query)
            return

        if path == '/api/courses/sync-info':
            from db import get_setting
            self.send_json({
                "success": True,
                "schedule": "Weekly (Every 7 Days)",
                "last_sync_time": get_setting("last_learn_sync_time", ""),
                "last_sync_count": int(get_setting("last_learn_sync_count", "0") or 0),
                "auto_enabled": get_setting("auto_learn_sync_enabled", "true") == "true"
            })
            return

        # 3c. Public API: List University PYQs & Campus Curriculum + Safe PDF Stream Proxy
        if path == '/api/pyqs':
            self.handle_get_pyqs(query)
            return

        if path == '/api/pyqs/proxy':
            self.handle_pyq_pdf_proxy(query)
            return

        # 3d. Public API: DSA Sheet (Arrays to DP)
        if path == '/api/dsa/sheet':
            self.send_json({"success": True, "data": dsa_service.get_dsa_catalog()})
            return

        # 3e. Public API: Problem of the Day (POTD)
        if path == '/api/dsa/potd':
            self.send_json({"success": True, "potd": dsa_service.get_potd()})
            return

        # 3f. User API: DSA Progress (Solved & Revision)
        if path == '/api/user/dsa-progress':
            user = self.get_current_user()
            if not user:
                self.send_json({"success": True, "authenticated": False, "solved": [], "revision": [], "heatmap": {}, "max_streak": 1})
                return
            progress = get_user_dsa_progress(user["id"])
            profile = get_user_full_profile(user["id"])
            self.send_json({
                "success": True,
                "authenticated": True,
                "solved": progress["solved"],
                "revision": progress["revision"],
                "streak": profile.get("streak_count", 1),
                "max_streak": max(profile.get("streak_count", 1), 1),
                "questions_solved_total": profile.get("questions_solved_total", 0),
                "heatmap": profile.get("heatmap", {})
            })
            return

        # Clean URL & Legacy Aliases
        if path in ('/social.html', '/events'):
            self.path = '/events.html'
            super().do_GET()
            return

        if path in ('/articles.html', '/campus', '/resources'):
            self.path = '/campus.html'
            super().do_GET()
            return

        if path in ('/pricing.html', '/dsa-streak.html', '/streak.html', '/dsa'):
            self.path = '/dsa.html'
            super().do_GET()
            return

        if path in ('/learn', '/courses'):
            self.path = '/learn.html'
            super().do_GET()
            return

        if path in ('/gallery',):
            self.path = '/gallery.html'
            super().do_GET()
            return

        if path in ('/certificates',):
            self.path = '/certificates.html'
            super().do_GET()
            return

        if path in ('/refer-rank', '/refer', '/rank') or re.match(r'^/r/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)?/?$', path):
            self.path = '/refer-rank.html'
            super().do_GET()
            return

        if path in ('/directory', '/directory.html'):
            self.send_response(302)
            self.send_header('Location', '/')
            self.end_headers()
            return

        if path in ('/jobs', '/careers'):
            self.path = '/jobs.html'
            super().do_GET()
            return

        if path in ('/about',):
            self.path = '/about.html'
            super().do_GET()
            return

        if path in ('/details', '/founder'):
            self.path = '/details.html'
            super().do_GET()
            return

        if path in ('/contact',):
            self.path = '/contact.html'
            super().do_GET()
            return

        if path in ('/privacy', '/privacy-policy'):
            self.path = '/privacy.html'
            super().do_GET()
            return

        if path in ('/terms', '/terms-of-service', '/tos'):
            self.path = '/terms.html'
            super().do_GET()
            return

        if path in ('/login',):
            self.path = '/login.html'
            super().do_GET()
            return

        if path in ('/forgot-password', '/reset-password'):
            self.path = '/forgot-password.html'
            super().do_GET()
            return

        if path in ('/register', '/signup'):
            self.path = '/register.html'
            super().do_GET()
            return

        if path in ('/profile',):
            self.path = '/profile.html'
            super().do_GET()
            return

        if path in ('/settings',):
            self.path = '/settings.html'
            super().do_GET()
            return

        if path in ('/devcircle', '/circle', '/studentverse', '/campus-buzz', '/buzz'):
            self.path = '/devcircle.html'
            super().do_GET()
            return

        if path == '/robots.txt':
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            with open(os.path.join(DIRECTORY, 'robots.txt'), 'rb') as f:
                content = f.read()
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return

        if path == '/sitemap.xml':
            self.send_response(200)
            self.send_header('Content-Type', 'application/xml; charset=utf-8')
            with open(os.path.join(DIRECTORY, 'sitemap.xml'), 'rb') as f:
                content = f.read()
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)
            return

        # Assets typo tolerance (/assets/ -> /Assets/)
        if path.startswith('/assets/'):
            self.path = '/Assets/' + path[len('/assets/'):]
            super().do_GET()
            return

        # 4. Public API: Single Event Detail
        if path.startswith('/api/events/'):
            event_id = path[len('/api/events/'):]
            self.handle_public_single_event(event_id)
            return

        # 4c. Public API: Certificates Competitions
        if path == '/api/certificates/competitions':
            self.send_json({"success": True, "competitions": certificate_service.get_public_competitions()})
            return

        # 4c2. User Certificates API
        if path == '/api/certificates/my-certificates':
            user = self.get_current_user()
            if not user:
                self.send_json({"success": False, "error": "Unauthorized"}, 401)
                return
            email = (user.get('email') or '').strip()
            if user.get('role') == 'admin' and query:
                req_email = (query.get('email', [''])[0] or '').strip()
                if req_email:
                    email = req_email
            if not email:
                self.send_json({"success": True, "certificates": []})
                return
            certs = certificate_service.get_user_certificates(email)
            self.send_json({"success": True, "certificates": certs, "email": email})
            return

        # 4c3. Public / User API: Notifications
        if path == '/api/notifications':
            user = self.get_current_user()
            user_id = user['id'] if user else None
            notifs, unread = db.get_notifications_for_user(user_id)
            self.send_json({"success": True, "notifications": notifs, "unread_count": unread})
            return

        # 4c4. Admin API: Get pushed notifications
        if path == '/api/admin/notifications':
            user, ok = self.require_admin()
            if not ok:
                return
            items = db.get_all_broadcast_notifications()
            self.send_json({"success": True, "notifications": items})
            return

        # 4c5. Admin API: Signed-up members list & live count (strictly admin-only)
        if path == '/api/admin/members':
            user, ok = self.require_admin()
            if not ok:
                return
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            search = (qs.get('q', [''])[0] or '').strip()
            try:
                limit = int(qs.get('limit', ['500'])[0])
            except (ValueError, TypeError):
                limit = 500
            try:
                offset = int(qs.get('offset', ['0'])[0])
            except (ValueError, TypeError):
                offset = 0
            result = db.get_all_members(search=search, limit=limit, offset=offset)
            self.send_json({"success": True, **result})
            return


        # 4d. Admin API: Certificate Competitions
        if path == '/api/admin/certificates':
            user, ok = self.require_admin()
            if not ok:
                return
            self.send_json({"success": True, "competitions": certificate_service.get_admin_competitions()})
            return

        if path.startswith('/api/admin/certificates/') and path.endswith('/participants'):
            comp_id = path[len('/api/admin/certificates/'):-len('/participants')]
            user, ok = self.require_admin()
            if not ok:
                return
            self.send_json({"success": True, **certificate_service.get_competition_participants(comp_id)})
            return

        if path.startswith('/api/admin/certificates/') and not path.endswith('/participants'):
            comp_id = path[len('/api/admin/certificates/'):]
            user, ok = self.require_admin()
            if not ok:
                return
            comp = certificate_service.get_admin_competition(comp_id)
            if not comp:
                self.send_json({"error": "Competition not found"}, 404)
                return
            self.send_json({"success": True, "competition": comp})
            return

        if path == '/api/admin/certificates-issues':
            user, ok = self.require_admin()
            if not ok:
                return
            self.send_json({"success": True, "issues": certificate_service.get_all_issues()})
            return

        # 4e. Refer Rank Public & Admin APIs
        if path == '/api/refer-rank/events':
            self.send_json({"success": True, "events": refer_rank_service.list_events(include_admin=False)})
            return

        if path == '/api/refer-rank/me':
            user = self.get_current_user()
            event_q = query.get('event', [''])[0] or query.get('event_id', [''])[0]
            ref_q = query.get('ref', [''])[0].strip().upper()
            payload = refer_rank_service.get_user_refer_status(user, event_q)
            if ref_q:
                refer_rank_service.record_raw_click(event_q, ref_q)
                payload["referrer"] = refer_rank_service.get_referrer_preview(ref_q, event_q)
            self.send_json({"success": True, **payload})
            return

        if path == '/api/refer-rank/leaderboard':
            event_q = query.get('event', [''])[0] or query.get('event_id', [''])[0]
            data = refer_rank_service.get_public_leaderboard(event_q)
            self.send_json({"success": True, **data})
            return

        if path == '/api/admin/refer-rank/events':
            user, ok = self.require_admin()
            if not ok:
                return
            self.send_json({"success": True, "events": refer_rank_service.list_events(include_admin=True)})
            return

        if path == '/api/admin/refer-rank/participants':
            user, ok = self.require_admin()
            if not ok:
                return
            event_q = query.get('event', [''])[0] or query.get('event_id', [''])[0]
            self.send_json({"success": True, **refer_rank_service.admin_list_participants(event_q)})
            return

        # 5. Admin API: List All Events with Stats
        if path == '/api/admin/events':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_admin_events(query)
            return

        # 5b. Admin API: Weekly Courses Sync Status & List All Courses with Stats
        if path == '/api/admin/courses/sync-status':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_learn_sync_status()
            return

        if path == '/api/admin/courses':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_admin_courses(query)
            return

        # 6. Admin API: Single Event for Editing
        if path.startswith('/api/admin/events/'):
            user, ok = self.require_admin()
            if not ok:
                return
            event_id = path[len('/api/admin/events/'):]
            self.handle_admin_single_event(event_id)
            return

        # 6b. Admin API: Learn Settings
        if path == '/api/admin/learn/settings':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_get_learn_settings()
            return

        # 6c. Admin API: Single Course for Editing
        if path.startswith('/api/admin/courses/'):
            user, ok = self.require_admin()
            if not ok:
                return
            course_id = path[len('/api/admin/courses/'):]
            self.handle_admin_single_course(course_id)
            return

        # 7. Admin API: Job & Internship Sync Status
        if path == '/api/admin/jobs/sync-status':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_sync_status()
            return

        # 8. Admin API: Campus Summary & Weekly Sync Status
        if path == '/api/admin/campus/sync-status':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_campus_sync_status()
            return

        if path == '/api/admin/gallery/sync-status':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_gallery_sync_status()
            return

        if path == '/api/gallery/sync-info':
            from db import get_setting
            self.send_json({
                "success": True,
                "schedule": "Monthly (Every 30 Days)",
                "last_sync_time": get_setting("last_gallery_events_sync_time", ""),
                "last_sync_count": int(get_setting("last_gallery_events_sync_count", "0") or 0),
                "auto_enabled": get_setting("auto_gallery_events_sync_enabled", "true") == "true"
            })
            return

        if path == '/api/admin/campus/summary':
            user, ok = self.require_admin()
            if not ok:
                return
            self.send_json({"success": True, "summary": campus_service.get_campus_summary()})
            return

        # 9. Admin API: Campus Universities
        if path == '/api/admin/campus/universities':
            user, ok = self.require_admin()
            if not ok:
                return
            catalog = campus_service.get_catalog_data()
            self.send_json({"success": True, "universities": catalog.get("universities", [])})
            return

        # 10. Admin API: Campus Curriculum
        if path == '/api/admin/campus/curriculum':
            user, ok = self.require_admin()
            if not ok:
                return
            catalog = campus_service.get_catalog_data()
            self.send_json({"success": True, "curriculum": catalog.get("curriculum", {})})
            return

        # 11. Admin API: Campus Papers List
        if path == '/api/admin/campus/papers':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_admin_campus_papers(query)
            return

        # 12. Admin API: Single Campus Paper
        if path.startswith('/api/admin/campus/papers/'):
            user, ok = self.require_admin()
            if not ok:
                return
            paper_id = path[len('/api/admin/campus/papers/'):]
            catalog = campus_service.get_catalog_data()
            paper = next((p for p in catalog.get("papers", []) if p["id"] == paper_id), None)
            if not paper:
                self.send_json({"error": "Paper not found"}, 404)
                return
            self.send_json({"success": True, "paper": paper})
            return

        # 13. Gallery Posters API (Auto Horizontal Advertising Banner — strictly active only on public route)
        if path == '/api/gallery/posters':
            self.send_json({"success": True, "posters": gallery_service.get_posters(only_active=True)})
            return

        if path == '/api/admin/gallery/posters':
            user, ok = self.require_admin()
            if not ok:
                return
            self.send_json({"success": True, "posters": gallery_service.get_posters(only_active=False)})
            return

        # 14. Previous Events API (Replaces On the Web)
        if path == '/api/gallery/previous-events':
            self.send_json({"success": True, "events": gallery_service.get_previous_events()})
            return

        if path == '/api/admin/gallery/previous-events':
            user, ok = self.require_admin()
            if not ok:
                return
            self.send_json({"success": True, "events": gallery_service.get_previous_events()})
            return

        # 15. Community Projects API (Publicly browseable, managed by logged-in users & admin)
        if path == '/api/community/project-of-the-day':
            spot = gallery_service.select_project_of_the_day()
            self.send_json({
                "success": True,
                "slot_date": gallery_service._current_spotlight_slot_ist(),
                "refresh_time_ist": "17:00 IST",
                "project": spot
            })
            return

        if path == '/api/community/likes':
            user = self.get_current_user()
            liked_ids = gallery_service.get_user_liked_project_ids(user["id"]) if user else []
            self.send_json({"success": True, "liked_ids": liked_ids})
            return

        if path == '/api/community/projects':
            search = query.get("search", [None])[0]
            category = query.get("category", [None])[0]
            all_projs = gallery_service.get_community_projects(search=search, category=category)
            paged_projs, pag_meta = self.paginate_items(all_projs, query)
            resp = {"success": True, "projects": paged_projs}
            if pag_meta:
                resp["pagination"] = pag_meta
            self.send_json(resp)
            return

        if path.startswith('/api/community/projects/') and path.endswith('/comments'):
            proj_id = path[len('/api/community/projects/'):-len('/comments')]
            self.send_json({"success": True, "comments": gallery_service.get_project_comments(proj_id)})
            return

        if path.startswith('/api/community/projects/'):
            proj_id = path[len('/api/community/projects/'):]
            proj = gallery_service.get_community_project(proj_id)
            if not proj:
                self.send_json({"error": "Project not found"}, 404)
                return
            comments = gallery_service.get_project_comments(proj_id)
            self.send_json({"success": True, "project": proj, "comments": comments})
            return

        # 16. User My Projects API
        if path in ('/api/user/my-projects', '/api/user/projects'):
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Unauthorized"}, 401)
                return
            self.send_json({"success": True, "projects": gallery_service.get_user_projects(user["id"])})
            return

        # Check if static file exists, else serve custom 404
        clean_path = urllib.parse.unquote(path.lstrip('/'))
        file_path = os.path.join(DIRECTORY, clean_path)
        # --- STUDENTVERSE (CAMPUS BUZZ) & LINKEDIN-STYLE PUBLIC PROFILES ---
        if path.startswith('/api/public-profile/'):
            target_uid = path[len('/api/public-profile/'):].strip('/')
            prof = studentverse_service.get_public_profile(target_uid)
            if not prof:
                self.send_json({"error": "Profile not found"}, 404)
                return
            self.send_json({"success": True, "profile": prof})
            return

        if path == '/api/user/settings':
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required"}, 401)
                return
            prof = studentverse_service.get_public_profile(user['id'])
            self.send_json({"success": True, "profile": prof, "email": user.get('email'), "avatar_presets": studentverse_service.DEFAULT_AVATAR_PRESETS})
            return

        if path in ('/api/devcircle/trending', '/api/studentverse/trending'):
            self.send_json({"success": True, **studentverse_service.get_trending_summary()})
            return

        if path in ('/api/devcircle/feed', '/api/studentverse/feed'):
            user = self.get_current_user()
            post_type = (query.get('type', ['all'])[0] or 'all').strip()
            college = (query.get('college', [''])[0] or '').strip()
            tag = (query.get('tag', [''])[0] or '').strip()
            sort_mode = (query.get('sort', ['top'])[0] or 'top').strip()
            try:
                limit = int((query.get('limit', ['20'])[0] or '20'))
            except (ValueError, TypeError):
                limit = 20
            try:
                offset = int((query.get('offset', ['0'])[0] or '0'))
            except (ValueError, TypeError):
                offset = 0
            posts = studentverse_service.get_feed(post_type=post_type, college=college, tag=tag, limit=limit, offset=offset, user_id=(user['id'] if user else ''), sort=sort_mode)
            self.send_json({"success": True, "posts": posts, "sort": sort_mode})
            return

        if (path.startswith('/api/devcircle/posts/') or path.startswith('/api/studentverse/posts/')) and path.endswith('/replies'):
            prefix = '/api/devcircle/posts/' if path.startswith('/api/devcircle/posts/') else '/api/studentverse/posts/'
            pid = path[len(prefix):-len('/replies')].strip('/')
            self.send_json({"success": True, "replies": studentverse_service.get_replies(pid)})
            return

        if path in ('/api/devcircle/follow', '/api/studentverse/follow'):
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to follow developers"}, 401)
                return
            data = self.read_json_body() or {}
            target_uid = (data.get('target_user_id') or '').strip()
            res = studentverse_service.toggle_follow(user['id'], target_uid)
            self.send_json(res, 200 if res.get('success') else 400)
            return

        if path in ('/api/devcircle/polls', '/api/studentverse/polls'):
            user = self.get_current_user()
            self.send_json({"success": True, "polls": studentverse_service.get_polls(user_id=(user['id'] if user else ''))})
            return

        if path in ('/api/devcircle/challenges', '/api/studentverse/challenges'):
            user = self.get_current_user()
            self.send_json({"success": True, "challenges": studentverse_service.get_challenges(user_id=(user['id'] if user else ''))})
            return

        if path in ('/api/devcircle/me-stats', '/api/studentverse/me-stats'):
            viewer = self.get_current_user()
            if not viewer:
                self.send_json({"success": True, "authenticated": False, "followers_count": 0, "posts_count": 0, "post_streak": 0, "badges_count": 0, "streak_dates": []})
                return
            st = studentverse_service.get_my_circle_stats(viewer['id'])
            self.send_json({"success": True, "authenticated": True, **st})
            return

        if path in ('/api/devcircle/people', '/api/studentverse/people'):
            q = (query.get('q', [''])[0] or '').strip()
            try:
                limit = int((query.get('limit', ['50'])[0] or '50'))
            except (ValueError, TypeError):
                limit = 50
            try:
                page = max(1, int((query.get('page', ['1'])[0] or '1')))
            except (ValueError, TypeError):
                page = 1
            offset = (page - 1) * limit
            viewer = self.get_current_user()
            people, total = studentverse_service.get_people_directory(search=q, limit=limit, offset=offset, viewer_id=(viewer['id'] if viewer else ''))
            total_pages = max(1, (total + limit - 1) // limit)
            self.send_json({
                "success": True,
                "people": people,
                "total": total,
                "page": page,
                "limit": limit,
                "total_pages": total_pages
            })
            return

        if clean_path and not os.path.exists(file_path) and not path.startswith('/api/'):
            not_found_file = os.path.join(DIRECTORY, '404.html')
            if os.path.exists(not_found_file):
                self.send_response(404)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                with open(not_found_file, 'rb') as f:
                    content = f.read()
                self.send_header('Content-Length', str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return

        # Default: Serve static files
        super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        # Cyber attack defense: block dangerous paths
        if self.is_blocked_path(path):
            self.send_error(403, "Access Denied: Protected System Resource")
            return

        if not security_utils.verify_csrf_origin(self.headers):
            self.send_json({"success": False, "error": "Untrusted request origin (CSRF blocked)."}, 403)
            return

        # Self-service GDPR Account Deletion (POST alias)
        if path == '/api/user/delete-account':
            self.handle_delete_user_account()
            return

        # Admin: On-demand Database Snapshot Backup
        if path == '/api/admin/system/backup':
            user, ok = self.require_admin()
            if not ok:
                return
            try:
                res = backup_db.create_backup()
                self.send_json(res)
            except Exception as exc:
                _LOGGER.error("Backup creation failed: %s", exc)
                self.send_json({"success": False, "error": "Backup failed"}, 500)
            return

        # 0a. Auth: Send Email OTP
        if path == '/api/auth/send-otp':
            self.handle_send_otp()
            return

        # 0a-2. Auth: Pre-verify OTP Code
        if path == '/api/auth/verify-otp':
            self.handle_verify_otp()
            return

        # 0b. Auth: Reset Password
        if path == '/api/auth/reset-password':
            self.handle_reset_password()
            return

        # 0. Auth: Register
        if path == '/api/auth/register':
            self.handle_register()
            return

        # 1. Auth: Login
        if path == '/api/auth/login':
            self.handle_login()
            return

        # 1b. Auth: Google Sign-In
        if path == '/api/auth/google':
            self.handle_google_auth()
            return

        # 1c. Auth: Firebase Social Auth (Google, Apple, GitHub, Microsoft)
        if path == '/api/auth/firebase':
            self.handle_firebase_auth()
            return

        # 2. Auth: Logout
        if path == '/api/auth/logout':
            self.handle_logout()
            return

        # 3. Admin: Create Event
        if path == '/api/admin/events':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_create_event(user)
            return

        # 4. Admin: Upload Thumbnail
        if path == '/api/admin/upload':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_image_upload()
            return

        # 5. Admin: Update Status (Publish / Unpublish / Archive)
        match_status = re.match(r'^/api/admin/events/([a-zA-Z0-9_\-]+)/status$', path)
        if match_status:
            user, ok = self.require_admin()
            if not ok:
                return
            event_id = match_status.group(1)
            self.handle_update_event_status(event_id)
            return

        # 5b. Admin: Toggle Featured Sidebar Flag
        match_feature = re.match(r'^/api/admin/events/([a-zA-Z0-9_\-]+)/feature$', path)
        if match_feature:
            user, ok = self.require_admin()
            if not ok:
                return
            event_id = match_feature.group(1)
            self.handle_toggle_event_featured(event_id)
            return

        # 5c. Admin: Pre-Live System Check across all Event Sections
        if path == '/api/admin/events/system-check':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_admin_events_system_check()
            return

        # 6. Admin: Trigger Instant Job & Event Sync + Settings + Expired Cleanup
        if path == '/api/admin/jobs/sync':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_trigger_sync()
            return

        if path == '/api/admin/jobs/sync-settings':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_toggle_sync_settings()
            return

        if path == '/api/admin/jobs/purge-expired':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_purge_expired_events()
            return

        # 7. Admin: Flash Event Auto-Fetch (Hackathon / Quiz via Link)
        if path == '/api/admin/events/flash-fetch':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_flash_fetch()
            return

        # 8. Admin: Create Course / Resource
        if path == '/api/admin/courses':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_create_course()
            return

        # 9. Admin: Reseed Starter Courses & Weekly Course Sync
        if path == '/api/admin/courses/seed':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_reseed_courses()
            return

        if path == '/api/admin/courses/sync':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_trigger_learn_sync()
            return

        if path == '/api/admin/courses/sync-settings':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_toggle_learn_sync_settings()
            return

        # 10. Admin: Update Course Status (Published, Draft, Archived)
        match_course_status = re.match(r'^/api/admin/courses/([a-zA-Z0-9_\-]+)/status$', path)
        if match_course_status:
            user, ok = self.require_admin()
            if not ok:
                return
            course_id = match_course_status.group(1)
            self.handle_update_course_status(course_id)
            return

        # 11. Admin: Update Learn Settings (Paid Coming Soon configs)
        if path == '/api/admin/learn/settings':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_update_learn_settings()
            return

        # 12. User: Toggle Course Completion / Progress Tick
        if path == '/api/user/course-progress':
            self.handle_toggle_course_progress()
            return

        # 13. User: Toggle Applied Opportunity (Job, Internship, Hackathon, Quiz)
        if path == '/api/user/applications':
            self.handle_toggle_application()
            return

        # 14. User: Log Study Activity & Questions Solved (Heatmap)
        if path == '/api/user/study-activity':
            self.handle_log_study_activity()
            return

        # 15. Admin: Save University (Add or Edit)
        if path == '/api/admin/campus/university':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_save_university()
            return

        # 16. Admin: Save Curriculum (Add or Edit Semester Curriculum)
        if path == '/api/admin/campus/curriculum':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_save_curriculum()
            return

        # 17. Admin: Save / Upload Paper (Add or Edit Paper)
        if path == '/api/admin/campus/paper':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_save_paper()
            return

        # 18. Admin: Upload PDF Question Paper File & Weekly Real PYQ Sync
        if path == '/api/admin/campus/upload-pdf':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_campus_pdf_upload()
            return

        if path == '/api/admin/campus/sync':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_trigger_campus_sync()
            return

        if path == '/api/admin/campus/sync-settings':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_toggle_campus_sync_settings()
            return

        if path == '/api/admin/gallery/sync':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_trigger_gallery_sync()
            return

        if path == '/api/admin/gallery/sync-settings':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_toggle_gallery_sync_settings()
            return

        # 19. User: Toggle DSA Problem (Solved or Revision)
        if path == '/api/user/dsa-progress':
            self.handle_toggle_dsa_progress()
            return

        # 20. User: Update Profile (POST support)
        if path == '/api/user/profile':
            self.handle_update_user_profile()
            return

        # 21. User: Daily Streak Check-in
        if path == '/api/user/checkin':
            self.handle_user_daily_checkin()
            return

        # 22. User: Upload Avatar or Banner Image (Multipart or Base64 JSON)
        if path == '/api/user/upload-media':
            self.handle_user_media_upload()
            return
        # 23. Admin: Gallery Posters Create
        if path == '/api/admin/gallery/posters':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_gallery_posters_create()
            return

        # 24. Admin: Previous Events Create
        if path == '/api/admin/gallery/previous-events':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_previous_events_create()
            return

        # 25. User: Community Projects Create (Logged-in members)
        if path == '/api/community/projects':
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to publish community projects"}, 401)
                return
            self.handle_community_project_create(user)
            return

        # 26. User: Community Project Comments / Chat (Logged-in members)
        match_like = re.match(r'^/api/community/projects/([a-zA-Z0-9_\-]+)/like$', path)
        if match_like:
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to like projects"}, 401)
                return
            proj_id = match_like.group(1)
            result, err = gallery_service.toggle_project_like(proj_id, user["id"])
            if err:
                self.send_json({"error": err}, 404 if err == "Project not found" else 400)
                return
            invalidate_public_api_cache()
            self.send_json({"success": True, **result})
            return

        match_comment = re.match(r'^/api/community/projects/([a-zA-Z0-9_\-]+)/comments$', path)
        if match_comment:
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to comment or ask questions"}, 401)
                return
            proj_id = match_comment.group(1)
            self.handle_community_project_comment_create(proj_id, user)
            return

        # --- STUDENTVERSE (CAMPUS BUZZ), RICH SETTINGS & PASSWORD CHANGE ---
        if path == '/api/user/settings':
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required"}, 401)
                return
            data = self.read_json_body() or {}
            res = studentverse_service.update_rich_profile(user['id'], data)
            if not res.get('success'):
                self.send_json(res, 400)
                return
            invalidate_public_api_cache()
            self.send_json(res)
            return

        if path == '/api/auth/change-password':
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required"}, 401)
                return
            client_ip = self.get_client_ip()
            if is_rate_limited(f"chpw:{client_ip}", limit=10, window_sec=300):
                self.send_json({"error": "Too many attempts. Please wait a few minutes."}, 429)
                return
            data = self.read_json_body() or {}
            current_pw = str(data.get('current_password') or '')
            new_pw = str(data.get('new_password') or '')
            if len(new_pw) < 8:
                self.send_json({"error": "New password must be at least 8 characters."}, 400)
                return
            from db import get_connection as _gc
            from auth import hash_password as _hp, verify_password as _vp
            conn = _gc()
            try:
                cur = conn.cursor()
                cur.execute("SELECT password_hash, salt FROM users WHERE id = ?", (user['id'],))
                urow = cur.fetchone()
                if not urow:
                    self.send_json({"error": "Account not found."}, 404)
                    return
                if not _vp(current_pw, urow['password_hash'], urow['salt']):
                    self.send_json({"error": "Current password is incorrect."}, 403)
                    return
                new_hash, new_salt = _hp(new_pw)
                cur.execute("UPDATE users SET password_hash = ?, salt = ? WHERE id = ?", (new_hash, new_salt, user['id']))
                conn.commit()
            finally:
                conn.close()
            self.send_json({"success": True, "message": "Password updated successfully."})
            return

        if path in ('/api/devcircle/impressions', '/api/studentverse/impressions'):
            data = self.read_json_body() or {}
            cnt = studentverse_service.record_impressions(data.get('post_ids') or [])
            self.send_json({"success": True, "recorded": cnt})
            return

        if path in ('/api/devcircle/posts', '/api/studentverse/posts'):
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to post in DevCircle"}, 401)
                return
            client_ip = self.get_client_ip()
            if is_rate_limited(f"sv_post:{user['id']}", limit=15, window_sec=300):
                self.send_json({"error": "Slow down a bit before posting again."}, 429)
                return
            data = self.read_json_body() or {}
            res = studentverse_service.create_post(user, data)
            self.send_json(res, 200 if res.get('success') else 400)
            return

        m_sv_reply = re.match(r'^/api/(?:devcircle|studentverse)/posts/([a-zA-Z0-9_\-]+)/replies$', path)
        if m_sv_reply:
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to reply"}, 401)
                return
            data = self.read_json_body() or {}
            res = studentverse_service.create_reply(user, m_sv_reply.group(1), data.get('body', ''))
            self.send_json(res, 200 if res.get('success') else 400)
            return

        if path in ('/api/devcircle/helpful', '/api/studentverse/helpful'):
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required"}, 401)
                return
            data = self.read_json_body() or {}
            res = studentverse_service.toggle_helpful(user['id'], data.get('target_type', 'post'), data.get('target_id', ''))
            self.send_json(res, 200 if res.get('success') else 400)
            return

        m_sv_accept = re.match(r'^/api/(?:devcircle|studentverse)/posts/([a-zA-Z0-9_\-]+)/accept$', path)
        if m_sv_accept:
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required"}, 401)
                return
            data = self.read_json_body() or {}
            res = studentverse_service.accept_reply(user['id'], m_sv_accept.group(1), data.get('reply_id', ''))
            self.send_json(res, 200 if res.get('success') else 400)
            return

        if path in ('/api/devcircle/follow', '/api/studentverse/follow'):
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to follow developers"}, 401)
                return
            data = self.read_json_body() or {}
            target_uid = (data.get('target_user_id') or '').strip()
            res = studentverse_service.toggle_follow(user['id'], target_uid)
            self.send_json(res, 200 if res.get('success') else 400)
            return

        if path in ('/api/devcircle/polls', '/api/studentverse/polls'):
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to create a poll"}, 401)
                return
            data = self.read_json_body() or {}
            res = studentverse_service.create_poll(user, data)
            self.send_json(res, 200 if res.get('success') else 400)
            return

        m_sv_vote = re.match(r'^/api/(?:devcircle|studentverse)/polls/([a-zA-Z0-9_\-]+)/vote$', path)
        if m_sv_vote:
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to vote"}, 401)
                return
            data = self.read_json_body() or {}
            res = studentverse_service.vote_poll(user['id'], m_sv_vote.group(1), data.get('option_index', -1))
            self.send_json(res, 200 if res.get('success') else 400)
            return

        m_sv_join = re.match(r'^/api/(?:devcircle|studentverse)/challenges/([a-zA-Z0-9_\-]+)/join$', path)
        if m_sv_join:
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to join challenges"}, 401)
                return
            data = self.read_json_body() or {}
            res = studentverse_service.join_challenge(user['id'], m_sv_join.group(1), data.get('note', ''))
            self.send_json(res, 200 if res.get('success') else 400)
            return

        # 27. User / Admin: Gallery Image Upload (with crop support)
        if path in ('/api/gallery/upload', '/api/upload'):
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Login required to upload media"}, 401)
                return
            self.handle_gallery_upload(user)
            return
        # 28. Public: Verify & Fetch Certificate
        if path == '/api/certificates/verify':
            self.handle_certificate_verify()
            return

        # 29. Public: Report Issue on Certificate
        if path == '/api/certificates/report-issue':
            self.handle_certificate_report_issue()
            return

        # 29b. Notifications: Mark as Read
        if path == '/api/notifications/mark-read':
            user = self.get_current_user()
            body = self.read_json_body()
            user_id = user['id'] if user else 'guest'
            notification_ids = body.get('notification_ids')
            db.mark_notifications_read(user_id, notification_ids)
            self.send_json({"success": True})
            return

        # 29c. Notifications: Admin Push Broadcast
        if path == '/api/admin/notifications/push':
            user, ok = self.require_admin()
            if not ok:
                return
            body = self.read_json_body()
            title = body.get('title', '').strip()
            message = body.get('message', '').strip()
            link_url = body.get('link_url', '#').strip()
            n_type = body.get('type', 'announcement').strip()
            send_email = bool(body.get('send_email', False))
            if not title or not message:
                self.send_json({"error": "Title and message are required"}, 400)
                return
            nid = db.create_notification(title, message, link_url, n_type=n_type, user_id=None)
            email_info = {"queued": 0, "provider": "skipped"}
            if send_email:
                try:
                    import email_service
                    all_m = db.get_all_members(limit=1000, offset=0)
                    emails = [m.get('email') for m in all_m.get('members', []) if m.get('email')]
                    email_info = email_service.send_broadcast_email(emails, title, message, link_url)
                except Exception as e:
                    print(f"[ADMIN BROADCAST EMAIL] Error: {e}")
                    email_info = {"queued": 0, "provider": "error", "warning": str(e)}
            self.send_json({
                "success": True,
                "notification_id": nid,
                "email": email_info,
                "message": "Notification broadcast dispatched successfully!" + (f" Email queued for {email_info.get('queued', 0)} members." if send_email else "")
            })
            return

        # 29d. Notifications: Admin Delete Notification
        if path.startswith('/api/admin/notifications/delete/'):
            user, ok = self.require_admin()
            if not ok:
                return
            nid = path[len('/api/admin/notifications/delete/'):].strip()
            deleted = db.delete_notification(nid)
            self.send_json({"success": deleted})
            return

        # 30. Admin: Upload Certificate Template (Image with Magic Bytes & Crop)
        if path == '/api/admin/certificates/upload-template':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_certificate_template_upload()
            return

        # 31. Admin: Create/Save Certificate Competition
        if path == '/api/admin/certificates':
            user, ok = self.require_admin()
            if not ok:
                return
            self.handle_certificate_save(user)
            return

        # 32. Admin: Upload Participant Roster (Excel / CSV)
        if path.startswith('/api/admin/certificates/') and path.endswith('/upload-roster'):
            user, ok = self.require_admin()
            if not ok:
                return
            comp_id = path[len('/api/admin/certificates/'):-len('/upload-roster')]
            self.handle_certificate_roster_upload(comp_id)
            return

        # 33. Refer Rank User Endpoints
        if path == '/api/refer-rank/join':
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Please sign in first to get your UID and join Refer Rank."}, 401)
                return
            body = self.read_json_body()
            try:
                res = refer_rank_service.enroll_user_in_event(
                    user,
                    body.get('event_id') or body.get('event') or '',
                    body.get('user_unstop_link') or body.get('unstop_link') or ''
                )
                self.send_json({"success": True, **res})
            except ValueError as ve:
                self.send_json({"success": False, "error": str(ve)}, 400)
            return

        if path == '/api/refer-rank/confirm-referral':
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Please sign in first to verify your registration."}, 401)
                return
            body = self.read_json_body()
            try:
                res = refer_rank_service.confirm_verified_referral(
                    user,
                    body.get('event_id') or body.get('event') or '',
                    body.get('referrer_uid') or body.get('ref') or '',
                    body.get('referred_unstop_link') or body.get('unstop_link') or ''
                )
                self.send_json(res)
            except ValueError as ve:
                self.send_json({"success": False, "error": str(ve)}, 400)
            return

        # 34. Refer Rank Admin Endpoints
        if path == '/api/admin/refer-rank/events':
            user, ok = self.require_admin()
            if not ok:
                return
            body = self.read_json_body()
            try:
                res = refer_rank_service.admin_upsert_event(body)
                self.send_json({"success": True, **res})
            except ValueError as ve:
                self.send_json({"success": False, "error": str(ve)}, 400)
            return

        if path == '/api/admin/refer-rank/participants/upsert':
            user, ok = self.require_admin()
            if not ok:
                return
            body = self.read_json_body()
            try:
                res = refer_rank_service.admin_upsert_participant(body)
                self.send_json({"success": True, **res})
            except ValueError as ve:
                self.send_json({"success": False, "error": str(ve)}, 400)
            return

        if path == '/api/admin/refer-rank/participants/move':
            user, ok = self.require_admin()
            if not ok:
                return
            body = self.read_json_body()
            try:
                res = refer_rank_service.admin_move_participant_rank(
                    body.get('event_id') or body.get('event') or '',
                    body.get('participant_id') or body.get('id') or '',
                    body.get('direction') or ''
                )
                self.send_json(res)
            except Exception as ve:
                self.send_json({"success": False, "error": str(ve)}, 400)
            return

        if path == '/api/admin/refer-rank/participants/reset-ranks':
            user, ok = self.require_admin()
            if not ok:
                return
            body = self.read_json_body()
            try:
                res = refer_rank_service.admin_reset_all_rank_overrides(
                    body.get('event_id') or body.get('event') or ''
                )
                self.send_json(res)
            except Exception as ve:
                self.send_json({"success": False, "error": str(ve)}, 400)
            return

        if path == '/api/admin/refer-rank/sync':
            user, ok = self.require_admin()
            if not ok:
                return
            body = self.read_json_body()
            res = refer_rank_service.sync_event_from_sheet_or_csv(
                body.get('event_id') or body.get('event') or '',
                csv_text=body.get('csv_text'),
                rows_list=body.get('rows'),
                file_base64=body.get('file_base64'),
                filename=body.get('filename') or '',
                reconcile_strict=bool(body.get('reconcile_strict', False)),
                counts_map=body.get('counts') if isinstance(body.get('counts'), dict) else None,
            )
            self.send_json(res, 200 if res.get("success") else 400)
            return

        if path == '/api/refer-rank/webhook':
            secret_expected = (os.environ.get('REFER_RANK_WEBHOOK_SECRET') or os.environ.get('JWT_SECRET') or '').strip()
            auth_hdr = (self.headers.get('X-Webhook-Secret') or '').strip()
            sig_hdr = (self.headers.get('X-Webhook-Signature') or '').strip()
            body = self.read_json_body()
            body_sec = (body.get('secret') or '').strip()
            is_admin_user = False
            u = self.get_current_user()
            if u and u.get('role') == 'admin':
                is_admin_user = True
            valid_secret = bool(secret_expected and (
                hmac.compare_digest(auth_hdr, secret_expected)
                or hmac.compare_digest(body_sec, secret_expected)
                or security_utils.verify_webhook_hmac(self._raw_body_cache or b'', sig_hdr, secret_expected)
            ))
            if not is_admin_user and not valid_secret:
                self.send_json({"error": "Unauthorized webhook secret"}, 401)
                return
            res = refer_rank_service.sync_event_from_sheet_or_csv(
                body.get('event_id') or body.get('event') or '',
                csv_text=body.get('csv_text'),
                rows_list=body.get('rows'),
                reconcile_strict=bool(body.get('reconcile_strict', False)),
                counts_map=body.get('counts') if isinstance(body.get('counts'), dict) else None,
            )
            self.send_json(res, 200 if res.get("success") else 400)
            return

        self.send_json({"error": "Not Found"}, 404)

    def do_PUT(self):
        if not security_utils.verify_csrf_origin(self.headers):
            self.send_json({"success": False, "error": "Untrusted request origin (CSRF blocked)."}, 403)
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        # Admin: Update Certificate Competition
        match_cert = re.match(r'^/api/admin/certificates/([a-zA-Z0-9_\-]+)$', path)
        if match_cert:
            user, ok = self.require_admin()
            if not ok:
                return
            comp_id = match_cert.group(1)
            self.handle_certificate_update(comp_id, user)
            return

        # User: Update Profile Details, Streak & Avatar
        if path == '/api/user/profile':
            self.handle_update_user_profile()
            return

        # Admin: Edit Event
        match_event = re.match(r'^/api/admin/events/([a-zA-Z0-9_\-]+)$', path)
        if match_event:
            user, ok = self.require_admin()
            if not ok:
                return
            event_id = match_event.group(1)
            self.handle_update_event(event_id, user)
            return

        # Admin: Edit Course
        match_course = re.match(r'^/api/admin/courses/([a-zA-Z0-9_\-]+)$', path)
        if match_course:
            user, ok = self.require_admin()
            if not ok:
                return
            course_id = match_course.group(1)
            self.handle_update_course(course_id)
            return

        # Admin: Edit Gallery Poster
        match_poster = re.match(r'^/api/admin/gallery/posters/([a-zA-Z0-9_\-]+)$', path)
        if match_poster:
            user, ok = self.require_admin()
            if not ok:
                return
            poster_id = match_poster.group(1)
            self.handle_gallery_posters_update(poster_id)
            return

        # Admin: Edit Previous Event
        match_pe = re.match(r'^/api/admin/gallery/previous-events/([a-zA-Z0-9_\-]+)$', path)
        if match_pe:
            user, ok = self.require_admin()
            if not ok:
                return
            event_id = match_pe.group(1)
            self.handle_previous_events_update(event_id)
            return

        # User / Admin: Edit Community Project
        match_cp = re.match(r'^/api/community/projects/([a-zA-Z0-9_\-]+)$', path)
        if match_cp:
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Unauthorized"}, 401)
                return
            proj_id = match_cp.group(1)
            self.handle_community_project_update(proj_id, user)
            return

        self.send_json({"error": "Not Found"}, 404)


    def do_DELETE(self):
        if not security_utils.verify_csrf_origin(self.headers):
            self.send_json({"success": False, "error": "Untrusted request origin (CSRF blocked)."}, 403)
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        # User: Self-Service Account Deletion
        if path == '/api/user/account':
            self.handle_delete_user_account()
            return

        # Admin: Delete Notification
        match_notif = re.match(r'^/api/admin/notifications/([a-zA-Z0-9_\-]+)$', path)
        if match_notif:
            user, ok = self.require_admin()
            if not ok:
                return
            nid = match_notif.group(1)
            deleted = db.delete_notification(nid)
            self.send_json({"success": deleted})
            return

        # Admin: Delete Certificate Competition
        match_cert = re.match(r'^/api/admin/certificates/([a-zA-Z0-9_\-]+)$', path)
        if match_cert:
            user, ok = self.require_admin()
            if not ok:
                return
            comp_id = match_cert.group(1)
            certificate_service.delete_competition(comp_id)
            self.send_json({"success": True})
            return

        # Admin: Delete Refer Rank Event
        match_rr_evt = re.match(r'^/api/admin/refer-rank/events/([a-zA-Z0-9_\-]+)$', path)
        if match_rr_evt:
            user, ok = self.require_admin()
            if not ok:
                return
            deleted = refer_rank_service.admin_delete_event(match_rr_evt.group(1))
            self.send_json({"success": deleted})
            return

        # Admin: Delete Refer Rank Participant
        match_rr_part = re.match(r'^/api/admin/refer-rank/participants/([a-zA-Z0-9_\-]+)$', path)
        if match_rr_part:
            user, ok = self.require_admin()
            if not ok:
                return
            deleted = refer_rank_service.admin_delete_participant(match_rr_part.group(1))
            self.send_json({"success": deleted})
            return

        # Admin: Delete Event
        match_event = re.match(r'^/api/admin/events/([a-zA-Z0-9_\-]+)$', path)
        if match_event:
            user, ok = self.require_admin()
            if not ok:
                return
            event_id = match_event.group(1)
            self.handle_delete_event(event_id)
            return

        # Admin: Delete Course
        match_course = re.match(r'^/api/admin/courses/([a-zA-Z0-9_\-]+)$', path)
        if match_course:
            user, ok = self.require_admin()
            if not ok:
                return
            course_id = match_course.group(1)
            self.handle_delete_course(course_id)
            return

        # Admin: Delete Campus University
        match_uni = re.match(r'^/api/admin/campus/universities/([a-zA-Z0-9_\-]+)$', path)
        if match_uni:
            user, ok = self.require_admin()
            if not ok:
                return
            uni_id = match_uni.group(1)
            campus_service.delete_university(uni_id)
            self.send_json({"success": True})
            return

        # Admin: Delete Campus Paper
        match_paper = re.match(r'^/api/admin/campus/papers/([a-zA-Z0-9_\-]+)$', path)
        if match_paper:
            user, ok = self.require_admin()
            if not ok:
                return
            paper_id = match_paper.group(1)
            campus_service.delete_paper(paper_id)
            self.send_json({"success": True})
            return

        # Admin: Delete Gallery Poster
        match_poster_del = re.match(r'^/api/admin/gallery/posters/([a-zA-Z0-9_\-]+)$', path)
        if match_poster_del:
            user, ok = self.require_admin()
            if not ok:
                return
            poster_id = match_poster_del.group(1)
            gallery_service.delete_poster(poster_id)
            self.send_json({"success": True})
            return

        # Member (owner) or Admin: Delete DevCircle Post
        match_dc_user_post_del = re.match(r'^/api/(?:devcircle|studentverse)/posts/([a-zA-Z0-9_\-]+)$', path)
        if match_dc_user_post_del:
            user = self.get_current_user()
            if not user:
                self.send_json({"success": False, "error": "Login required."}, 401)
                return
            res = studentverse_service.delete_post(
                match_dc_user_post_del.group(1),
                user_id=user.get('id'),
                is_admin=(str(user.get('role') or '').lower() == 'admin'),
            )
            self.send_json(res, 200 if res.get('success') else int(res.get('status') or 400))
            return

        # Member (owner) or Admin: Delete DevCircle Poll
        match_dc_user_poll_del = re.match(r'^/api/(?:devcircle|studentverse)/polls/([a-zA-Z0-9_\-]+)$', path)
        if match_dc_user_poll_del:
            user = self.get_current_user()
            if not user:
                self.send_json({"success": False, "error": "Login required."}, 401)
                return
            res = studentverse_service.delete_poll(
                match_dc_user_poll_del.group(1),
                user_id=user.get('id'),
                is_admin=(str(user.get('role') or '').lower() == 'admin'),
            )
            self.send_json(res, 200 if res.get('success') else int(res.get('status') or 400))
            return

        # Admin: Delete DevCircle Post
        match_dc_post_del = re.match(r'^/api/admin/devcircle/posts/([a-zA-Z0-9_\-]+)$', path)
        if match_dc_post_del:
            user, ok = self.require_admin()
            if not ok:
                return
            res = studentverse_service.delete_post(match_dc_post_del.group(1), user_id=user.get('id'), is_admin=True)
            self.send_json(res, 200 if res.get('success') else int(res.get('status') or 400))
            return

        # Admin: Delete DevCircle Poll
        match_dc_poll_del = re.match(r'^/api/admin/devcircle/polls/([a-zA-Z0-9_\-]+)$', path)
        if match_dc_poll_del:
            user, ok = self.require_admin()
            if not ok:
                return
            res = studentverse_service.delete_poll(match_dc_poll_del.group(1), user_id=user.get('id'), is_admin=True)
            self.send_json(res, 200 if res.get('success') else int(res.get('status') or 400))
            return

        # Admin: Delete Previous Event
        match_pe_del = re.match(r'^/api/admin/gallery/previous-events/([a-zA-Z0-9_\-]+)$', path)
        if match_pe_del:
            user, ok = self.require_admin()
            if not ok:
                return
            event_id = match_pe_del.group(1)
            gallery_service.delete_previous_event(event_id)
            self.send_json({"success": True})
            return

        # User / Admin: Delete Community Project
        match_cp_del = re.match(r'^/api/community/projects/([a-zA-Z0-9_\-]+)$', path)
        if match_cp_del:
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Unauthorized"}, 401)
                return
            proj_id = match_cp_del.group(1)
            self.handle_community_project_delete(proj_id, user)
            return

        # User / Admin: Delete Community Comment
        match_comm_del = re.match(r'^/api/community/comments/([a-zA-Z0-9_\-]+)$', path)
        if match_comm_del:
            user = self.get_current_user()
            if not user:
                self.send_json({"error": "Unauthorized"}, 401)
                return
            comm_id = match_comm_del.group(1)
            self.handle_community_project_comment_delete(comm_id, user)
            return

        self.send_json({"error": "Not Found"}, 404)

    # ------------------ Endpoint Handlers ------------------

    def handle_send_otp(self):
        client_ip = self.get_client_ip()
        body = self.read_json_body()
        email = body.get('email', '').strip().lower()
        raw_purpose = body.get('purpose', 'Sign Up Verification')
        purpose = normalize_purpose(raw_purpose)

        # Rate limit per email (max 5 OTP requests per 5 minutes per email)
        if email and is_rate_limited(f"otp_email:{email}", limit=5, window_sec=300):
            self.send_json({"success": False, "error": "Too many OTP requests for this email. Please wait a few minutes before retrying."}, 429)
            return

        # High burst protection per IP (max 40 requests per minute per IP to accommodate campus / hackathon networks)
        if is_rate_limited(f"otp_ip:{client_ip}", limit=40, window_sec=60):
            self.send_json({"success": False, "error": "High volume of OTP requests from your network. Please wait a minute before retrying."}, 429)
            return

        if not email or '@' not in email:
            self.send_json({"success": False, "error": "A valid email address is required."}, 400)
            return

        # If for signup, ensure user does not already exist
        if 'sign' in purpose.lower():
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM users WHERE email = ?", (email,))
            if cursor.fetchone():
                conn.close()
                self.send_json({"success": False, "error": "An account with this email already exists. Please log in."}, 409)
                return
            conn.close()

        # If for password reset, ensure user exists
        if 'reset' in purpose.lower() or 'password' in purpose.lower():
            conn = get_connection()
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM users WHERE email = ?", (email,))
            user = cursor.fetchone()
            conn.close()
            if not user:
                self.send_json({"success": False, "error": "No account found with this email address. Please check your email or sign up."}, 404)
                return

        res = generate_and_store_otp(email, purpose=purpose)
        if not res.get("success", False) and res.get("smtp_error"):
            self.send_json({
                "success": False,
                "error": res.get("smtp_error")
            }, 400)
            return

        self.send_json({
            "success": True,
            "message": f"✓ 6-digit verification code dispatched to {email}",
            "email": email,
            "dev_otp": res.get("dev_otp")
        })

    def handle_verify_otp(self):
        client_ip = self.get_client_ip()
        if is_rate_limited(client_ip, limit=30, window_sec=60):
            self.send_json({"success": False, "error": "Too many verification attempts. Please wait a moment."}, 429)
            return

        body = self.read_json_body()
        email = body.get('email', '').strip().lower()
        otp = body.get('otp', '').strip()
        purpose = body.get('purpose', 'Sign Up Verification')

        if not email or not otp:
            self.send_json({"success": False, "error": "Email and 6-digit OTP code are required."}, 400)
            return

        if len(otp) != 6 or not otp.isdigit():
            self.send_json({"success": False, "error": "Please enter a valid 6-digit verification code."}, 400)
            return

        # Check if email is already registered
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE email = ?", (email,))
        if cursor.fetchone():
            conn.close()
            self.send_json({"success": False, "error": "An account with this email already exists. Please log in."}, 409)
            return
        conn.close()

        # Check OTP validity without consuming it
        if not check_otp_valid(email, otp, purpose=purpose):
            self.send_json({"success": False, "error": "Invalid or expired OTP code. Please check your email or click Resend."}, 400)
            return

        self.send_json({
            "success": True,
            "message": f"✓ Email verified successfully! Please complete your profile details.",
            "email": email
        }, 200)

    def handle_reset_password(self):
        client_ip = self.get_client_ip()
        if is_rate_limited(client_ip, limit=12, window_sec=60):
            self.send_json({"success": False, "error": "Too many password reset attempts. Please wait a minute."}, 429)
            return

        body = self.read_json_body()
        email = body.get('email', '').strip().lower()
        otp = body.get('otp', '').strip()
        new_password = body.get('password', '')
        confirm_password = body.get('confirm_password', '')

        if not email or '@' not in email:
            self.send_json({"success": False, "error": "A valid email address is required."}, 400)
            return

        if not otp:
            self.send_json({"success": False, "error": "6-digit OTP verification code is required."}, 400)
            return

        if not new_password:
            self.send_json({"success": False, "error": "New password is required."}, 400)
            return

        if len(new_password) < 6:
            self.send_json({"success": False, "error": "Password must be at least 6 characters."}, 400)
            return

        if confirm_password and new_password != confirm_password:
            self.send_json({"success": False, "error": "Passwords do not match."}, 400)
            return

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE email = ?", (email,))
        user = cursor.fetchone()
        conn.close()

        if not user:
            self.send_json({"success": False, "error": "No account found with this email address."}, 404)
            return

        # Verify OTP
        if not verify_otp(email, otp, purpose="Password Reset"):
            self.send_json({"success": False, "error": "Invalid or expired verification code. Please check your email or request a new code."}, 400)
            return

        ok = reset_user_password(email, new_password)
        if not ok:
            self.send_json({"success": False, "error": "Could not reset password. Please try again."}, 500)
            return

        self.send_json({
            "success": True,
            "message": "Password reset successfully! You can now log in with your new password."
        })

    def handle_register(self):
        client_ip = self.get_client_ip()
        if is_rate_limited(client_ip, limit=25, window_sec=60):
            self.send_json({"success": False, "error": "Too many registration attempts. Please wait a minute."}, 429)
            return

        body = self.read_json_body()
        email = body.get('email', '').strip().lower()
        password = body.get('password', '')
        otp = body.get('otp', '').strip()
        name = body.get('name') or body.get('full_name') or email.split('@')[0]

        if not email or not password:
            self.send_json({"success": False, "error": "Email and password are required."}, 400)
            return

        if len(password) < 6:
            self.send_json({"success": False, "error": "Password must be at least 6 characters."}, 400)
            return

        if not otp:
            self.send_json({"success": False, "error": "Email verification code (OTP) is required to sign up."}, 400)
            return

        # Verify OTP
        if not verify_otp(email, otp, purpose="Sign Up Verification"):
            self.send_json({"success": False, "error": "Invalid or expired verification code. Please check your email or request a new code."}, 400)
            return

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE email = ?", (email,))
        if cursor.fetchone():
            conn.close()
            self.send_json({"success": False, "error": "An account with this email already exists. Please log in."}, 409)
            return
        conn.close()

        # Regular signup is ALWAYS role='user' - member cannot be admin
        user_info = create_or_update_user(email, password, role='user', name=name)
        
        college = body.get('college_name')
        grad_year = body.get('grad_year')
        github = body.get('github_handle')
        leetcode = body.get('leetcode_handle')
        user_type = body.get('user_type', 'student')
        course = body.get('course')
        branch = body.get('branch')
        company_name = body.get('company_name')
        job_title = body.get('job_title')
        experience_years = body.get('experience_years')

        if user_type == 'working_professional':
            target_role = f"{job_title or 'Engineer'} @ {company_name or 'Tech'}" if (job_title or company_name) else "Working Professional"
        else:
            target_role = f"{course or 'B.Tech'} {branch or 'CSE'} | Student" if (course or branch) else "Engineering Student"

        profile_updates = {
            "user_type": user_type,
            "target_role": target_role
        }
        if college: profile_updates["college_name"] = str(college).strip()
        if grad_year: profile_updates["grad_year"] = str(grad_year).strip()
        if course: profile_updates["course"] = str(course).strip()
        if branch: profile_updates["branch"] = str(branch).strip()
        if company_name: profile_updates["company_name"] = str(company_name).strip()
        if job_title: profile_updates["job_title"] = str(job_title).strip()
        if experience_years: profile_updates["experience_years"] = str(experience_years).strip()
        if github: profile_updates["github_handle"] = str(github).strip()
        if leetcode: profile_updates["leetcode_handle"] = str(leetcode).strip()

        update_user_profile(user_info["id"], profile_updates)
        db.reset_owner_connect_notification_for_user(user_info["id"])
        refer_rank_service.ensure_user_enrolled_in_active_events(user_info)

        token = create_session(user_info["id"], user_info["role"], ip_address=client_ip)
        self.send_json({
            "success": True,
            "message": "Account created successfully!",
            "user": {
                "id": user_info["id"],
                "email": user_info["email"],
                "name": name,
                "role": user_info["role"]
            },
            "token": token,
            "redirect": "profile.html"
        }, 201, extra_headers={"Set-Cookie": self.build_session_cookie(token, 604800)})

    def handle_login(self):
        body = self.read_json_body()
        email = body.get('email', '').strip().lower()
        password = body.get('password', '')
        otp = body.get('otp', '').strip() or None
        client_ip = self.get_client_ip()

        if is_rate_limited(client_ip, limit=25, window_sec=60):
            self.send_json({"success": False, "error": "Too many login attempts. Please wait 1 minute before retrying."}, 429)
            return

        if not email or not password:
            self.send_json({"success": False, "error": "Email and password are required."}, 400)
            return

        user, err = authenticate(email, password, client_ip=client_ip, otp=otp)
        
        if err:
            if err.startswith("REQUIRES_ADMIN_OTP"):
                dev_otp = err.split(":", 1)[1] if ":" in err else None
                self.send_json({
                    "success": False,
                    "requires_otp": True,
                    "email": email,
                    "dev_otp": dev_otp,
                    "message": "Admin Security Check: 6-digit 2FA passcode sent to event@devengers.org"
                }, 200)
                return

            self.send_json({"success": False, "error": err or "Invalid credentials."}, 401)
            return

        db.reset_owner_connect_notification_for_user(user["id"])
        threading.Thread(target=refer_rank_service.ensure_user_enrolled_in_active_events, args=(user,), daemon=True).start()
        token = create_session(user["id"], user["role"], ip_address=client_ip)
        redirect_url = ADMIN_PORTAL_HOME if user["role"] == "admin" else "profile.html"
        self.send_json({
            "success": True,
            "user": user,
            "token": token,
            "redirect": redirect_url
        }, 200, extra_headers={"Set-Cookie": self.build_session_cookie(token, 604800)})

    def handle_firebase_auth(self):
        client_ip = self.get_client_ip()
        if is_rate_limited(client_ip, limit=30, window_sec=60):
            self.send_json({"success": False, "error": "Too many authentication attempts. Please wait a minute."}, 429)
            return

        body = self.read_json_body()
        id_token = (body.get('idToken') or body.get('id_token') or '').strip()
        provider = (body.get('provider') or 'firebase').strip().lower()
        github_handle_hint = (body.get('github_handle') or '').strip()
        otp = (body.get('otp') or '').strip() or None

        if not id_token:
            self.send_json({"success": False, "error": "Firebase ID token is required."}, 400)
            return

        fb_info, verify_err = verify_firebase_id_token(id_token)
        if verify_err or not fb_info:
            self.send_json({"success": False, "error": verify_err or "Invalid Firebase authentication token."}, 401)
            return

        email = fb_info.get("email", "").strip().lower()
        if not email or '@' not in email:
            self.send_json({
                "success": False,
                "error": "No email address was shared by your sign-in provider. Please allow email access (or make your primary GitHub email available) or sign up using Email OTP."
            }, 400)
            return

        res, err = authenticate_or_create_oauth_user(
            email=email,
            name=fb_info.get("name"),
            picture=fb_info.get("picture"),
            provider=fb_info.get("provider") or provider,
            provider_uid=fb_info.get("uid"),
            github_handle=fb_info.get("github_handle") or github_handle_hint,
            otp=otp
        )

        if err:
            self.send_json({"success": False, "error": err}, 401 if otp else 400)
            return

        if isinstance(res, dict) and res.get("requires_otp"):
            self.send_json({
                "success": False,
                "requires_otp": True,
                "email": email,
                "dev_otp": res.get("dev_otp", ""),
                "message": res.get("message", "Admin 2FA Security: 6-digit passcode sent to event@devengers.org")
            }, 200)
            return

        user = res
        db.reset_owner_connect_notification_for_user(user["id"])
        threading.Thread(target=refer_rank_service.ensure_user_enrolled_in_active_events, args=(user,), daemon=True).start()
        token = create_session(user["id"], user["role"], ip_address=client_ip)
        redirect_url = ADMIN_PORTAL_HOME if user["role"] == "admin" else "profile.html"

        self.send_json({
            "success": True,
            "user": user,
            "token": token,
            "redirect": redirect_url
        }, 200, extra_headers={"Set-Cookie": self.build_session_cookie(token, 604800)})

    def handle_google_auth(self):
        client_ip = self.get_client_ip()
        if is_rate_limited(client_ip, limit=30, window_sec=60):
            self.send_json({"success": False, "error": "Too many authentication attempts. Please wait a minute."}, 429)
            return

        body = self.read_json_body()
        credential = (body.get('credential') or '').strip()
        if not credential:
            self.send_json({"success": False, "error": "A verified Google ID token credential is required."}, 401)
            return

        tokeninfo_url = f"https://oauth2.googleapis.com/tokeninfo?id_token={urllib.parse.quote(credential)}"
        try:
            req = urllib.request.Request(tokeninfo_url, headers={"Accept": "application/json"}, method="GET")
            with urllib.request.urlopen(req, timeout=10) as resp:
                token_data = json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError:
            self.send_json({"success": False, "error": "Invalid or expired Google ID token."}, 401)
            return
        except Exception as e:
            print(f"[GOOGLE AUTH] Token verification request failed: {e}")
            self.send_json({"success": False, "error": "Could not verify Google token. Please try again."}, 401)
            return

        expected_client_id = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
        if expected_client_id and token_data.get("aud") != expected_client_id:
            self.send_json({"success": False, "error": "Google token audience mismatch."}, 401)
            return

        email_verified = str(token_data.get("email_verified", "")).lower() == "true"
        if not email_verified:
            self.send_json({"success": False, "error": "Google account email is not verified."}, 401)
            return

        email = (token_data.get('email') or '').strip().lower()
        name = token_data.get('name')
        picture = token_data.get('picture')
        google_id = token_data.get('sub')

        if not email or '@' not in email:
            self.send_json({"success": False, "error": "A valid Google account email is required."}, 401)
            return

        res, err = authenticate_or_create_google_user(email, name=name, picture=picture, google_id=google_id)

        if err:
            self.send_json({"success": False, "error": err}, 400)
            return

        if isinstance(res, dict) and res.get("requires_otp"):
            self.send_json({
                "success": False,
                "requires_otp": True,
                "email": email,
                "message": res.get("message", "Admin 2FA Security: 6-digit passcode sent to event@devengers.org")
            }, 200)
            return

        user = res
        db.reset_owner_connect_notification_for_user(user["id"])
        threading.Thread(target=refer_rank_service.ensure_user_enrolled_in_active_events, args=(user,), daemon=True).start()
        token = create_session(user["id"], user["role"], ip_address=client_ip)
        redirect_url = ADMIN_PORTAL_HOME if user["role"] == "admin" else "profile.html"

        self.send_json({
            "success": True,
            "user": user,
            "token": token,
            "redirect": redirect_url
        }, 200, extra_headers={"Set-Cookie": self.build_session_cookie(token, 604800)})

    def handle_delete_user_account(self):
        user = self.get_current_user()
        if not user:
            self.send_json({"success": False, "error": "Unauthorized"}, 401)
            return
        if user.get("role") == "admin":
            self.send_json({"success": False, "error": "Administrator account cannot be self-deleted here."}, 403)
            return

        body = self.read_json_body()
        confirm_text = (body.get("confirm") or "").strip().upper()
        password = (body.get("password") or "")
        if confirm_text != "DELETE" and not password:
            self.send_json({"success": False, "error": "Please type DELETE (or enter password) to confirm account erasure."}, 400)
            return

        if password:
            from auth import verify_password
            conn = get_connection()
            row = conn.execute("SELECT password_hash, salt FROM users WHERE id = ?", (user["id"],)).fetchone()
            conn.close()
            if row and row["password_hash"] and row["salt"] and not row["password_hash"].startswith("oauth"):
                if not verify_password(password, row["password_hash"], row["salt"]):
                    self.send_json({"success": False, "error": "Incorrect password."}, 403)
                    return

        deleted = db.delete_user_account(user["id"])
        if not deleted:
            self.send_json({"success": False, "error": "Account not found."}, 404)
            return
        self.send_json(
            {"success": True, "message": "Your account and personal data have been permanently deleted."},
            200,
            extra_headers={"Set-Cookie": self.build_session_cookie("", 0)}
        )

    def handle_logout(self):
        tok = self._extract_cookie_token(self.headers.get('Cookie'))
        if tok:
            delete_session(tok)
        self.send_json({"success": True}, 200, extra_headers={"Set-Cookie": self.build_session_cookie("", 0)})

    def _is_valid_destination_url(self, url_str):
        val = (url_str or '').strip()
        if not val or ' ' in val or not is_safe_url(val):
            return False
        lower = val.lower()
        if any(bad in lower for bad in ('mailto:', 'javascript:', 'localhost', '127.0.0.1', 'example.com')):
            return False
        parsed = urllib.parse.urlparse(val)
        return bool(parsed.netloc and '.' in parsed.netloc)

    def _resolve_valid_asset_or_url(self, media_val, category, organizer, source):
        val = (media_val or '').strip()
        is_job = category in ('Jobs', 'Internships')
        default_asset = 'Assets/company-default-logo.svg' if is_job else ('Assets/unstop-logo.webp' if 'unstop' in (source or '').lower() else 'Assets/devengers-logo.png')
        if not val:
            return default_asset
        if 'devengers' in val.lower() and (source or '').startswith('auto-sync'):
            from job_sync_service import get_best_logo_for_company
            return get_best_logo_for_company(organizer, None)
        if val.startswith('http://') or val.startswith('https://'):
            return val
        clean_rel = val.lstrip('/')
        if os.path.exists(os.path.join(DIRECTORY, clean_rel)):
            return clean_rel
        return default_asset

    def _validate_event_live_gate(self, row, now_utc):
        """
        Pre-live integrity & quality validator for EVERY published event across Hackathons, Quizzes, Jobs, and Internships.
        Returns (is_live_ready, issues_list, fixes_dict, target_status).
        """
        issues = []
        fixes = {}
        target_status = row.get('status') or 'Published'
        cat = (row.get('category') or '').strip()
        src = (row.get('source') or 'manual').strip()
        title = (row.get('title') or '').strip()
        org = (row.get('organizer') or '').strip()
        short_desc = (row.get('short_description') or '').strip()
        dest_url = (row.get('destination_url') or '').strip()
        reg_fee = float(row.get('reg_fee') or 0.0)
        reg_deadline = (row.get('reg_deadline') or '').strip()

        if cat not in ALLOWED_CATEGORIES:
            issues.append(f"Invalid category '{cat}'")
            target_status = 'Unpublished'

        if len(title) < 3 or re.search(r'\b(test\s*event|dummy|lorem\s*ipsum|asdf+|untitled\s*event)\b', title, re.IGNORECASE):
            issues.append("Low-quality or invalid title")
            target_status = 'Unpublished'

        if len(org) < 2 or org.lower() in ('unknown', 'n/a', 'na', 'none', 'test', 'dummy'):
            issues.append("Missing or invalid organizer")
            target_status = 'Unpublished'

        if len(short_desc) < 5:
            issues.append("Missing short description")
            target_status = 'Unpublished'

        if not self._is_valid_destination_url(dest_url):
            issues.append("Invalid or unsafe registration URL")
            target_status = 'Unpublished'

        # Deadline check
        if reg_deadline:
            try:
                dl_dt = datetime.fromisoformat(reg_deadline.replace('Z', '+00:00'))
                if dl_dt.tzinfo is None:
                    dl_dt = dl_dt.replace(tzinfo=timezone.utc)
                if dl_dt < now_utc:
                    issues.append("Registration deadline has expired")
                    target_status = 'Archived'
            except Exception:
                issues.append("Malformed registration deadline")
                target_status = 'Unpublished'
        else:
            issues.append("Missing registration deadline")
            target_status = 'Unpublished'

        # Reject third-party / college copycat events claiming 'Devengers' in title when organizer is not Devengers
        if 'devengers' in title.lower() or 'devengers' in dest_url.lower():
            org_low = org.lower().strip()
            allowed_dev_orgs = ('devengers', 'devengers community', 'devengers club', 'devengers tech community & mlh')
            if org_low not in allowed_dev_orgs:
                issues.append("Third-party duplicate title rejected (organizer is not Devengers)")
                target_status = 'Unpublished'

        # Exclude paid Hackathons & Quizzes from live page
        if cat in ('Hackathons', 'Quizzes') and reg_fee > 0:
            issues.append("Paid Hackathon/Quiz is excluded from live listings")
            target_status = 'Unpublished'

        # Auto-heal missing or broken logo/thumbnail paths
        curr_thumb = (row.get('thumbnail') or '').strip()
        curr_logo = (row.get('org_logo') or '').strip()
        fixed_thumb = self._resolve_valid_asset_or_url(curr_thumb, cat, org, src)
        fixed_logo = self._resolve_valid_asset_or_url(curr_logo or fixed_thumb, cat, org, src)
        if fixed_thumb != curr_thumb:
            fixes['thumbnail'] = fixed_thumb
        if fixed_logo != curr_logo:
            fixes['org_logo'] = fixed_logo

        is_ok = (len(issues) == 0)
        return is_ok, issues, fixes, target_status

    def _event_engagement_score(self, evt, now_utc):
        """Ranks latest, free, high-prize, and major-organizer events at the top."""
        score = 0.0
        if float(evt.get('reg_fee') or 0) <= 0:
            score += 40.0

        prize_amt = float(evt.get('prize_amount') or 0)
        currency = str(evt.get('prize_currency') or 'INR').upper()
        prize_inr = prize_amt * 84.0 if currency == 'USD' else prize_amt
        if prize_inr >= 100000:
            score += 40.0
        elif prize_inr >= 25000:
            score += 25.0
        elif prize_inr > 0 or evt.get('prize_description'):
            score += 12.0

        org_text = f"{evt.get('organizer') or ''} {evt.get('title') or ''} {evt.get('tags') or ''}".lower()
        major_brands = (
            'google', 'microsoft', 'amazon', 'aws', 'atlassian', 'mlh', 'major league hacking',
            'devfolio', 'devpost', 'github', 'meta', 'nasa', 'unstop', 'devengers', 'apple',
            'nvidia', 'adobe', 'intel', 'oracle', 'salesforce', 'flipkart', 'razorpay', 'iit', 'nit', 'iiit'
        )
        if any(b in org_text for b in major_brands):
            score += 25.0

        created_str = evt.get('created_at') or ''
        if created_str:
            try:
                c_dt = datetime.fromisoformat(created_str.replace('Z', '+00:00'))
                if c_dt.tzinfo is None:
                    c_dt = c_dt.replace(tzinfo=timezone.utc)
                age_days = max(0.0, (now_utc - c_dt).total_seconds() / 86400.0)
                score += max(0.0, 30.0 - age_days * 1.5)
            except Exception:
                pass
        return score

    def handle_public_events(self, query):
        category = query.get('category', [''])[0].strip()
        if category.lower() in ('extra', 'quiz / extra', 'quiz/extra', 'quiz & extra'):
            category = 'Quizzes'
        search = query.get('search', [''])[0].strip()
        job_type = query.get('job_type', [''])[0].strip()
        experience_level = query.get('experience_level', [''])[0].strip()
        location = query.get('location', [''])[0].strip()

        conn = get_connection()
        cursor = conn.cursor()

        sql = """
            SELECT * FROM events
            WHERE status = 'Published'
        """
        params = []

        # Strictly exclude ALL events whose registration deadline has passed
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()
        sql += " AND (reg_deadline IS NULL OR reg_deadline = '' OR reg_deadline >= ?)"
        params.append(now_iso)

        if category and category.lower() not in ('all', 'all events', ''):
            sql += " AND category = ?"
            params.append(category)

        if job_type:
            sql += " AND job_type LIKE ?"
            params.append(f"%{job_type}%")

        if experience_level:
            sql += " AND experience_level LIKE ?"
            params.append(f"%{experience_level}%")

        if location:
            sql += " AND location LIKE ?"
            params.append(f"%{location}%")

        if search:
            sql += " AND (title LIKE ? OR short_description LIKE ? OR organizer LIKE ? OR location LIKE ? OR tags LIKE ?)"
            term = f"%{search}%"
            params.extend([term, term, term, term, term])

        sql += " ORDER BY created_at DESC, reg_deadline ASC"

        cursor.execute(sql, params)
        rows = cursor.fetchall()
        raw_events = [dict(r) for r in rows]
        conn.close()

        # Pre-live safety gate: never serve events with broken links, missing metadata, or paid synced Hackathons/Quizzes
        events = []
        for e in raw_events:
            ok_live, _issues, fixes, _tstat = self._validate_event_live_gate(e, now_utc)
            if ok_live:
                if fixes:
                    e.update(fixes)
                events.append(e)

        # Rank best free + big prize + latest events at the top
        events.sort(
            key=lambda e: (
                -self._event_engagement_score(e, now_utc),
                -(datetime.fromisoformat(e['created_at'].replace('Z', '+00:00')).timestamp() if e.get('created_at') else 0),
                e.get('reg_deadline') or '9999'
            )
        )

        # Strip heavy/internal fields unused by list cards (cuts /api/events by ~986 KB raw)
        _LIST_OMIT_FIELDS = ('full_description', 'created_by', 'updated_at')
        slim_events = [
            {k: v for k, v in e.items() if k not in _LIST_OMIT_FIELDS}
            for e in events
        ]

        paged_events, pag_meta = self.paginate_items(slim_events, getattr(self, '_last_query', {}) or {})
        resp = {
            "success": True,
            "count": len(slim_events),
            "events": paged_events
        }
        if pag_meta:
            resp["pagination"] = pag_meta
        self.send_json(resp)

    def _fetch_single_public_event_and_related(self, event_id: str):
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM events WHERE id = ? AND status = 'Published' LIMIT 1", (event_id,))
        row = cursor.fetchone()
        if not row:
            conn.close()
            return None, []
        evt = dict(row)
        evt.pop('created_by', None)
        cat = evt.get('category') or ''
        now_iso = datetime.now(timezone.utc).isoformat()
        related = []
        try:
            cursor.execute("""
                SELECT id, title, organizer, org_logo, thumbnail, category, location,
                       reg_deadline, reg_fee, prize_description, experience_level
                FROM events
                WHERE status = 'Published' AND id != ? AND category = ?
                  AND (reg_deadline IS NULL OR reg_deadline = '' OR reg_deadline >= ?)
                ORDER BY created_at DESC
                LIMIT 6
            """, (event_id, cat, now_iso))
            related = [dict(r) for r in cursor.fetchall()]
        except Exception as rel_err:
            _LOGGER.warning("Related events query failed for %s: %s", event_id, rel_err)
        conn.close()
        return evt, related

    def handle_public_single_event(self, event_id: str):
        evt, related = self._fetch_single_public_event_and_related(event_id)
        if not evt:
            self.send_json({"success": False, "error": "Opportunity not found"}, 404)
            return
        self.send_json(
            {"success": True, "event": evt, "related": related},
            extra_headers={'Cache-Control': 'public, max-age=60, s-maxage=180, stale-while-revalidate=300', 'Vary': 'Accept-Encoding'}
        )

    def handle_opportunity_page_with_og(self, event_id: str):
        import html as _html
        _here = os.path.dirname(os.path.abspath(__file__))
        tpl_candidates = [
            os.path.abspath(os.path.join(_here, '..', 'okay-dev-vanilla', 'opportunity.html')),
            os.path.abspath(os.path.join(DIRECTORY, 'opportunity.html')),
            os.path.abspath(os.path.join(_here, 'opportunity.html')),
        ]
        tpl_path = next((p for p in tpl_candidates if os.path.exists(p)), '')
        if not tpl_path:
            self.send_json({"error": "Opportunity template unavailable"}, 500)
            return
        try:
            with open(tpl_path, 'r', encoding='utf-8') as f:
                page_html = f.read()
        except Exception:
            self.send_json({"error": "Opportunity template unavailable"}, 500)
            return

        evt, related = self._fetch_single_public_event_and_related(event_id)
        if evt:
            title_raw = (evt.get('title') or 'Devengers Opportunity').strip()
            org_raw = (evt.get('organizer') or 'Devengers').strip()
            cat_raw = (evt.get('category') or 'Opportunity').strip()
            desc_raw = (evt.get('short_description') or evt.get('prize_description') or f'Apply for {title_raw} organized by {org_raw} on Devengers.').strip()
            desc_clean = re.sub(r'<[^>]+>', ' ', desc_raw)
            desc_clean = re.sub(r'\s+', ' ', desc_clean).strip()[:200]

            # Prefer real opportunity poster/thumbnail, then company logo, then Devengers default
            thumb = (evt.get('thumbnail') or '').strip()
            logo = (evt.get('org_logo') or '').strip()
            og_img = 'https://www.devengers.org/og-image.jpg'
            for cand in (logo, thumb) if (logo and not thumb) else (thumb, logo):
                if cand.startswith('https://') or cand.startswith('http://'):
                    og_img = cand
                    break
                if cand.startswith('Assets/') or cand.startswith('/Assets/'):
                    og_img = 'https://www.devengers.org/' + cand.lstrip('/')
                    break

            page_url = f"https://www.devengers.org/o/{urllib.parse.quote(event_id)}"
            full_title = f"{title_raw} — {org_raw} | Devengers"

            esc_title = _html.escape(full_title, quote=True)
            esc_og_title = _html.escape(f"{title_raw} | {org_raw}", quote=True)
            esc_desc = _html.escape(desc_clean, quote=True)
            esc_img = _html.escape(og_img, quote=True)
            esc_url = _html.escape(page_url, quote=True)

            meta_block = (
                f'<title>{esc_title}</title>\n'
                f'    <meta name="description" content="{esc_desc}">\n'
                f'    <link rel="canonical" href="{esc_url}">\n'
                f'    <meta property="og:type" content="website">\n'
                f'    <meta property="og:site_name" content="Devengers">\n'
                f'    <meta property="og:title" content="{esc_og_title}">\n'
                f'    <meta property="og:description" content="{esc_desc}">\n'
                f'    <meta property="og:image" content="{esc_img}">\n'
                f'    <meta property="og:url" content="{esc_url}">\n'
                f'    <meta name="twitter:card" content="summary_large_image">\n'
                f'    <meta name="twitter:title" content="{esc_og_title}">\n'
                f'    <meta name="twitter:description" content="{esc_desc}">\n'
                f'    <meta name="twitter:image" content="{esc_img}">'
            )
            page_html = page_html.replace('<!-- __OG_META_PLACEHOLDER__ -->', meta_block, 1)

            boot_json = json.dumps({"event": evt, "related": related}).replace('</', '<\\/')
            boot_script = f'<script>window.__INITIAL_OPPORTUNITY__ = {boot_json};</script>'
            page_html = page_html.replace('<!-- __BOOT_DATA_PLACEHOLDER__ -->', boot_script, 1)
        else:
            fallback_meta = (
                '<title>Opportunity | Devengers</title>\n'
                '    <meta name="description" content="Explore hackathons, internships, jobs, and quizzes on Devengers.">\n'
                '    <meta property="og:title" content="Devengers Opportunity">\n'
                '    <meta property="og:image" content="https://www.devengers.org/og-image.jpg">'
            )
            page_html = page_html.replace('<!-- __OG_META_PLACEHOLDER__ -->', fallback_meta, 1)

        raw_html = page_html.encode('utf-8')
        accept_enc = (self.headers.get('Accept-Encoding') or '').lower()
        use_gzip = 'gzip' in accept_enc
        payload = gzip.compress(raw_html, compresslevel=5) if use_gzip else raw_html

        self.send_response(200 if evt else 404)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        if use_gzip:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('Vary', 'Accept-Encoding')
        self.send_header('Cache-Control', 'public, max-age=60, s-maxage=180, stale-while-revalidate=300')
        self._cache_header_sent = True
        self.end_headers()
        self.wfile.write(payload)

    def _send_og_html(self, html_str: str):
        raw = html_str.encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'public, max-age=120, s-maxage=300')
        self._cache_header_sent = True
        self.end_headers()
        self.wfile.write(raw)

    def _send_png_bytes(self, png_bytes: bytes):
        self.send_response(200)
        self.send_header('Content-Type', 'image/png')
        self.send_header('Content-Length', str(len(png_bytes)))
        self.send_header('Cache-Control', 'public, max-age=1800, s-maxage=3600')
        self._cache_header_sent = True
        self.end_headers()
        self.wfile.write(png_bytes)

    def _fetch_poll_by_id(self, poll_id: str):
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute("SELECT * FROM sv_polls WHERE id = ? LIMIT 1", (poll_id,))
            row = cur.fetchone()
            if not row:
                return None
            d = dict(row)
            try:
                d['options'] = json.loads(d.get('options_json') or '[]')
            except Exception:
                d['options'] = []
            return d
        except Exception:
            return None
        finally:
            conn.close()

    def _fetch_post_by_id(self, post_id: str):
        conn = get_connection()
        try:
            cur = conn.cursor()
            cur.execute("SELECT * FROM sv_posts WHERE id = ? AND status = 'published' LIMIT 1", (post_id,))
            row = cur.fetchone()
            return dict(row) if row else None
        except Exception:
            return None
        finally:
            conn.close()

    def handle_og_poll_png(self, poll_id: str):
        import og_preview_service
        poll = self._fetch_poll_by_id(poll_id)
        if not poll:
            self.send_json({"error": "Poll not found"}, 404)
            return
        try:
            self._send_png_bytes(og_preview_service.render_poll_og_png(poll))
        except Exception:
            self.send_response(302)
            self.send_header('Location', 'https://www.devengers.org/og-image.jpg')
            self.end_headers()

    def handle_og_post_png(self, post_id: str):
        import og_preview_service
        post = self._fetch_post_by_id(post_id)
        if not post:
            self.send_json({"error": "Post not found"}, 404)
            return
        try:
            self._send_png_bytes(og_preview_service.render_post_og_png(post))
        except Exception:
            self.send_response(302)
            self.send_header('Location', 'https://www.devengers.org/og-image.jpg')
            self.end_headers()

    def handle_poll_page_with_og(self, poll_id: str):
        import og_preview_service
        poll = self._fetch_poll_by_id(poll_id)
        canonical = f"https://www.devengers.org/poll/{urllib.parse.quote(poll_id)}"
        target = f"https://www.devengers.org/devcircle?tab=polls&poll={urllib.parse.quote(poll_id)}"
        if not poll:
            self._send_og_html(og_preview_service.build_og_redirect_html(
                "DevCircle Poll | Devengers",
                "Vote on live developer polls on Devengers DevCircle.",
                og_preview_service.DEFAULT_OG_IMAGE, canonical, target
            ))
            return
        q_text = (poll.get('question') or 'Vote on this DevCircle Poll').strip()
        author = (poll.get('author_name') or 'Devengers Member').strip()
        total = int(poll.get('total_votes') or 0)
        img_url = f"https://www.devengers.org/api/og/poll/{urllib.parse.quote(poll_id)}.png"
        self._send_og_html(og_preview_service.build_og_redirect_html(
            f"Poll: {q_text[:70]} | DevCircle",
            f"Asked by {author} • {total} vote{'s' if total != 1 else ''} — Tap to vote on Devengers!",
            img_url, canonical, target
        ))

    def handle_post_page_with_og(self, post_id: str):
        import og_preview_service
        post = self._fetch_post_by_id(post_id)
        canonical = f"https://www.devengers.org/post/{urllib.parse.quote(post_id)}"
        target = f"https://www.devengers.org/devcircle?post={urllib.parse.quote(post_id)}"
        if not post:
            self._send_og_html(og_preview_service.build_og_redirect_html(
                "DevCircle Post | Devengers",
                "Read developer posts, discussions & polls on Devengers DevCircle.",
                og_preview_service.DEFAULT_OG_IMAGE, canonical, target
            ))
            return
        author = 'Anonymous Developer' if post.get('is_anonymous') else (post.get('author_name') or 'Developer')
        body = (post.get('body') or post.get('title') or '').replace('**', '').strip()
        img_url = f"https://www.devengers.org/api/og/post/{urllib.parse.quote(post_id)}.png"
        self._send_og_html(og_preview_service.build_og_redirect_html(
            f"{author} on DevCircle | Devengers",
            body[:180],
            img_url, canonical, target, og_type="article"
        ))

    def handle_profile_page_with_og(self, user_id: str):
        import og_preview_service
        prof = studentverse_service.get_public_profile(user_id)
        canonical = f"https://www.devengers.org/u/{urllib.parse.quote(user_id)}"
        target = f"https://www.devengers.org/profile?u={urllib.parse.quote(user_id)}"
        if not prof:
            self._send_og_html(og_preview_service.build_og_redirect_html(
                "Developer Profile | Devengers",
                "View student developer profiles on Devengers.",
                og_preview_service.DEFAULT_OG_IMAGE, canonical, target, og_type="profile"
            ))
            return
        name = (prof.get('name') or 'Developer').strip()
        tagline = (prof.get('tagline') or prof.get('college_name') or 'Student Developer on Devengers').strip()
        stats_line = f"{prof.get('posts_count', 0)} posts • {prof.get('followers_count', 0)} followers • {prof.get('questions_solved_total', 0)} DSA solved"
        desc = f"{tagline} — {stats_line}"
        avatar = og_preview_service._abs_image_url(
            prof.get('avatar_url') or '',
            "https://www.devengers.org/Assets/avatars/default-guest.webp"
        )
        self._send_og_html(og_preview_service.build_og_redirect_html(
            f"{name} | Devengers Profile",
            desc,
            avatar, canonical, target, og_type="profile"
        ))

    def handle_featured_events(self):
        """
        Returns Featured events for Sidebar & Landing Carousel until their deadline:
        - Automatically includes active live events whose OFFICIAL organizer is Devengers
          (matches organizer strictly, NEVER title-only third-party duplicates).
        - Merges any admin-curated (`is_featured = 1`) active Published events cleanly without duplicates.
        """
        conn = get_connection()
        cursor = conn.cursor()
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()

        cursor.execute("""
            SELECT * FROM events
            WHERE status = 'Published'
              AND (reg_deadline IS NULL OR reg_deadline = '' OR reg_deadline >= ?)
              AND LOWER(TRIM(COALESCE(organizer, ''))) IN (
                  'devengers', 'devengers community', 'devengers club', 'devengers tech community & mlh'
              )
            ORDER BY created_at DESC, reg_deadline ASC
            LIMIT 6
        """, (now_iso,))
        devengers_rows = [dict(r) for r in cursor.fetchall()]

        cursor.execute("""
            SELECT * FROM events
            WHERE status = 'Published'
              AND COALESCE(is_featured, 0) = 1
              AND (reg_deadline IS NULL OR reg_deadline = '' OR reg_deadline >= ?)
            ORDER BY updated_at DESC, created_at DESC
            LIMIT 10
        """, (now_iso,))
        admin_rows = [dict(r) for r in cursor.fetchall()]
        conn.close()

        mode = 'admin' if admin_rows else 'auto_devengers'
        merged = []
        seen_ids = set()
        for e in (devengers_rows + admin_rows):
            if e['id'] in seen_ids:
                continue
            ok_live, _issues, fixes, _tstat = self._validate_event_live_gate(e, now_utc)
            if ok_live:
                if fixes:
                    e.update(fixes)
                e.pop('created_by', None)
                e.pop('updated_at', None)
                seen_ids.add(e['id'])
                merged.append(e)

        self.send_json({
            "success": True,
            "mode": mode,
            "count": len(merged),
            "featured": merged[:10]
        })

    def handle_admin_events(self, query):
        category = query.get('category', [''])[0].strip()
        status = query.get('status', [''])[0].strip()
        search = query.get('search', [''])[0].strip()
        featured_only = query.get('featured', [''])[0].strip().lower() in ('1', 'true', 'yes')

        conn = get_connection()
        cursor = conn.cursor()

        # Gather summary statistics for dashboard metrics
        cursor.execute("""
            SELECT 
                COUNT(*) AS total,
                SUM(CASE WHEN status = 'Published' THEN 1 ELSE 0 END) AS published,
                SUM(CASE WHEN status = 'Draft' THEN 1 ELSE 0 END) AS drafts,
                SUM(CASE WHEN status = 'Unpublished' THEN 1 ELSE 0 END) AS unpublished,
                SUM(CASE WHEN status = 'Archived' THEN 1 ELSE 0 END) AS archived,
                SUM(CASE WHEN COALESCE(is_featured, 0) = 1 THEN 1 ELSE 0 END) AS featured
            FROM events
        """)
        stats_row = cursor.fetchone()
        stats = {
            "total": stats_row["total"] or 0,
            "published": stats_row["published"] or 0,
            "drafts": stats_row["drafts"] or 0,
            "unpublished": stats_row["unpublished"] or 0,
            "archived": stats_row["archived"] or 0,
            "featured": stats_row["featured"] or 0
        }

        sql = "SELECT * FROM events WHERE 1=1"
        params = []

        if category and category.lower() not in ('all', 'all events', ''):
            sql += " AND category = ?"
            params.append(category)

        if featured_only:
            sql += " AND COALESCE(is_featured, 0) = 1"

        if status and status.lower() not in ('all', ''):
            sql += " AND status = ?"
            params.append(status)

        if search:
            sql += " AND (title LIKE ? OR short_description LIKE ? OR organizer LIKE ? OR tags LIKE ?)"
            term = f"%{search}%"
            params.extend([term, term, term, term])

        sql += " ORDER BY updated_at DESC"
        cursor.execute(sql, params)
        rows = cursor.fetchall()
        events = [dict(r) for r in rows]
        conn.close()

        self.send_json({
            "success": True,
            "stats": stats,
            "count": len(events),
            "events": events
        })

    def handle_admin_single_event(self, event_id):
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM events WHERE id = ?", (event_id,))
        row = cursor.fetchone()
        conn.close()
        if not row:
            self.send_json({"error": "Event not found"}, 404)
            return
        self.send_json({"success": True, "event": dict(row)})

    def handle_create_event(self, admin_user):
        body = self.read_json_body()

        title = body.get('title', '').strip()
        short_desc = body.get('short_description', '').strip()
        full_desc = body.get('full_description', '').strip()
        category = body.get('category', '').strip()
        organizer = body.get('organizer', '').strip() or "Devengers Tech Community"
        thumbnail = body.get('thumbnail', '').strip()
        reg_open = body.get('reg_open_date') or None
        reg_deadline = body.get('reg_deadline', '').strip()
        event_start = body.get('event_start_date') or None
        event_end = body.get('event_end_date') or None
        prize_amt = body.get('prize_amount')
        prize_curr = body.get('prize_currency', 'INR').strip()
        prize_desc = body.get('prize_description', '').strip()
        reg_fee = float(body.get('reg_fee', 0.0) or 0.0)
        dest_url = body.get('destination_url', '').strip()
        action_label = body.get('action_label', 'Register Now').strip() or "Register Now"
        status = body.get('status', 'Draft').strip()
        location = body.get('location', '').strip() or "(Remote)"
        job_type = body.get('job_type', '').strip() or "Full Time"
        experience_level = body.get('experience_level', '').strip() or "Entry Level"
        org_logo = body.get('org_logo', '').strip() or "Assets/devengers-logo.png"
        banner_fit = body.get('banner_fit', 'cover').strip() or "cover"
        tags = body.get('tags', '').strip()
        is_featured = 1 if body.get('is_featured') else 0

        # Validation
        errors = []
        if not title:
            errors.append("Title is required.")
        if not short_desc:
            errors.append("Short description is required.")
        if category not in ALLOWED_CATEGORIES:
            errors.append(f"Category must be one of: {', '.join(sorted(ALLOWED_CATEGORIES))}")
        if not reg_deadline:
            errors.append("Registration deadline is required.")
        if status not in ALLOWED_STATUSES:
            status = 'Draft'

        if category in ('Hackathons', 'Quizzes') and reg_fee > 0 and status == 'Published':
            errors.append("Paid events are excluded from Hackathons & Quiz/Extra live listings (Registration Fee must be 0).")

        # If publishing, require thumbnail and valid safe destination URL
        if status == 'Published':
            if not thumbnail:
                errors.append("Thumbnail is required before publishing an event.")
            if not dest_url:
                errors.append("Destination / Registration URL is required before publishing an event.")
            elif not self._is_valid_destination_url(dest_url):
                errors.append("Destination URL must be a valid http:// or https:// web link.")

        # Validate date ranges
        if reg_open and reg_deadline and reg_deadline < reg_open:
            errors.append("Registration closing deadline cannot be earlier than opening date.")
        if event_start and event_end and event_end < event_start:
            errors.append("Event end time cannot be earlier than start time.")

        if errors:
            self.send_json({"success": False, "errors": errors}, 400)
            return

        event_id = str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO events (
                id, title, short_description, full_description, category, organizer,
                thumbnail, reg_open_date, reg_deadline, event_start_date, event_end_date,
                prize_amount, prize_currency, prize_description, reg_fee,
                destination_url, action_label, status, created_by, created_at, updated_at,
                location, job_type, experience_level, org_logo, banner_fit, tags, is_featured
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            event_id, title, short_desc, full_desc, category, organizer,
            thumbnail or "Assets/devengers-logo.png", reg_open, reg_deadline,
            event_start, event_end, prize_amt, prize_curr, prize_desc, reg_fee,
            dest_url, action_label, status, admin_user["id"], now_iso, now_iso,
            location, job_type, experience_level, org_logo, banner_fit, tags, is_featured
        ))
        conn.commit()

        cursor.execute("SELECT * FROM events WHERE id = ?", (event_id,))
        created = dict(cursor.fetchone())
        conn.close()

        self.send_json({"success": True, "event": created}, 201)

    def handle_update_event(self, event_id, admin_user):
        body = self.read_json_body()

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM events WHERE id = ?", (event_id,))
        existing = cursor.fetchone()
        if not existing:
            conn.close()
            self.send_json({"error": "Event not found"}, 404)
            return

        title = body.get('title', existing['title']).strip()
        short_desc = body.get('short_description', existing['short_description']).strip()
        full_desc = body.get('full_description', existing['full_description'])
        category = body.get('category', existing['category']).strip()
        organizer = body.get('organizer', existing['organizer']).strip()
        thumbnail = body.get('thumbnail', existing['thumbnail']).strip()
        reg_open = body.get('reg_open_date', existing['reg_open_date'])
        reg_deadline = body.get('reg_deadline', existing['reg_deadline']).strip()
        event_start = body.get('event_start_date', existing['event_start_date'])
        event_end = body.get('event_end_date', existing['event_end_date'])
        prize_amt = body.get('prize_amount', existing['prize_amount'])
        prize_curr = body.get('prize_currency', existing['prize_currency'])
        prize_desc = body.get('prize_description', existing['prize_description'])
        reg_fee = float(body.get('reg_fee', existing['reg_fee']) or 0.0)
        dest_url = body.get('destination_url', existing['destination_url']).strip()
        action_label = body.get('action_label', existing['action_label']).strip()
        status = body.get('status', existing['status']).strip()
        existing_keys = existing.keys()
        location = body.get('location', existing['location'] if 'location' in existing_keys else '(Remote)')
        job_type = body.get('job_type', existing['job_type'] if 'job_type' in existing_keys else 'Full Time')
        experience_level = body.get('experience_level', existing['experience_level'] if 'experience_level' in existing_keys else 'Entry Level')
        org_logo = body.get('org_logo', existing['org_logo'] if 'org_logo' in existing_keys else 'Assets/devengers-logo.png')
        banner_fit = body.get('banner_fit', existing['banner_fit'] if 'banner_fit' in existing_keys else 'cover')
        tags = body.get('tags', existing['tags'] if 'tags' in existing_keys else '').strip()
        if 'is_featured' in body:
            is_featured = 1 if body.get('is_featured') else 0
        else:
            is_featured = int(existing['is_featured'] or 0) if 'is_featured' in existing_keys else 0

        # Validation
        errors = []
        if not title:
            errors.append("Title is required.")
        if not short_desc:
            errors.append("Short description is required.")
        if category not in ALLOWED_CATEGORIES:
            errors.append(f"Category must be one of: {', '.join(sorted(ALLOWED_CATEGORIES))}")
        if not reg_deadline:
            errors.append("Registration deadline is required.")
        if status not in ALLOWED_STATUSES:
            status = existing['status']

        if category in ('Hackathons', 'Quizzes') and reg_fee > 0 and status == 'Published':
            errors.append("Paid events are excluded from Hackathons & Quiz/Extra live listings (Registration Fee must be 0).")

        if status == 'Published':
            if not thumbnail:
                errors.append("Thumbnail is required before publishing.")
            if not dest_url:
                errors.append("Destination URL is required before publishing.")
            elif not self._is_valid_destination_url(dest_url):
                errors.append("Destination URL must be a valid http:// or https:// web link.")

        if reg_open and reg_deadline and reg_deadline < reg_open:
            errors.append("Registration deadline cannot be earlier than opening date.")
        if event_start and event_end and event_end < event_start:
            errors.append("Event end time cannot be earlier than start time.")

        if errors:
            conn.close()
            self.send_json({"success": False, "errors": errors}, 400)
            return

        now_iso = datetime.now(timezone.utc).isoformat()
        archived_at = now_iso if status == 'Archived' else (None if existing['status'] == 'Archived' else existing['archived_at'])

        cursor.execute("""
            UPDATE events SET
                title = ?, short_description = ?, full_description = ?, category = ?,
                organizer = ?, thumbnail = ?, reg_open_date = ?, reg_deadline = ?,
                event_start_date = ?, event_end_date = ?, prize_amount = ?,
                prize_currency = ?, prize_description = ?, reg_fee = ?,
                destination_url = ?, action_label = ?, status = ?,
                updated_at = ?, archived_at = ?,
                location = ?, job_type = ?, experience_level = ?,
                org_logo = ?, banner_fit = ?, tags = ?, is_featured = ?
            WHERE id = ?
        """, (
            title, short_desc, full_desc, category, organizer, thumbnail,
            reg_open, reg_deadline, event_start, event_end, prize_amt,
            prize_curr, prize_desc, reg_fee, dest_url, action_label, status,
            now_iso, archived_at,
            location, job_type, experience_level,
            org_logo, banner_fit, tags, is_featured,
            event_id
        ))
        conn.commit()

        cursor.execute("SELECT * FROM events WHERE id = ?", (event_id,))
        updated = dict(cursor.fetchone())
        conn.close()

        self.send_json({"success": True, "event": updated})

    def handle_update_event_status(self, event_id):
        body = self.read_json_body()
        new_status = body.get('status', '').strip()
        if new_status not in ALLOWED_STATUSES:
            self.send_json({"error": f"Invalid status: {new_status}"}, 400)
            return

        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM events WHERE id = ?", (event_id,))
        existing = cursor.fetchone()
        if not existing:
            conn.close()
            self.send_json({"error": "Event not found"}, 404)
            return

        # Check required fields if publishing
        if new_status == 'Published':
            ok_live, live_issues, _fixes, _tstat = self._validate_event_live_gate(dict(existing), datetime.now(timezone.utc))
            if not ok_live:
                conn.close()
                self.send_json({"error": f"Cannot publish: {'; '.join(live_issues)}"}, 400)
                return

        now_iso = datetime.now(timezone.utc).isoformat()
        archived_at = now_iso if new_status == 'Archived' else None

        cursor.execute("""
            UPDATE events SET status = ?, updated_at = ?, archived_at = ?
            WHERE id = ?
        """, (new_status, now_iso, archived_at, event_id))
        conn.commit()
        conn.close()

        self.send_json({"success": True, "id": event_id, "status": new_status})

    def handle_toggle_event_featured(self, event_id):
        body = self.read_json_body()
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id, is_featured FROM events WHERE id = ?", (event_id,))
        existing = cursor.fetchone()
        if not existing:
            conn.close()
            self.send_json({"error": "Event not found"}, 404)
            return

        if 'is_featured' in body:
            new_featured = 1 if body.get('is_featured') else 0
        else:
            curr = int(existing['is_featured'] or 0)
            new_featured = 0 if curr else 1

        now_iso = datetime.now(timezone.utc).isoformat()
        cursor.execute("UPDATE events SET is_featured = ?, updated_at = ? WHERE id = ?", (new_featured, now_iso, event_id))
        conn.commit()
        conn.close()
        self.send_json({"success": True, "id": event_id, "is_featured": bool(new_featured)})

    def handle_admin_events_system_check(self):
        """
        Pre-live System Quality & Integrity Check across ALL event sections
        (Hackathons, Quizzes/Extra, Jobs, Internships):
        - Audits all Published events for valid HTTPS URLs, logos/thumbnails, deadlines, metadata,
          and zero paid/low-quality Hackathon or Quiz items.
        - Auto-fixes missing/broken logo paths, archives expired items, and unpublishes faulty rows.
        """
        conn = get_connection()
        cursor = conn.cursor()
        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat()

        cursor.execute("SELECT * FROM events WHERE status = 'Published'")
        published_rows = [dict(r) for r in cursor.fetchall()]

        checked = 0
        passed = 0
        fixed = 0
        archived = 0
        unpublished = 0
        issues_report = []
        by_category = {cat: {"checked": 0, "passed": 0, "fixed": 0, "issues": 0} for cat in sorted(ALLOWED_CATEGORIES)}

        for row in published_rows:
            checked += 1
            cat = row.get('category') or 'Other'
            if cat not in by_category:
                by_category[cat] = {"checked": 0, "passed": 0, "fixed": 0, "issues": 0}
            by_category[cat]["checked"] += 1

            ok_live, issues, fixes, target_status = self._validate_event_live_gate(row, now_utc)
            if fixes:
                fixed += 1
                by_category[cat]["fixed"] += 1
                cursor.execute(
                    "UPDATE events SET thumbnail = ?, org_logo = ?, updated_at = ? WHERE id = ?",
                    (
                        fixes.get('thumbnail', row.get('thumbnail')),
                        fixes.get('org_logo', row.get('org_logo')),
                        now_iso,
                        row['id']
                    )
                )

            if ok_live:
                passed += 1
                by_category[cat]["passed"] += 1
            else:
                by_category[cat]["issues"] += 1
                action_taken = target_status
                if target_status == 'Archived':
                    archived += 1
                    cursor.execute(
                        "UPDATE events SET status = 'Archived', archived_at = ?, updated_at = ? WHERE id = ?",
                        (now_iso, now_iso, row['id'])
                    )
                else:
                    unpublished += 1
                    cursor.execute(
                        "UPDATE events SET status = 'Unpublished', updated_at = ? WHERE id = ?",
                        (now_iso, row['id'])
                    )
                issues_report.append({
                    "id": row['id'],
                    "title": row.get('title'),
                    "category": cat,
                    "action": action_taken,
                    "reasons": issues
                })

        conn.commit()
        conn.close()

        self.send_json({
            "success": True,
            "checked": checked,
            "passed": passed,
            "fixed": fixed,
            "archived": archived,
            "unpublished": unpublished,
            "by_category": by_category,
            "issues": issues_report[:40]
        })

    def handle_delete_event(self, event_id):
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM events WHERE id = ?", (event_id,))
        deleted_count = cursor.rowcount
        conn.commit()
        conn.close()

        if deleted_count == 0:
            self.send_json({"error": "Event not found"}, 404)
            return

        self.send_json({"success": True, "id": event_id})

    def handle_image_upload(self):
        """Processes multipart form-data image upload with server-side validation."""
        content_type = self.headers.get('Content-Type', '')
        if not content_type.startswith('multipart/form-data'):
            self.send_json({"error": "Content-Type must be multipart/form-data"}, 400)
            return

        content_length = int(self.headers.get('Content-Length', 0))
        if content_length <= 0 or content_length > 5 * 1024 * 1024: # 5MB limit
            self.send_json({"error": "File size must be greater than 0 and less than 5MB"}, 400)
            return

        boundary = content_type.split("boundary=")[-1].strip().encode('utf-8')
        raw_body = self.rfile.read(content_length)

        # Parse multipart body
        parts = raw_body.split(b'--' + boundary)
        file_bytes = None
        orig_filename = ""

        for part in parts:
            if b'filename="' in part:
                headers_part, _, body_part = part.partition(b'\r\n\r\n')
                # Extract filename
                match = re.search(r'filename="([^"]+)"', headers_part.decode('latin1', errors='ignore'))
                if match:
                    orig_filename = match.group(1)
                # Strip trailing CRLF
                if body_part.endswith(b'\r\n'):
                    body_part = body_part[:-2]
                file_bytes = body_part
                break

        if not file_bytes:
            self.send_json({"error": "No file payload found in form-data"}, 400)
            return

        # Validate actual magic bytes (never trust extension)
        detected_ext = validate_image_magic(file_bytes)
        if not detected_ext or detected_ext not in ('png', 'jpg', 'webp', 'gif'):
            self.send_json({"error": "Invalid image format. Only JPEG, PNG, and WebP images are permitted."}, 400)
            return

        # Generate safe filename and save to uploads folder or Cloudinary CDN
        save_res = save_media_file(file_bytes, detected_ext=detected_ext, prefix="evt", folder="devengers/events", uploads_dir=UPLOADS_DIR)
        self.send_json({
            "success": True,
            "url": save_res.get("url"),
            "filename": save_res.get("filename", ""),
            "size": len(file_bytes)
        })

    def handle_sync_status(self):
        from db import get_setting, get_recent_sync_logs
        self.send_json({
            "success": True,
            "schedule": "Daily at 11:59 PM IST",
            "auto_sync_enabled": get_setting("auto_sync_enabled", "true") == "true",
            "last_sync_time": get_setting("last_sync_time", ""),
            "last_sync_count": int(get_setting("last_sync_count", "0") or 0),
            "last_sync_status": get_setting("last_sync_status", "idle"),
            "recent_logs": get_recent_sync_logs(limit=5)
        })

    def handle_trigger_sync(self):
        from job_sync_service import run_job_sync
        res = run_job_sync(source_trigger='Manual Admin Sync')
        self.send_json({"success": True, "result": res})

    def handle_toggle_sync_settings(self):
        from db import get_setting, set_setting
        body = self.read_json_body()
        if 'auto_sync_enabled' in body:
            enabled = bool(body.get('auto_sync_enabled'))
        else:
            enabled = get_setting("auto_sync_enabled", "true") != "true"
        set_setting("auto_sync_enabled", "true" if enabled else "false")
        self.send_json({"success": True, "auto_sync_enabled": enabled})

    def handle_purge_expired_events(self):
        from job_sync_service import purge_expired_events
        deleted_cnt, archived_cnt = purge_expired_events()
        self.send_json({
            "success": True,
            "deleted": deleted_cnt,
            "archived": archived_cnt,
            "message": f"Cleaned {deleted_cnt} expired auto-synced and archived {archived_cnt} past events."
        })

    def handle_flash_fetch(self):
        body = self.read_json_body()
        url = body.get('url', '').strip()
        category = body.get('category', 'Hackathons').strip()

        if not url:
            self.send_json({"success": False, "error": "Please provide an event link (e.g. Unstop, Devfolio, MLH)."}, 400)
            return

        if not is_safe_url(url):
            self.send_json({"success": False, "error": "Destination link must start with http:// or https://"}, 400)
            return

        if category not in ('Hackathons', 'Quizzes'):
            category = 'Hackathons'

        try:
            from flash_event_service import extract_flash_event
            data = extract_flash_event(url, selected_category=category, base_dir=DIRECTORY)
            self.send_json({"success": True, "event": data})
        except Exception as e:
            self.send_json({"success": False, "error": f"Failed to auto-fetch details from link: {str(e)}"}, 500)

    # ------------------ Learn & Courses Handlers ------------------

    def handle_public_courses(self, query):
        cat = query.get('category', [None])[0]
        ctype = query.get('type', [None])[0]
        search = query.get('search', [None])[0]

        courses = get_courses(category=cat, course_type=ctype, status='Published', search=search)
        paged_courses, pag_meta = self.paginate_items(courses, query)
        settings = get_learn_settings()
        resp = {
            "success": True,
            "courses": paged_courses,
            "total": len(courses),
            "coming_soon": settings
        }
        if pag_meta:
            resp["pagination"] = pag_meta
        self.send_json(resp)

    def handle_get_pyqs(self, query):
        catalog_path = os.path.join(DIRECTORY, "Assets", "pyqs", "pyqs_catalog.json")
        if not os.path.exists(catalog_path):
            self.send_json({"success": False, "error": "PYQs catalog not built yet."}, 404)
            return

        try:
            with open(catalog_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            self.send_json({"success": False, "error": f"Failed reading catalog: {e}"}, 500)
            return

        uni = query.get('university', [None])[0]
        inst_cat = query.get('category', [None])[0]
        branch = query.get('branch', [None])[0]
        year = query.get('year', [None])[0]
        sem = query.get('semester', [None])[0]
        search = query.get('search', [None])[0]
        exam_yr = query.get('exam_year', [None])[0]

        min_yr = datetime.now(timezone.utc).year - 4
        raw_papers = data.get("papers", [])
        papers = []
        for p in raw_papers:
            # Strict rule: never emit legacy generated local files or papers older than 5 years
            src = (p.get("source") or "").strip()
            purl = (p.get("pdf_url") or "").strip()
            if purl.startswith("/Assets/pyqs/") and src != "real-admin-upload":
                continue
            m_yr = re.search(r'(202[0-9])', str(p.get("exam_year") or ""))
            if not m_yr or int(m_yr.group(1)) < min_yr:
                continue
            papers.append(p)

        if uni and uni.lower() != 'all':
            papers = [p for p in papers if p.get("university_id", "").lower() == uni.lower()]
        if inst_cat and inst_cat.lower() != 'all':
            papers = [p for p in papers if (p.get("institute_category") or "").lower() == inst_cat.lower()]
        if branch and branch.lower() != 'all':
            b_low = branch.lower()
            papers = [p for p in papers if b_low in (p.get("branch") or "").lower()]
        if year and year.lower() != 'all':
            try:
                yr_int = int(year)
                papers = [p for p in papers if p.get("year") == yr_int]
            except ValueError:
                pass
        if sem and sem.lower() != 'all':
            try:
                sem_int = int(sem)
                papers = [p for p in papers if p.get("semester") == sem_int]
            except ValueError:
                pass
        if exam_yr and exam_yr.lower() != 'all':
            papers = [p for p in papers if str(p.get("exam_year")) == exam_yr]
        if search:
            s = search.strip().lower()
            papers = [
                p for p in papers
                if s in (p.get("subject_title") or "").lower()
                or s in (p.get("subject_code") or "").lower()
                or s in (p.get("university_name") or "").lower()
                or s in (p.get("university_short") or "").lower()
            ]

        paged_papers, pag_meta = self.paginate_items(papers, query)
        resp = {
            "success": True,
            "universities": data.get("universities", []),
            "curriculum": data.get("curriculum", {}),
            "papers": paged_papers,
            "total": len(papers),
            "total_catalog": len(data.get("papers", [])),
            "last_synced_at": data.get("last_synced_at", ""),
            "year_window": data.get("year_window", f"{min_yr}-{min_yr+4}")
        }
        if pag_meta:
            resp["pagination"] = pag_meta
        self.send_json(resp)

    def handle_pyq_pdf_proxy(self, query):
        """
        Safely streams real verified PDF question papers from whitelisted open archives
        with inline/attachment headers so in-browser PDF modal preview works cleanly.
        """
        raw_url = (query.get('url', [''])[0] or '').strip()
        want_download = (query.get('download', ['0'])[0] or '0').strip() == '1'
        req_filename = (query.get('filename', ['Devengers_PYQ.pdf'])[0] or 'Devengers_PYQ.pdf').strip()
        safe_filename = re.sub(r'[^a-zA-Z0-9_.\-]+', '_', req_filename)
        if not safe_filename.lower().endswith('.pdf'):
            safe_filename += '.pdf'

        if not raw_url or not is_safe_url(raw_url):
            self.send_json({"error": "Invalid PDF URL"}, 400)
            return

        allowed_hosts = ('raw.githubusercontent.com', 'static.metakgp.org', 'objects.githubusercontent.com', 'github.com')
        parsed = urllib.parse.urlparse(raw_url)
        host = (parsed.netloc or '').lower().split(':')[0]
        if not any(host == h or host.endswith('.' + h) for h in allowed_hosts):
            self.send_json({"error": "PDF host not in verified PYQ whitelist"}, 403)
            return

        try:
            req = urllib.request.Request(raw_url, headers={'User-Agent': 'Mozilla/5.0 DevengersPDFProxy/1.0'})
            max_pdf_bytes = 25 * 1024 * 1024  # 25MB safety cap
            chunk_size = 64 * 1024
            with urllib.request.urlopen(req, timeout=20) as resp:
                first_chunk = resp.read(chunk_size)
                if not first_chunk or not first_chunk.lstrip().startswith(b'%PDF'):
                    self.send_json({"error": "Upstream file is not a valid PDF document"}, 502)
                    return

                disp = 'attachment' if want_download else 'inline'
                self.send_response(200)
                self.send_header('Content-Type', 'application/pdf')
                upstream_len = resp.headers.get('Content-Length')
                if upstream_len and upstream_len.isdigit() and int(upstream_len) <= max_pdf_bytes:
                    self.send_header('Content-Length', upstream_len)
                self.send_header('Content-Disposition', f'{disp}; filename="{safe_filename}"')
                self.send_header('Cache-Control', 'public, max-age=86400, s-maxage=86400')
                self.send_header('X-Frame-Options', 'SAMEORIGIN')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self._cache_header_sent = True
                self.end_headers()

                total_sent = len(first_chunk)
                self.wfile.write(first_chunk)
                while total_sent < max_pdf_bytes:
                    chunk = resp.read(min(chunk_size, max_pdf_bytes - total_sent))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    total_sent += len(chunk)
        except Exception as e:
            if not getattr(self, '_cache_header_sent', False):
                self.send_json({"error": f"Failed fetching real PDF: {e}"}, 502)

    def handle_public_single_course(self, course_id):
        c = get_course(course_id)
        if not c or c.get('status') != 'Published':
            self.send_json({"error": "Course not found"}, 404)
            return
        self.send_json({"success": True, "course": c})

    def handle_admin_courses(self, query):
        cat = query.get('category', [None])[0]
        ctype = query.get('type', [None])[0]
        status = query.get('status', [None])[0]
        search = query.get('search', [None])[0]

        courses = get_courses(category=cat, course_type=ctype, status=status, search=search)
        all_courses = get_courses(status=None)
        
        counts = {
            "total": len(all_courses),
            "free": sum(1 for c in all_courses if c.get('type') == 'free'),
            "paid": sum(1 for c in all_courses if c.get('type') == 'paid'),
            "doc": sum(1 for c in all_courses if c.get('type') in ('doc', 'pdf')),
            "published": sum(1 for c in all_courses if c.get('status') == 'Published'),
            "draft": sum(1 for c in all_courses if c.get('status') == 'Draft')
        }
        settings = get_learn_settings()
        self.send_json({
            "success": True,
            "courses": courses,
            "stats": counts,
            "settings": settings
        })

    def handle_admin_single_course(self, course_id):
        c = get_course(course_id)
        if not c:
            self.send_json({"error": "Course not found"}, 404)
            return
        self.send_json({"success": True, "course": c})

    def handle_create_course(self):
        body = self.read_json_body()
        title = body.get('title', '').strip()
        if not title:
            self.send_json({"error": "Course title is required."}, 400)
            return
        dest_url = body.get('destination_url', '').strip()
        if not dest_url or not is_safe_url(dest_url):
            self.send_json({"error": "Valid course destination URL (http/https) is required."}, 400)
            return
        doc_url = body.get('doc_url', '').strip()
        if doc_url and not is_safe_url(doc_url):
            self.send_json({"error": "Documentation/PDF link must start with http:// or https://"}, 400)
            return

        created = create_course(body)
        self.send_json({"success": True, "course": created}, 201)

    def handle_update_course(self, course_id):
        existing = get_course(course_id)
        if not existing:
            self.send_json({"error": "Course not found"}, 404)
            return
        body = self.read_json_body()
        dest_url = body.get('destination_url', '').strip()
        if dest_url and not is_safe_url(dest_url):
            self.send_json({"error": "Valid course destination URL (http/https) is required."}, 400)
            return
        doc_url = body.get('doc_url', '').strip()
        if doc_url and not is_safe_url(doc_url):
            self.send_json({"error": "Documentation/PDF link must start with http:// or https://"}, 400)
            return

        updated = update_course(course_id, body)
        self.send_json({"success": True, "course": updated})

    def handle_update_course_status(self, course_id):
        existing = get_course(course_id)
        if not existing:
            self.send_json({"error": "Course not found"}, 404)
            return
        body = self.read_json_body()
        new_status = body.get('status')
        if new_status not in ('Draft', 'Published', 'Unpublished', 'Archived'):
            self.send_json({"error": "Invalid status value"}, 400)
            return
        existing['status'] = new_status
        updated = update_course(course_id, existing)
        self.send_json({"success": True, "course": updated})

    def handle_delete_course(self, course_id):
        existing = get_course(course_id)
        if not existing:
            self.send_json({"error": "Course not found"}, 404)
            return
        delete_course(course_id)
        self.send_json({"success": True, "message": "Course deleted successfully"})

    def handle_get_learn_settings(self):
        settings = get_learn_settings()
        self.send_json({"success": True, "settings": settings})

    def handle_update_learn_settings(self):
        body = self.read_json_body()
        updated = update_learn_settings(body)
        self.send_json({"success": True, "settings": updated})

    def handle_reseed_courses(self):
        seed_starter_courses_if_empty(force_reseed=True)
        self.send_json({"success": True, "message": "Reseeded starter courses with general non-biased platforms"})

    def handle_learn_sync_status(self):
        from db import get_setting, get_recent_sync_logs
        self.send_json({
            "success": True,
            "schedule": "Weekly (Every 7 Days)",
            "auto_learn_sync_enabled": get_setting("auto_learn_sync_enabled", "true") == "true",
            "last_sync_time": get_setting("last_learn_sync_time", ""),
            "last_sync_count": int(get_setting("last_learn_sync_count", "0") or 0),
            "last_sync_status": get_setting("last_learn_sync_status", "idle"),
            "recent_logs": [l for l in get_recent_sync_logs(limit=15) if 'learn' in (l.get('source') or '').lower()][:5]
        })

    def handle_trigger_learn_sync(self):
        from learn_sync_service import run_learn_sync
        res = run_learn_sync(source_trigger='Manual Admin Sync')
        self.send_json({"success": True, "result": res})

    def handle_toggle_learn_sync_settings(self):
        from db import get_setting, set_setting
        body = self.read_json_body()
        enabled = bool(body['auto_learn_sync_enabled']) if 'auto_learn_sync_enabled' in body else (get_setting("auto_learn_sync_enabled", "true") != "true")
        set_setting("auto_learn_sync_enabled", "true" if enabled else "false")
        self.send_json({"success": True, "auto_learn_sync_enabled": enabled})

    def handle_campus_sync_status(self):
        from db import get_setting, get_recent_sync_logs
        self.send_json({
            "success": True,
            "schedule": "Weekly (Every 7 Days • Last 5 Years Only)",
            "auto_campus_sync_enabled": get_setting("auto_campus_sync_enabled", "true") == "true",
            "last_sync_time": get_setting("last_campus_sync_time", ""),
            "last_sync_count": int(get_setting("last_campus_sync_count", "0") or 0),
            "last_sync_status": get_setting("last_campus_sync_status", "idle"),
            "recent_logs": [l for l in get_recent_sync_logs(limit=15) if 'campus' in (l.get('source') or '').lower()][:5]
        })

    def handle_trigger_campus_sync(self):
        from campus_sync_service import run_campus_sync
        res = run_campus_sync(source_trigger='Manual Admin Sync')
        self.send_json({"success": True, "result": res})

    def handle_toggle_campus_sync_settings(self):
        from db import get_setting, set_setting
        body = self.read_json_body()
        enabled = bool(body['auto_campus_sync_enabled']) if 'auto_campus_sync_enabled' in body else (get_setting("auto_campus_sync_enabled", "true") != "true")
        set_setting("auto_campus_sync_enabled", "true" if enabled else "false")
        self.send_json({"success": True, "auto_campus_sync_enabled": enabled})

    def handle_gallery_sync_status(self):
        from db import get_setting, get_recent_sync_logs
        self.send_json({
            "success": True,
            "schedule": "Monthly (Every 30 Days • Official Verified Devengers Events)",
            "auto_gallery_events_sync_enabled": get_setting("auto_gallery_events_sync_enabled", "true") == "true",
            "last_sync_time": get_setting("last_gallery_events_sync_time", ""),
            "last_sync_count": int(get_setting("last_gallery_events_sync_count", "0") or 0),
            "last_sync_status": get_setting("last_gallery_events_sync_status", "idle"),
            "recent_logs": [l for l in get_recent_sync_logs(limit=20) if 'gallery' in (l.get('source') or '').lower()][:5]
        })

    def handle_trigger_gallery_sync(self):
        from gallery_events_sync_service import run_gallery_events_sync
        res = run_gallery_events_sync(source_trigger='Manual Admin Sync')
        self.send_json({"success": True, "result": res})

    def handle_toggle_gallery_sync_settings(self):
        from db import get_setting, set_setting
        body = self.read_json_body()
        enabled = bool(body['auto_gallery_events_sync_enabled']) if 'auto_gallery_events_sync_enabled' in body else (get_setting("auto_gallery_events_sync_enabled", "true") != "true")
        set_setting("auto_gallery_events_sync_enabled", "true" if enabled else "false")
        self.send_json({"success": True, "auto_gallery_events_sync_enabled": enabled})

    # ------------------ User Profile, Progress & Application Handlers ------------------

    def handle_get_user_profile(self):
        user = self.get_current_user(lightweight=True)
        if not user:
            self.send_json({"error": "Unauthorized: Please log in to view your profile."}, 401)
            return
        profile = get_user_full_profile(user["id"])
        if not profile:
            self.send_json({"error": "User profile not found"}, 404)
            return
        self.send_json({"success": True, "profile": profile})

    def handle_update_user_profile(self):
        user = self.get_current_user(lightweight=True)
        if not user:
            self.send_json({"error": "Unauthorized"}, 401)
            return
        body = self.read_json_body()
        updated = update_user_profile(user["id"], body)
        self.send_json({"success": True, "profile": updated})

    def handle_user_daily_checkin(self):
        user = self.get_current_user(lightweight=True)
        if not user:
            self.send_json({"error": "Unauthorized"}, 401)
            return
        streak = log_daily_user_checkin(user["id"])
        profile = get_user_full_profile(user["id"])
        self.send_json({
            "success": True,
            "streak": streak,
            "profile": profile,
            "message": f"🔥 Checked in! Current streak: {streak} Day{'s' if streak != 1 else ''}"
        })

    def handle_user_media_upload(self):
        user = self.get_current_user()
        if not user:
            self.send_json({"error": "Unauthorized"}, 401)
            return

        content_type = self.headers.get('Content-Type', '')
        file_bytes = None
        media_type = "avatar"

        if content_type.startswith('application/json'):
            body = self.read_json_body()
            media_type = body.get("media_type", "avatar")
            b64_str = body.get("image_base64") or body.get("image_data") or ""
            if "base64," in b64_str:
                b64_str = b64_str.split("base64,")[1]
            try:
                file_bytes = base64.b64decode(b64_str)
            except Exception as e:
                self.send_json({"error": f"Base64 decode failed: {e}"}, 400)
                return
        elif content_type.startswith('multipart/form-data'):
            try:
                content_length = int(self.headers.get('Content-Length', 0))
            except (ValueError, TypeError):
                self.send_json({"error": "Invalid Content-Length header"}, 400)
                return
            if content_length <= 0 or content_length > 10 * 1024 * 1024:
                self.send_json({"error": "File size must be greater than 0 and less than 10MB"}, 400)
                return

            boundary = content_type.split("boundary=")[-1].strip().encode('utf-8')
            raw_body = self.rfile.read(content_length)
            parts = raw_body.split(b'--' + boundary)

            for part in parts:
                if b'name="media_type"' in part:
                    _, _, val = part.partition(b'\r\n\r\n')
                    media_type = val.strip().decode('utf-8', errors='ignore') or "avatar"
                if b'filename="' in part:
                    headers_part, _, body_part = part.partition(b'\r\n\r\n')
                    if body_part.endswith(b'\r\n'):
                        body_part = body_part[:-2]
                    file_bytes = body_part
                    break
        else:
            self.send_json({"error": "Unsupported Content-Type"}, 400)
            return

        if not file_bytes:
            self.send_json({"error": "No image data provided"}, 400)
            return

        detected_ext = validate_image_magic(file_bytes)
        if not detected_ext or detected_ext not in ('png', 'jpg', 'webp', 'gif'):
            self.send_json({"error": "Invalid or unsupported image file. Allowed: PNG, JPG, WebP, GIF."}, 400)
            return

        media_type = re.sub(r'[^a-zA-Z0-9_-]', '', str(media_type or 'avatar')) or 'avatar'
        save_res = save_media_file(file_bytes, detected_ext=detected_ext, prefix=f"usr_{media_type}", folder="devengers/users", uploads_dir=UPLOADS_DIR)
        final_url = save_res.get("url")

        if media_type == "avatar":
            update_user_profile(user["id"], {"avatar_url": final_url})

        self.send_json({
            "success": True,
            "url": final_url,
            "filename": save_res.get("filename", ""),
            "media_type": media_type
        })

    def handle_get_user_course_progress(self):
        user = self.get_current_user()
        if not user:
            self.send_json({"success": True, "completed_course_ids": []})
            return
        ids = get_user_completed_course_ids(user["id"])
        self.send_json({"success": True, "completed_course_ids": ids})

    def handle_toggle_course_progress(self):
        user = self.get_current_user()
        if not user:
            self.send_json({"error": "Please log in to track course completion on your profile."}, 401)
            return
        body = self.read_json_body()
        course_id = body.get('course_id')
        if not course_id:
            self.send_json({"error": "course_id is required"}, 400)
            return
        completed = toggle_user_course_progress(user["id"], course_id)
        ids = get_user_completed_course_ids(user["id"])
        self.send_json({
            "success": True,
            "course_id": course_id,
            "completed": completed,
            "completed_course_ids": ids
        })

    def handle_get_user_applications(self):
        user = self.get_current_user()
        if not user:
            self.send_json({"success": True, "applied_event_ids": []})
            return
        ids = get_user_applied_event_ids(user["id"])
        self.send_json({"success": True, "applied_event_ids": ids})

    def handle_toggle_application(self):
        user = self.get_current_user()
        if not user:
            self.send_json({"error": "Please log in to track applications on your profile."}, 401)
            return
        body = self.read_json_body()
        event_id = body.get('event_id')
        if not event_id:
            self.send_json({"error": "event_id is required"}, 400)
            return
        applied = toggle_user_application(user["id"], event_id)
        ids = get_user_applied_event_ids(user["id"])
        self.send_json({
            "success": True,
            "event_id": event_id,
            "applied": applied,
            "applied_event_ids": ids
        })

    def handle_log_study_activity(self):
        user = self.get_current_user()
        if not user:
            self.send_json({"error": "Unauthorized: Please log in."}, 401)
            return
        body = self.read_json_body()
        count = int(body.get('questions_count') or body.get('points') or 1)
        topic = body.get('topic', '').strip()
        updated_profile = log_user_questions_solved(user["id"], count=count, topic=topic)
        self.send_json({"success": True, "profile": updated_profile, "points_added": count})

    # --- Campus & PYQs Admin Handlers ---

    def handle_admin_campus_papers(self, query):
        catalog = campus_service.get_catalog_data()
        papers = catalog.get("papers", [])

        uni = query.get('university', [None])[0]
        year = query.get('year', [None])[0]
        sem = query.get('semester', [None])[0]
        exam_yr = query.get('exam_year', [None])[0]
        search = query.get('search', [None])[0]

        if uni and uni.lower() != 'all':
            papers = [p for p in papers if p.get("university_id", "").lower() == uni.lower()]
        if year and year.lower() != 'all':
            try:
                yr_int = int(year)
                papers = [p for p in papers if p.get("year") == yr_int]
            except ValueError:
                pass
        if sem and sem.lower() != 'all':
            try:
                sem_int = int(sem)
                papers = [p for p in papers if p.get("semester") == sem_int]
            except ValueError:
                pass
        if exam_yr and exam_yr.lower() != 'all':
            papers = [p for p in papers if p.get("exam_year") == exam_yr]
        if search:
            s = search.strip().lower()
            papers = [p for p in papers if s in p.get("subject_title", "").lower() or s in p.get("subject_code", "").lower() or s in p.get("university_short", "").lower()]

        self.send_json({
            "success": True,
            "papers": papers,
            "total": len(papers),
            "universities": catalog.get("universities", [])
        })

    def handle_save_university(self):
        body = self.read_json_body()
        if not body or not body.get("name") or not body.get("short_name"):
            self.send_json({"error": "University name and short_name are required."}, 400)
            return
        saved = campus_service.save_university(body)
        self.send_json({"success": True, "university": saved})

    def handle_save_curriculum(self):
        body = self.read_json_body()
        sem = body.get("semester")
        if not sem:
            self.send_json({"error": "Semester number (1-8) is required."}, 400)
            return
        saved = campus_service.save_curriculum(sem, body)
        self.send_json({"success": True, "curriculum": saved})

    def handle_save_paper(self):
        body = self.read_json_body()
        if not body or not body.get("subject_title") or not body.get("subject_code"):
            self.send_json({"error": "Subject title and subject code are required."}, 400)
            return

        pdf_bytes = None
        pdf_filename = body.get("pdf_filename")
        if body.get("pdf_base64"):
            try:
                b64_str = body["pdf_base64"]
                if "base64," in b64_str:
                    b64_str = b64_str.split("base64,")[1]
                pdf_bytes = base64.b64decode(b64_str)
            except Exception as e:
                self.send_json({"error": f"Invalid base64 PDF data: {e}"}, 400)
                return

        saved = campus_service.save_paper(body, pdf_bytes=pdf_bytes, pdf_filename=pdf_filename)
        self.send_json({"success": True, "paper": saved})

    def handle_campus_pdf_upload(self):
        content_type = self.headers.get('Content-Type', '')
        if content_type.startswith('application/json'):
            body = self.read_json_body()
            uni_id = body.get("university_id", "aktu").lower()
            orig_filename = body.get("filename", "uploaded_paper.pdf")
            b64_str = body.get("pdf_base64", "")
            if "base64," in b64_str:
                b64_str = b64_str.split("base64,")[1]
            try:
                file_bytes = base64.b64decode(b64_str)
            except Exception as e:
                self.send_json({"error": f"Base64 decode failed: {e}"}, 400)
                return
        elif content_type.startswith('multipart/form-data'):
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length <= 0 or content_length > 15 * 1024 * 1024: # 15MB limit
                self.send_json({"error": "File size must be greater than 0 and less than 15MB"}, 400)
                return

            boundary = content_type.split("boundary=")[-1].strip().encode('utf-8')
            raw_body = self.rfile.read(content_length)
            parts = raw_body.split(b'--' + boundary)
            file_bytes = None
            orig_filename = "exam_paper.pdf"
            uni_id = "aktu"

            for part in parts:
                if b'name="university_id"' in part:
                    _, _, val = part.partition(b'\r\n\r\n')
                    uni_id = val.strip().decode('utf-8', errors='ignore').lower() or "aktu"
                if b'filename="' in part:
                    headers_part, _, body_part = part.partition(b'\r\n\r\n')
                    match = re.search(r'filename="([^"]+)"', headers_part.decode('latin1', errors='ignore'))
                    if match:
                        orig_filename = match.group(1)
                    if body_part.endswith(b'\r\n'):
                        body_part = body_part[:-2]
                    file_bytes = body_part
        else:
            self.send_json({"error": "Unsupported Content-Type"}, 400)
            return

        if not file_bytes:
            self.send_json({"error": "No file received"}, 400)
            return

        clean_filename = re.sub(r'[^a-zA-Z0-9_.\-]+', '_', orig_filename)
        if not clean_filename.lower().endswith(".pdf"):
            clean_filename += ".pdf"

        target_dir = os.path.join(DIRECTORY, "Assets", "pyqs", uni_id)
        os.makedirs(target_dir, exist_ok=True)
        target_path = os.path.join(target_dir, clean_filename)

        with open(target_path, "wb") as f:
            f.write(file_bytes)

        pdf_url = f"/Assets/pyqs/{uni_id}/{clean_filename}"
        self.send_json({
            "success": True,
            "pdf_url": pdf_url,
            "filename": clean_filename,
            "size": len(file_bytes)
        })

    def handle_toggle_dsa_progress(self):
        body = self.read_json_body()
        problem_id = body.get('problem_id', '').strip()
        status = body.get('status', 'solved').strip()
        topic = body.get('topic', '')

        if not problem_id:
            self.send_json({"error": "problem_id is required"}, 400)
            return

        user = self.get_current_user()
        if not user:
            self.send_json({
                "success": False,
                "auth_required": True,
                "error": "Sign in or sign up required to mark problems and save DSA streak progress."
            }, 401)
            return

        active = toggle_user_dsa_problem(user["id"], problem_id, status=status, topic=topic)
        progress = get_user_dsa_progress(user["id"])
        profile = get_user_full_profile(user["id"])
        self.send_json({
            "success": True,
            "guest": False,
            "problem_id": problem_id,
            "status": status,
            "active": active,
            "solved": progress["solved"],
            "revision": progress["revision"],
            "streak": profile.get("streak_count", 1),
            "max_streak": max(profile.get("streak_count", 1), 1),
            "questions_solved_total": profile.get("questions_solved_total", 0),
            "heatmap": profile.get("heatmap", {})
        })

    # ------------------ Gallery & Community Projects Handlers ------------------

    def handle_gallery_posters_create(self):
        body = self.read_json_body()
        p = gallery_service.create_poster(body)
        self.send_json({"success": True, "poster": p})

    def handle_gallery_posters_update(self, poster_id):
        body = self.read_json_body()
        p = gallery_service.update_poster(poster_id, body)
        self.send_json({"success": True, "poster": p})

    def handle_previous_events_create(self):
        body = self.read_json_body()
        e = gallery_service.create_previous_event(body)
        self.send_json({"success": True, "event": e})

    def handle_previous_events_update(self, event_id):
        body = self.read_json_body()
        e = gallery_service.update_previous_event(event_id, body)
        self.send_json({"success": True, "event": e})

    def handle_community_project_create(self, user):
        body = self.read_json_body()
        if not body.get("title") or not body.get("description"):
            self.send_json({"error": "Title and description are required"}, 400)
            return
        proj = gallery_service.create_community_project(user["id"], body)
        invalidate_public_api_cache()
        self.send_json({"success": True, "project": proj})

    def handle_community_project_update(self, project_id, user):
        body = self.read_json_body()
        is_admin = user.get("role") == "admin"
        proj, err = gallery_service.update_community_project(project_id, user["id"], is_admin, body)
        if err:
            self.send_json({"error": err}, 400)
            return
        invalidate_public_api_cache()
        self.send_json({"success": True, "project": proj})

    def handle_community_project_delete(self, project_id, user):
        is_admin = user.get("role") == "admin"
        ok, err = gallery_service.delete_community_project(project_id, user["id"], is_admin)
        if not ok:
            self.send_json({"error": err or "Failed to delete project"}, 403)
            return
        invalidate_public_api_cache()
        self.send_json({"success": True})

    def handle_community_project_comment_create(self, project_id, user):
        body = self.read_json_body()
        msg = body.get("message", "").strip()
        parent_id = body.get("parent_id")
        if not msg:
            self.send_json({"error": "Message cannot be empty"}, 400)
            return
        comm, err = gallery_service.add_project_comment(project_id, user["id"], parent_id, msg)
        if err:
            self.send_json({"error": err}, 400)
            return

        # Automatically notify project owner in their notifications
        try:
            proj = gallery_service.get_community_project(project_id)
            if proj and proj.get("user_id") and proj["user_id"] != user["id"]:
                author_name = user.get("name") or user.get("email") or "A developer"
                snippet = msg[:60] + ("..." if len(msg) > 60 else "")
                db.create_notification(
                    title=f"💬 New comment on {proj.get('title', 'your project')}",
                    message=f"{author_name}: \"{snippet}\"",
                    link_url=f"/gallery?project={project_id}",
                    n_type="comment",
                    user_id=proj["user_id"]
                )
        except Exception as e:
            print(f"[Notification] Comment notice failed: {e}")

        self.send_json({"success": True, "comment": comm})

    def handle_community_project_comment_delete(self, comment_id, user):
        is_admin = user.get("role") == "admin"
        ok, err = gallery_service.delete_project_comment(comment_id, user["id"], is_admin)
        if not ok:
            self.send_json({"error": err or "Failed to delete comment"}, 403)
            return
        self.send_json({"success": True})

    def handle_gallery_upload(self, user):
        content_type = self.headers.get('Content-Type', '')
        file_bytes = None
        media_type = "gallery"

        if content_type.startswith('application/json'):
            body = self.read_json_body()
            media_type = body.get("media_type", "gallery")
            b64_str = body.get("image_base64") or body.get("image_data") or ""
            if "base64," in b64_str:
                b64_str = b64_str.split("base64,")[1]
            try:
                file_bytes = base64.b64decode(b64_str)
            except Exception as e:
                self.send_json({"error": f"Base64 decode failed: {e}"}, 400)
                return
        elif content_type.startswith('multipart/form-data'):
            try:
                content_length = int(self.headers.get('Content-Length', 0))
            except (ValueError, TypeError):
                self.send_json({"error": "Invalid Content-Length header"}, 400)
                return
            if content_length <= 0 or content_length > 10 * 1024 * 1024:
                self.send_json({"error": "File size must be greater than 0 and less than 10MB"}, 400)
                return

            boundary = content_type.split("boundary=")[-1].strip().encode('utf-8')
            raw_body = self.rfile.read(content_length)
            parts = raw_body.split(b'--' + boundary)

            for part in parts:
                if b'name="media_type"' in part:
                    _, _, val = part.partition(b'\r\n\r\n')
                    media_type = val.strip().decode('utf-8', errors='ignore') or "gallery"
                if b'filename="' in part:
                    headers_part, _, body_part = part.partition(b'\r\n\r\n')
                    if body_part.endswith(b'\r\n'):
                        body_part = body_part[:-2]
                    file_bytes = body_part
                    break
        else:
            self.send_json({"error": "Unsupported Content-Type"}, 400)
            return

        if not file_bytes:
            self.send_json({"error": "No image data provided"}, 400)
            return

        detected_ext = validate_image_magic(file_bytes)
        if not detected_ext or detected_ext not in ('png', 'jpg', 'webp', 'gif'):
            self.send_json({"error": "Invalid or unsupported image file. Allowed: PNG, JPG, WebP, GIF."}, 400)
            return

        media_type = re.sub(r'[^a-zA-Z0-9_-]', '', str(media_type or 'gallery')) or 'gallery'
        save_res = save_media_file(file_bytes, detected_ext=detected_ext, prefix=f"gal_{media_type}", folder="devengers/gallery", uploads_dir=UPLOADS_DIR)
        self.send_json({
            "success": True,
            "url": save_res.get("url"),
            "filename": save_res.get("filename", "")
        })

    # ==========================================
    # CERTIFICATE HANDLERS
    # ==========================================
    def handle_certificate_verify(self):
        body = self.read_json_body() or {}
        comp_id = str(body.get("competition_id") or "").strip()
        query = str(body.get("query") or "").strip()
        res = certificate_service.verify_and_fetch_certificate(comp_id, query)
        if not res.get("found"):
            self.send_json({"success": False, "found": False, "message": res.get("message", "Participant not found")}, 404)
            return
        self.send_json({"success": True, **res})

    def handle_certificate_report_issue(self):
        body = self.read_json_body()
        res = certificate_service.report_certificate_issue(body)
        self.send_json({"success": True, **res})

    def handle_certificate_save(self, user):
        body = self.read_json_body()
        res = certificate_service.save_competition(body, user_id=user.get("id"))
        self.send_json(res)

    def handle_certificate_update(self, comp_id, user):
        body = self.read_json_body()
        body["id"] = comp_id
        res = certificate_service.save_competition(body, user_id=user.get("id"))
        self.send_json(res)

    def handle_certificate_template_upload(self):
        content_type = self.headers.get('Content-Type', '')
        file_bytes = None

        if content_type.startswith('application/json'):
            body = self.read_json_body()
            b64_str = body.get("image_base64") or body.get("image_data") or ""
            if "base64," in b64_str:
                b64_str = b64_str.split("base64,")[1]
            try:
                file_bytes = base64.b64decode(b64_str)
            except Exception as e:
                self.send_json({"error": f"Base64 decode failed: {e}"}, 400)
                return
        elif content_type.startswith('multipart/form-data'):
            try:
                content_length = int(self.headers.get('Content-Length', 0))
            except (ValueError, TypeError):
                self.send_json({"error": "Invalid Content-Length header"}, 400)
                return
            if content_length <= 0 or content_length > 15 * 1024 * 1024:
                self.send_json({"error": "File size must be greater than 0 and less than 15MB"}, 400)
                return
            boundary = content_type.split("boundary=")[-1].strip().encode('utf-8')
            raw_body = self.rfile.read(content_length)
            parts = raw_body.split(b'--' + boundary)
            for part in parts:
                if b'filename="' in part:
                    headers_part, _, body_part = part.partition(b'\r\n\r\n')
                    if body_part.endswith(b'\r\n'):
                        body_part = body_part[:-2]
                    file_bytes = body_part
                    break
        else:
            self.send_json({"error": "Unsupported Content-Type"}, 400)
            return

        if not file_bytes:
            self.send_json({"error": "No image payload found"}, 400)
            return

        detected_ext = validate_image_magic(file_bytes)
        if not detected_ext or detected_ext not in ('png', 'jpg', 'webp', 'gif'):
            self.send_json({"error": "Invalid or unsupported image file. Allowed: PNG, JPG, WebP, GIF."}, 400)
            return

        save_res = save_media_file(file_bytes, detected_ext=detected_ext, prefix="cert_tmpl", folder="devengers/certificates", uploads_dir=UPLOADS_DIR)
        self.send_json({"success": True, "url": save_res.get("url"), "filename": save_res.get("filename", "")})

    def handle_certificate_roster_upload(self, comp_id):
        content_type = self.headers.get('Content-Type', '')
        file_bytes = None
        orig_filename = "roster.xlsx"
        replace_existing = False

        if content_type.startswith('application/json'):
            body = self.read_json_body()
            replace_existing = bool(body.get("replace_existing", False))
            orig_filename = body.get("filename", "roster.xlsx")
            direct_records = body.get("records")
            if isinstance(direct_records, list) and len(direct_records) > 0:
                cleaned = [
                    {
                        "name": (r.get("name") or "").strip(),
                        "email": (r.get("email") or "").strip(),
                        "role_or_rank": (r.get("role_or_rank") or "Participant").strip(),
                        "organization": (r.get("organization") or "").strip(),
                    }
                    for r in direct_records
                    if isinstance(r, dict) and ((r.get("name") or "").strip() or (r.get("email") or "").strip())
                ]
                if not cleaned:
                    self.send_json({"error": "No valid participant records provided."}, 400)
                    return
                count = certificate_service.import_participants_bulk(comp_id, cleaned, replace_existing=replace_existing)
                self.send_json({"success": True, "imported_count": count, "sample": cleaned[:10]})
                return
            b64_str = body.get("file_base64") or body.get("file_data") or ""
            if "base64," in b64_str:
                b64_str = b64_str.split("base64,")[1]
            try:
                file_bytes = base64.b64decode(b64_str)
            except Exception as e:
                self.send_json({"error": f"Base64 decode failed: {e}"}, 400)
                return
        elif content_type.startswith('multipart/form-data'):
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length <= 0 or content_length > 25 * 1024 * 1024:
                self.send_json({"error": "File size must be between 1B and 25MB"}, 400)
                return
            boundary = content_type.split("boundary=")[-1].strip().encode('utf-8')
            raw_body = self.rfile.read(content_length)
            parts = raw_body.split(b'--' + boundary)
            for part in parts:
                if b'name="replace_existing"' in part:
                    _, _, val = part.partition(b'\r\n\r\n')
                    replace_existing = val.strip().decode('utf-8', errors='ignore') in ('1', 'true', 'True')
                if b'filename="' in part:
                    headers_part, _, body_part = part.partition(b'\r\n\r\n')
                    match = re.search(r'filename="([^"]+)"', headers_part.decode('latin1', errors='ignore'))
                    if match:
                        orig_filename = match.group(1)
                    if body_part.endswith(b'\r\n'):
                        body_part = body_part[:-2]
                    file_bytes = body_part
        else:
            self.send_json({"error": "Unsupported Content-Type"}, 400)
            return

        if not file_bytes:
            self.send_json({"error": "No roster file payload found"}, 400)
            return

        records = certificate_service.parse_roster_file(file_bytes, orig_filename)
        if not records:
            self.send_json({"error": "Could not extract any participant names or emails from file."}, 400)
            return

        count = certificate_service.import_participants_bulk(comp_id, records, replace_existing=replace_existing)
        self.send_json({
            "success": True,
            "imported_count": count,
            "sample": records[:10]
        })


def ensure_initial_setup():
    """Initializes tables, seeds initial data, and ensures admin user is provisioned."""
    init_db()

    admin_id = None
    try:
        conn = get_connection()
        cursor = conn.cursor()
        cursor.execute("SELECT id FROM users WHERE email = 'event@devengers.org'")
        admin = cursor.fetchone()
        admin_id = admin["id"] if admin else None
        conn.close()
    except Exception as e:
        print(f"[Admin Check] Error: {e}")

    if not admin_id:
        from auth import create_or_update_user
        env_pwd = os.environ.get("DEVENGERS_ADMIN_PASSWORD", "devengers@2026")
        created = create_or_update_user("event@devengers.org", env_pwd, role="admin", name="Devengers Event Admin")
        admin_id = created["id"]
        print(f"[Admin Setup] Provisioned event@devengers.org")

    seed_starter_events_if_empty(admin_id)
    seed_starter_courses_if_empty()

    try:
        gallery_service.init_gallery_tables()
        studentverse_service.init_studentverse_tables()
    except Exception as e:
        print(f"[Gallery Init] Error initializing gallery tables: {e}")

    try:
        certificate_service.init_certificate_tables()
        certificate_service.seed_starter_certificates_if_empty(admin_id)
    except Exception as e:
        print(f"[Certificate Init] Error: {e}")

    try:
        refer_rank_service.init_refer_rank_tables()
        refer_rank_service.seed_default_refer_rank_event()
    except Exception as e:
        print(f"[Refer Rank Init] Error: {e}")

    try:
        from job_sync_service import purge_expired_events
        purge_expired_events()
    except Exception as e:
        print(f"[Startup Event Cleanup] Warning: {e}")


if __name__ == '__main__':
    ensure_initial_setup()
    
    # Start 11:59 PM IST daily automated job & internship crawler daemon
    try:
        from job_sync_service import start_daily_scheduler
        start_daily_scheduler()
    except Exception as e:
        print(f"[JOB SYNC] Could not start scheduler: {e}")

    # Start 10-minute background Refer Rank Google Sheet / Unstop leaderboard sync
    try:
        refer_rank_service.start_refer_rank_scheduler()
    except Exception as e:
        print(f"[REFER RANK] Could not start scheduler: {e}")

    # Start daily 5:00 PM IST Project of the Day judged rotation & thumbnail backfill
    try:
        gallery_service.start_gallery_potd_scheduler()
    except Exception as e:
        print(f"[GALLERY POTD] Could not start scheduler: {e}")

    socketserver.ThreadingTCPServer.allow_reuse_address = True
    socketserver.ThreadingTCPServer.request_queue_size = 256
    socketserver.ThreadingTCPServer.daemon_threads = True
    threading.Thread(target=prewarm_public_api_cache, args=(PORT,), daemon=True).start()
    with socketserver.ThreadingTCPServer(("", PORT), DevengersHandler) as httpd:
        print(f"Devengers Platform Server running on http://localhost:{PORT}")
        print("Ready for local testing.")
        httpd.serve_forever()
