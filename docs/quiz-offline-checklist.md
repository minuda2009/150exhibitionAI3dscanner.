# Quiz cloud offline checklist

Use this checklist before the exhibition opens and whenever the cloud connection is unstable.

## One-time setup

- Set `quiz.public_url`, `quiz.operator_token`, and `quiz.sync_token` in `config.json` or `config.local.json`.
- The cloud deployment must use the same `sync_token`. The token stays on the laptop and in the cloud environment; the browser never receives it.
- Keep `data/quiz_sync_cache.json` and `data/quiz_redeem_queue.json` out of git. Both are ignored by `.gitignore`.

## Daily start-up

1. Open the Operator screen, then **System**.
2. Check **Cloud sync**. It should say online and show a cache age.
3. If the clock warning appears, fix the laptop clock. The warning means the last sync found more than a two-minute offset from the cloud clock.
4. Draw an hour and confirm the visitor screen shows the winner.
5. Check one known-good claim code. The card should show **Valid** and the decision line should say **OK to give the print slot (offline check)** when the cloud is unreachable.

## During the event

### If the cloud is offline

- **Check code** uses the last synced draw and claim list. The card shows `Offline check · <age>` and a clear decision.
- A valid, unredeemed code shows **OK to give the print slot (offline check)**.
- A redeemed, expired, revoked, or redrawn code shows **Do not give the print slot yet**
- A code that is not in the cache shows: **Not in the offline cache. It may be newer than the last sync. Retry when online.**
- **Redeem code** stores the redeem in the local queue. The queue row shows only a masked code, for example `****-1234`.
- **Redraw** stays disabled for an hour while a redeem for that hour is queued. The backend also rejects that redraw with `409`.

### When the cloud comes back

- The laptop syncs automatically. The queue also flushes automatically.
- Press **Retry queued** to flush immediately.
- A retry uses the same idempotency key and the laptop-time `redeemed_at` captured when the operator accepted the code. The cloud accepts that time only inside the claim window plus two minutes, and only with the operator token.
- If the cloud reports `already_redeemed` with the same idempotency key, the queue row becomes **Done** instead of **Rejected**.
- Use **Dismiss** on done or rejected rows. Done and dismissed rows keep only the masked code; the raw code is removed from the queue file.

## Verification commands

```bash
pytest
cd quiz-web && npm test && npm run typecheck
```

The Python tests cover the offline cache, clock correction, queue deduplication, retry keys, `redeemed_at`, redraw blocking, and the end-to-end sync -> verify -> queue -> flush -> redraw flow. The cloud tests cover the claim window and two-minute tolerance.

## Day-of drills

Run both drills on Preview only, with Preview's own Upstash database and tokens. Production is
read-only on the day: health, leaderboard, and Colombo time. See
[`quiz-day-of-drills.md`](quiz-day-of-drills.md).
