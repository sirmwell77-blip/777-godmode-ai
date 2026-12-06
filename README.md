# 777 GODMODE AI — deployment starter

This is a deployable first release scaffold. It includes user registration/login, Deriv OAuth 2.0 + PKCE, encrypted token-at-rest storage, partnership-attributed signup routing using the supplied `t=MG9M` token, a paper-trade ledger, outcome reviews, basic statistics, and an admin-only user listing endpoint.

## Important scope
- **Paper mode only.** There is no live order execution endpoint in this release.
- It does not claim a winning rate or guarantee profit.
- Martingale is recorded as a recovery level for simulation; it is not a guarantee of recovery.
- Deriv OAuth proves that a user authorised access to an account. It does **not** prove affiliate attribution. Existing accounts require verification against partner reporting or confirmation from Deriv.
- Only use a verified affiliate ID in `DERIV_AFFILIATE_ID`. Do not assume the two extra codes supplied are affiliate IDs or app IDs.
- Ask Deriv to confirm the app ID and allowed OAuth scopes before production.

## Local run
```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export SESSION_SECRET="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export TOKEN_ENCRYPTION_KEY="$(python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
export COOKIE_SECURE=false
uvicorn app.main:app --reload
```
Open http://127.0.0.1:8000

## Deploy on Render
1. Create a GitHub repository and upload this folder.
2. Sign in to Render and choose **New → Blueprint**; connect the repository and apply `render.yaml`.
3. Create a managed PostgreSQL database. Copy its **Internal Database URL** into the web service's `DATABASE_URL` environment variable. Do not use the free database for production; free databases expire.
4. Render assigns a URL like `https://777-godmode-ai.onrender.com`.
5. In Deriv's registered OAuth app, add the exact callback URL:
   `https://YOUR-RENDER-SERVICE.onrender.com/deriv/callback`
6. Verify `DERIV_APP_ID` against the Deriv dashboard. The value supplied in chat is prefilled but has not been independently verified.
7. Set `DERIV_AFFILIATE_ID` only if Deriv's Partners dashboard confirms the exact affiliate ID.
8. Test signup attribution with a fresh test account and verify the result in the Deriv Partners dashboard.

## Admin bootstrap
For security, public registration never grants admin. After first registration, promote an account through a secure database console:
```sql
UPDATE users SET is_admin=1, partnership_status='verified' WHERE email='YOUR_ADMIN_EMAIL';
```
Only set `partnership_status='verified'` after checking actual partner attribution.

## Production blockers before live trading
- Replace the free web plan with always-on paid compute.
- Use a paid persistent PostgreSQL database, backups and monitoring.
- Add email verification, rate limiting, MFA, audit log, CSRF protection for all state-changing browser actions, and a proper admin approval workflow.
- Complete Deriv OAuth app review and least-privilege scope selection.
- Add market/contract discovery against Deriv's current API schema and test each market/contract combination.
- Build a robust trade execution state machine, idempotency, quote validation, max loss / max stake / max daily drawdown controls, and reconciliation against Deriv contract statements.
- Run extensive out-of-sample backtests and demo forward tests before any live-trading feature is considered.
