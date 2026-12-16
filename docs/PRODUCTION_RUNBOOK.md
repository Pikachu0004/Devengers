# Devengers Production, Staging, Rollback & Disaster Recovery Runbook

## 1. Environments & Secret Management
- Copy `.env.example` to `.env` locally (never commit `.env`).
- Set production/staging secrets cleanly in Render Dashboard -> Environment:
  - `APP_ENV` (`production` or `staging`)
  - `DEVENGERS_DEV_MODE` (`false`)
  - `JWT_SECRET` (64-char random hex)
  - `REFER_RANK_WEBHOOK_SECRET`
  - `ADMIN_PASSWORD`, `SMTP_USER`, `SMTP_PASSWORD`
  - `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`
- Frontend static config lives on Vercel (`vercel.json`) proxying `/api/*` -> Render backend over HTTPS.

## 2. Staging Environment
- Push feature/staging commits to the `staging` branch:
  - **Render** automatically provisions `devengers-api-staging` (`APP_ENV=staging`, health check `/api/health`) per `render.yaml`.
  - **Vercel** automatically generates an immutable HTTPS Preview URL per branch/PR.
  - **GitHub Actions** (`.github/workflows/ci.yml`) runs compile validation, `security_audit.py`, `test_security_and_unit.py`, and `test_production_readiness.py` before merging to `main`.

## 3. Uptime & Performance Monitoring
- Public health probe: `GET /api/health` (checks SQLite `SELECT 1`, uptime, 4xx/5xx error counts, avg/max latency in ms).
- Admin live telemetry: `GET /api/admin/metrics` (admin authenticated).
- Every JSON API response attaches `X-Response-Time-Ms`.
- Server exceptions write to rotating logs at `backend/logs/devengers.log` (2 MB × 5 files, gitignored).

## 4. Database Backups & Disaster Recovery
- **Create hot snapshot (SQLite `.backup()` + integrity verify + gzip + 14-day retention):**
  ```bash
  python3 backend/backup_db.py
  ```
  Or trigger via Admin API: `POST /api/admin/system/backup`
- **Disaster Recovery / Restore from snapshot (takes automatic pre-restore backup & verifies `PRAGMA integrity_check`):**
  ```bash
  python3 backend/backup_db.py --restore backups/devengers_YYYYMMDD_HHMMSS.db.gz
  ```
- **Target RTO / RPO:** Snapshot restore completes in `< 5 seconds` (RTO < 5 min including service restart); Turso cloud replication + pre-deploy snapshots maintain low RPO.

## 5. Rollback Strategy
1. **Frontend (Vercel):** Open Vercel Dashboard -> Deployments -> select last healthy production deployment -> click **Instant Rollback / Promote** (< 10 seconds, zero rebuild).
2. **Backend (Render):** Open Render Dashboard (`devengers-api`) -> Events -> click **Rollback to prior deploy** (< 30 seconds).
3. **Git Mainline Revert:**
   ```bash
   git revert <bad_commit_sha> --no-edit && git push origin main
   ```
   If schema/data changed, pair with `python3 backend/backup_db.py --restore <pre_deploy_snapshot>`.
