# UI design layer, registration and Google sign-in

## Pages and where they get their data

| Page | Design reference | Backed by |
|---|---|---|
| Login / Register | bull hero design | `/auth/login`, `/auth/register`, `/auth/google`, `/auth/config` |
| Overview | ResearchOps Overview | `/research/reports`, `/documents`, `/experiments`, `/governance/models`, `/execution/*`, `/jobs`, equity curve of the latest run |
| Research Workspace | Research Workspace | `/data/*`, `/documents`, `/research/hypotheses`, `/research/reports` |
| Research Intelligence | Finosent AI analysis | `/research/*`, `/documents/*`, `/ml/*` |
| Experiment Lab | Experiment Lab | `/research/hypotheses`, `/features/versions`, `/experiments*` |
| Strategy & Backtest Lab | Backtest #12 results | `/experiments/{id}/runs/*` (stored equity curve, risk review) |
| RL Strategy Lab | GoodSeed runs/metrics | `/rl/evaluations`, `/rl/evaluations/jobs`, `/jobs` |
| Model Governance | Model Governance | `/governance/models*`, `/audit/events` |
| Paper Execution | Paper trading dashboard | `/execution/accounts*` |
| Feedback & Monitoring | Starwave + Abacus.AI drift | `/feedback/*` |
| Operations & Administration | Operations & Administration | `/operations/summary`, `/users`, `/jobs`, `/instruments`, `/health/ready` |

No screen invents data. Where the design shows something the backend does not store, the page says so
(for example the RL page plots final out-of-sample metrics per run, because per-step training curves are not persisted).

## Google sign-in

1. In Google Cloud Console create an **OAuth client ID** of type *Web application*.
2. Add your site origin(s) (e.g. `http://localhost:5173`, `https://your-domain`) under **Authorized JavaScript origins**.
3. Put the client ID in `.env` as `GOOGLE_CLIENT_ID=...` and restart the API. No client secret is needed: the browser
   returns a signed ID token and the API verifies it (RS256 signature against Google's keys, audience, issuer, expiry and
   `email_verified`).
4. The frontend reads the ID from `GET /api/v1/auth/config`, so nothing is baked into the frontend build.

Account rules: a new Google user gets a Research Analyst account (same as self-registration, and subject to
`ALLOW_SELF_REGISTRATION`). An existing password account is never auto-linked (HTTP 409); this prevents someone pre-registering a
victim's e-mail address. Google accounts cannot sign in with a password.

When `GOOGLE_CLIENT_ID` is empty the Google button is shown disabled and the API returns 503 for `/auth/google`.

## Bull image

`apps/web/src/assets/bull-hero.jpg` is cropped from the supplied design. Replace the file to change it on both the login and
register pages.

## Not done / caveats

- A "Sign in with GitHub" button is not included (only Google was requested).
- "Forgot password" shows guidance only; there is no e-mail reset flow yet.
- `stock-agent-system` code was not used, so no attribution is required. It still has no LICENSE file; ask the author to add one
  before reusing anything from it.
