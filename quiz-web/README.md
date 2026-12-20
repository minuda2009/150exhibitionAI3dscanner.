# Scanner Quiz Web

What it does: serves the cloud quiz API and static quiz page for the 3D scanner exhibition.
How to run: install, set environment variables locally, test, then deploy with Vercel.

All displayed times and hour boundaries are **Asia/Colombo**. The scanner is offline-first: the
laptop keeps a local cache, can verify a claim without the cloud, queues a redeem, and flushes it
when the cloud returns. This guide does not change scanner laser safety: the watchdog, one laser
at a time, all-off on stop and exit, and the door switch remain in force.

## Safety and scope

- **Drills run on Preview only.** Preview must use its own Upstash database and its own tokens.
  Drills never touch the Production database or Production tokens.
- **Production gets a read-only smoke check only on the day:** health, leaderboard, and Colombo
  time. Do not play, submit, draw, verify, or redeem against Production during drills.
- Windows is the target. Use PowerShell or Command Prompt.
- No CDNs and no heavy dependencies. The quiz page is served by the deployment.
- Demo mode must keep working end to end; this guide does not change it.
- Do not rename element IDs, message types, or endpoint shapes. Only additive fields are allowed.
- Never put tokens, keys, or claim codes in this README, drill notes, logs, screenshots, or chat.

## Prerequisites

- Node.js 18+ and npm.
- A free Upstash Redis database for Preview.
- A separate Upstash Redis database for Production.
- A Vercel account and the Vercel CLI, or access to the Vercel dashboard.

## Local setup

```powershell
cd quiz-web
npm install
Copy-Item .env.example .env.local
```

Fill `.env.local` with the Preview values from your password manager. Do not commit it; it is
gitignored. Then run:

```powershell
npm test
npm run typecheck
npm run smoke:upstash
npm run check:questions
```

`npm run smoke:upstash` needs `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` in
`.env.local` or the environment.

## Environment variables

Every variable is listed by name only. `none` means the value has no safe default and must be
provided. All secrets must be at least 32 characters.

| Name | Default | Purpose |
|---|---|---|
| `UPSTASH_REDIS_REST_URL` | `none` | Upstash Redis REST endpoint used by the API. |
| `UPSTASH_REDIS_REST_TOKEN` | `none` | Upstash Redis REST token used by the API. |
| `QUIZ_HMAC_SECRET` | `none` | Signs and verifies round tokens. |
| `QUIZ_CLAIM_SECRET` | `none` | Derives claim codes for a draw winner. |
| `QUIZ_CLAIM_HASH_PEPPER` | `none` | Hashes claim codes at rest; must differ from `QUIZ_CLAIM_SECRET`. |
| `QUIZ_OPERATOR_TOKEN` | `none` | Bearer token for draw, redraw, claim verify, and claim redeem. |
| `QUIZ_SYNC_TOKEN` | `none` | Bearer token for laptop-to-cloud sync. |
| `QUIZ_DRAW_MODE` | `operator` | Draw mode; only `operator` is accepted. |
| `QUIZ_CLAIM_WINDOW_MINUTES` | `10` | Minutes allowed to redeem after a draw. |
| `QUIZ_SECONDS_PER_QUESTION` | `20` | Seconds allowed per quiz question. |
| `QUIZ_RATE_DEVICE_PER_MIN` | `12` | Per-device requests per minute. |
| `QUIZ_RATE_IP_PER_MIN` | `60` | Per-IP requests per minute. |
| `QUIZ_RATE_STATUS_PER_MIN` | `10` | Per-entry status polls per minute. |

### What must differ between Preview and Production

These values must be different in Preview and Production:

- `UPSTASH_REDIS_REST_URL`
- `UPSTASH_REDIS_REST_TOKEN`
- `QUIZ_HMAC_SECRET`
- `QUIZ_CLAIM_SECRET`
- `QUIZ_CLAIM_HASH_PEPPER`
- `QUIZ_OPERATOR_TOKEN`
- `QUIZ_SYNC_TOKEN`

Use a separate Upstash database for each environment. `QUIZ_DRAW_MODE` stays `operator`.
The numeric limits may differ if the team deliberately tests different values, but keep the
documented defaults unless there is a reason to change them.

## Upstash

1. Create a free Upstash Redis database for Preview.
2. Create a second, separate free database for Production.
3. Copy each database's REST URL and REST token into the matching Vercel environment.
4. Run `npm run smoke:upstash` locally against Preview.
5. Do not point Preview at the Production database. Do not run drills against Production.

The browser never receives Upstash values. Only the Vercel server functions use them.

## Vercel deploy

1. From `quiz-web`, link the project with `npx vercel`.
2. Add every variable above in **Project Settings -> Environment Variables** for Production,
   Preview, and Development as appropriate. Values are entered in Vercel only; they are never
   written in this repository.
3. Deploy Preview with `npx vercel`.
4. Deploy Production with `npx vercel --prod` after Preview checks pass.
5. Set the production domain and confirm `GET /api/quiz/v2/health` returns `ok: true`.
6. Confirm `GET /api/quiz/v2/leaderboard` returns the expected Colombo hour.
7. Run the Upstash smoke check against the deployed Preview environment.
8. Redeploy after changing any environment variable.

API base: `/api/quiz/v2/*`. Do not change endpoint paths or response shapes.

## Operator token handling

- Cloud side: `QUIZ_OPERATOR_TOKEN`.
- Laptop side: `quiz.operator_token` in `config.local.json`, or the equivalent environment
  variable.
- The token is sent as a Bearer token for draw, redraw, claim verify, and claim redeem.
- `QUIZ_SYNC_TOKEN` is separate and is used only for laptop-to-cloud sync.
- The browser never receives operator or sync tokens. Public config strips them.
- Never log, print, paste, or commit tokens or claim codes.
- Claim codes stay in the operator UI. Queue rows and drill notes use masked codes only, for
  example `****-1234`.

### Rotate a token

1. Generate a new random value of at least 32 characters in your password manager.
2. Update it in Vercel for the affected environment.
3. Update the laptop's local config if it is the operator or sync token.
4. Redeploy.
5. Confirm the old value no longer authenticates.
6. Never put either value in chat, a report, or a commit.

### Secret hygiene check

Use an untracked file outside the repository. Fill it from the password manager; never paste the
values into chat.

```powershell
$old = Join-Path $env:TEMP "old-secret-values.txt"
# Fill $old from the password manager, then run:
if (git grep -F -q -f $old) {
  Write-Output "FAIL: an old value is present in tracked files"
} else {
  Write-Output "PASS: no old value is present in tracked files"
}
Remove-Item $old
```

`git grep -F -q -f <untracked file>` prints no values. Do not replace it with a pattern that hints
at an old value.

## Day-of drills

Drills run on Preview only. Production is checked read-only on the day: health, leaderboard, and
Colombo time.

- **Drill A, cloud drill:** start at about **:50 Asia/Colombo** so the hour closes within 10
  minutes. Estimate: **20 minutes**.
- **Drill B, offline drill:** estimate: **20–25 minutes**.

See [day-of drills](../docs/quiz-day-of-drills.md) and the
[offline checklist](../docs/quiz-offline-checklist.md).

## Troubleshooting

- **Health fails:** check the Vercel deployment and the Preview environment variables.
- **Upstash smoke fails:** confirm the REST URL and token belong to the Preview database.
- **Draw says the hour is still open:** wait for the real Asia/Colombo hour boundary. There is no
  shortcut that changes hour logic.
- **Laptop shows offline cache:** this is expected during Drill B. Reconnect the internet link
  while keeping `Scanner3D` connected.
- **Queue does not flush:** press **Retry queued**; confirm the cloud is reachable and the queue
  row becomes **Done**.
