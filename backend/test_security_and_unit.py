"""
Comprehensive Unit, Security, Integration, Account-Deletion, and Load Test Suite
for the Devengers Platform.
"""

import concurrent.futures
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BACKEND_DIR)

import auth
import backup_db
import db
import security_utils

BASE_URL = os.environ.get("DEVENGERS_TEST_URL", "http://127.0.0.1:3000").rstrip("/")


def http_req(method: str, path: str, body: dict | None = None, headers: dict | None = None):
    url = f"{BASE_URL}{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, dict(resp.headers), json.loads(raw) if raw.startswith("{") else raw
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = raw
        return err.code, dict(err.headers), parsed


def run_unit_tests():
    # 1. Password hashing + constant-time verification
    pwd_hash, salt_hex = auth.hash_password("Str0ng!DevengersPass")
    assert auth.verify_password("Str0ng!DevengersPass", pwd_hash, salt_hex)
    assert not auth.verify_password("WrongPass!", pwd_hash, salt_hex)

    # 2. Data encryption round-trip + tamper detection
    cipher = security_utils.encrypt_sensitive("smtp-secret-token-2026")
    assert cipher.startswith("enc:v1:")
    assert security_utils.decrypt_sensitive(cipher) == "smtp-secret-token-2026"
    tampered = cipher[:-2] + ("AA" if cipher[-2:] != "AA" else "BB")
    try:
        security_utils.decrypt_sensitive(tampered)
        raise AssertionError("Tampered ciphertext should fail integrity check")
    except ValueError:
        pass

    # 3. Payment & Webhook HMAC verification
    os.environ["RAZORPAY_KEY_SECRET"] = "rzp_test_secret_123"
    import hashlib, hmac
    sig = hmac.new(b"rzp_test_secret_123", b"order_99|pay_88", hashlib.sha256).hexdigest()
    assert security_utils.verify_payment_signature("order_99", "pay_88", sig)
    assert not security_utils.verify_payment_signature("order_99", "pay_88", "0" * 64)

    wh_body = b'{"event":"hackdevengers-30","counts":{"DEV-123":2}}'
    wh_sig = "sha256=" + hmac.new(b"wh_sec", wh_body, hashlib.sha256).hexdigest()
    assert security_utils.verify_webhook_hmac(wh_body, wh_sig, "wh_sec")
    assert not security_utils.verify_webhook_hmac(wh_body, wh_sig, "wrong_sec")

    # 4. CSRF token & Origin allowlist
    csrf = security_utils.generate_csrf_token("sess_abc")
    assert security_utils.verify_csrf_token("sess_abc", csrf)
    assert not security_utils.verify_csrf_token("sess_xyz", csrf)
    assert security_utils.is_origin_allowed("https://www.devengers.org")
    assert not security_utils.is_origin_allowed("https://evil-site.example")

    # 5. DB file permissions & hot backup integrity (cleaned up via tempfile dir)
    if os.path.exists(db.DB_PATH) and os.name != "nt":
        db.get_connection().close()
        mode = os.stat(db.DB_PATH).st_mode & 0o777
        assert mode == 0o600, f"Expected 0600 DB permissions, got {oct(mode)}"
    with tempfile.TemporaryDirectory() as tmpdir:
        b_res = backup_db.create_backup(backup_dir=tmpdir, retain=5)
        assert b_res["success"] and os.path.exists(b_res["backup_file"]) and b_res["size_bytes"] > 0

    print("✓ Unit tests passed (Crypto, Hashing, Payment HMAC, CSRF, DB perms & Backup)")


def run_security_and_integration_tests():
    # 1. Health & telemetry probe
    st, hdrs, data = http_req("GET", "/api/health")
    assert st == 200 and data.get("status") == "ok" and data.get("database") == "connected", (st, data)
    assert "X-Response-Time-Ms" in hdrs

    # 2. CORS preflight allowlist vs block untrusted
    st_opt, h_allow, _ = http_req("OPTIONS", "/api/events", headers={"Origin": "https://www.devengers.org"})
    assert st_opt == 204 and h_allow.get("Access-Control-Allow-Origin") == "https://www.devengers.org", (st_opt, h_allow)
    st_opt2, h_deny, _ = http_req("OPTIONS", "/api/events", headers={"Origin": "https://attacker.invalid"})
    assert st_opt2 == 204 and "Access-Control-Allow-Origin" not in h_deny

    # 3. CSRF Origin enforcement on cookie mutations
    st_csrf, _, d_csrf = http_req(
        "POST", "/api/user/applications",
        body={"event_id": "evt_none"},
        headers={"Cookie": "devengers_session=fake", "Origin": "https://attacker.invalid"}
    )
    assert st_csrf == 403 and "CSRF" in str(d_csrf), (st_csrf, d_csrf)

    # 4. RBAC & Webhook auth checks
    st_adm, _, _ = http_req("GET", "/api/admin/metrics")
    assert st_adm == 401
    st_bkp, _, _ = http_req("POST", "/api/admin/system/backup", body={})
    assert st_bkp == 401
    st_wh, _, _ = http_req("POST", "/api/refer-rank/webhook", body={"event": "hackdevengers-30"})
    assert st_wh == 401

    # 5. SQL Injection probe on public search endpoints
    sqli_q = urllib.parse.quote("' OR 1=1 --")
    st_sqli, _, d_sqli = http_req("GET", f"/api/events?search={sqli_q}")
    assert st_sqli == 200 and d_sqli.get("success") is True

    # 6. Pagination check on events, courses, pyqs, community projects
    st_pg, _, d_pg = http_req("GET", "/api/events?page=1&limit=3")
    assert st_pg == 200 and len(d_pg.get("events", [])) <= 3 and d_pg.get("pagination", {}).get("limit") == 3
    st_cp, _, d_cp = http_req("GET", "/api/courses?page=1&limit=2")
    assert st_cp == 200 and len(d_cp.get("courses", [])) <= 2 and d_cp.get("pagination", {}).get("page") == 1
    st_py, _, d_py = http_req("GET", "/api/pyqs?page=1&limit=5")
    assert st_py == 200 and len(d_py.get("papers", [])) <= 5 and d_py.get("pagination", {}).get("limit") == 5

    # 7. Self-service Account Creation + Login + Account Deletion lifecycle
    tmp_email = f"sec_test_{uuid.uuid4().hex[:8]}@devengers.test"
    u = auth.create_or_update_user(tmp_email, "TestUser!2026", role="user", name="Security Test User")
    st_l, h_l, d_l = http_req("POST", "/api/auth/login", body={"email": tmp_email, "password": "TestUser!2026"})
    assert st_l == 200 and d_l.get("success") and d_l.get("token"), (st_l, d_l)
    set_cookie = h_l.get("Set-Cookie", "")
    assert "HttpOnly" in set_cookie and "SameSite=Lax" in set_cookie

    tk = d_l["token"]

    # 7b. Real Server-Side Admin Gate, Public Footer Privacy & NoIndex checks
    import http.client
    parsed_base = urllib.parse.urlparse(BASE_URL)
    def raw_get(req_path, extra_headers=None):
        conn_cls = http.client.HTTPSConnection if parsed_base.scheme == "https" else http.client.HTTPConnection
        c = conn_cls(parsed_base.netloc, timeout=10)
        c.request("GET", req_path, headers=extra_headers or {})
        r = c.getresponse()
        body_s = r.read().decode("utf-8", errors="replace")
        hdrs = {k.lower(): v for k, v in r.getheaders()}
        c.close()
        return r.status, hdrs, body_s

    st_pub, _, pub_html = raw_get("/")
    assert st_pub == 200 and "admin-events.html" not in pub_html and "dvg-studio-k9x2-" not in pub_html, "Public homepage exposed admin URL!"
    assert "Loading today's Problem of the Day" not in pub_html, "Legacy JS placeholder found in homepage HTML"
    assert '<span class="sr-only">Profile</span>' in pub_html, "Missing accessible Profile link text"
    assert pub_html.count(">DEVENGERS<") <= 2, f"Repeated DEVENGERS wordmark detected: {pub_html.count('>DEVENGERS<')}"

    st_idx, hdr_idx, _ = raw_get("/index.html")
    assert st_idx == 301 and hdr_idx.get("location") == "/", (st_idx, hdr_idx)

    st_host, hdr_host, _ = raw_get("/", {"Host": "devengers.org"})
    assert st_host == 301 and hdr_host.get("location") == "https://www.devengers.org/", (st_host, hdr_host)

    st_asset, _, _ = raw_get("/Assets/devengers-logo.png")
    st_legacy_asset, _, _ = raw_get("/Assest/devengers-logo.png")
    assert st_asset == 200 and st_legacy_asset == 200, (st_asset, st_legacy_asset)

    st_old, hdr_old, _ = raw_get("/admin-events.html")
    assert st_old == 404 and "noindex" in hdr_old.get("x-robots-tag", ""), (st_old, hdr_old)

    st_anon, hdr_anon, body_anon = raw_get("/dvg-studio-k9x2-events")
    assert st_anon == 302 and hdr_anon.get("location", "").startswith("/login?redirect="), (st_anon, hdr_anon)
    assert "Admin Events Dashboard" not in body_anon and "noindex" in hdr_anon.get("x-robots-tag", "")

    st_nonadm, hdr_nonadm, body_nonadm = raw_get("/dvg-studio-k9x2-events", {"Cookie": f"devengers_session={tk}"})
    assert st_nonadm == 403 and "Admin Events Dashboard" not in body_nonadm, (st_nonadm, hdr_nonadm)
    assert "noindex" in hdr_nonadm.get("x-robots-tag", "")

    # Verify authenticated admin CAN load the page with noindex headers
    conn_adm = db.get_connection()
    adm_row = conn_adm.execute("SELECT id FROM users WHERE role = 'admin' LIMIT 1").fetchone()
    conn_adm.close()
    if adm_row:
        adm_tk = auth.create_session(adm_row["id"], "admin", ip_address="127.0.0.1")
        try:
            st_ok, hdr_ok, body_ok = raw_get("/dvg-studio-k9x2-events", {"Cookie": f"devengers_session={adm_tk}"})
            assert st_ok == 200 and "Admin Events Dashboard" in body_ok, st_ok
            assert '<meta name="robots" content="noindex, nofollow">' in body_ok
            assert "noindex" in hdr_ok.get("x-robots-tag", "")
        finally:
            auth.delete_session(adm_tk)

    st_del, _, d_del = http_req(
        "DELETE", "/api/user/account",
        body={"confirm": "DELETE"},
        headers={"Authorization": f"Bearer {tk}"}
    )
    assert st_del == 200 and d_del.get("success") is True, (st_del, d_del)

    # Confirm deleted user can no longer authenticate
    st_me, _, d_me = http_req("GET", "/api/auth/me", headers={"Authorization": f"Bearer {tk}"})
    assert st_me == 200 and d_me.get("authenticated") is False

    print("✓ Security & Integration tests passed (Health, CORS, CSRF, RBAC, SQLi, Pagination, Account Deletion)")


def run_load_test(total_requests: int = 40):
    latencies = []
    errors = []

    def worker(idx: int):
        endpoint = "/api/health" if idx % 2 == 0 else "/api/events?page=1&limit=10"
        t0 = time.perf_counter()
        st, _, _ = http_req("GET", endpoint)
        latencies.append((time.perf_counter() - t0) * 1000.0)
        if st != 200:
            errors.append((idx, st))

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(worker, range(total_requests)))

    assert not errors, f"Load test errors: {errors}"
    latencies.sort()
    p95 = latencies[int(len(latencies) * 0.95) - 1]
    assert p95 < 2000, f"p95 latency too high: {p95:.1f}ms"
    print(f"✓ Load test passed ({total_requests} concurrent requests, 0 errors, p95={p95:.1f}ms)")


if __name__ == "__main__":
    run_unit_tests()
    run_security_and_integration_tests()
    run_load_test(40)
    print("ALL UNIT, SECURITY, INTEGRATION, AND LOAD TESTS PASSED!")
