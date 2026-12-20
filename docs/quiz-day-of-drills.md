# Quiz day-of drills

What it does: two numbered end-to-end drills for the exhibition team.
How to run: run both drills on **Preview** before the event; use Production read-only on the day.

All times are **Asia/Colombo**.

## Rules for both drills

- **Preview only.** Preview must use its own Upstash database and its own tokens. Drills never
  touch the Production database or Production tokens.
- **Production on the day is read-only:** health, leaderboard, and Colombo time only. Do not play,
  submit, draw, verify, or redeem against Production during a drill.
- Drill notes record **masked codes only**, for example `****-1234`. Never write a raw claim code
  in notes, chat, logs, or screenshots.
- Never write tokens, keys, or claim codes in notes. Keep them in the password manager or the
  operator UI.
- The scanner remains on `Scanner3D` for hardware. The quiz uses the internet link.
- No CDNs, no heavy dependencies. Demo mode must keep working end to end.
- Do not rename element IDs, message types, or endpoint shapes. Only additive fields are allowed.

## Drill A — Cloud drill

Start at about **:50 Asia/Colombo** so the hour closes within 10 minutes.
Estimated time: **20 minutes**.

| # | Action | Proves | Pass condition |
|---:|---|---|---|
| 1 | On the Preview deployment, open health, leaderboard, and the operator clock. | Preview is reachable and the clock is correct. | Health returns `ok: true`; the leaderboard hour matches the current Asia/Colombo hour. |
| 2 | Play one full round on a phone and submit it. | Quiz load, round token, submit, and Upstash writes work. | The result screen appears and the nickname appears on the Preview leaderboard. |
| 3 | Wait until the Asia/Colombo hour closes at about `:00`. | The real hour boundary is being used; no shortcut changes hour logic. | The operator screen shows the closed hour; a draw before `:00` is refused as still open. |
| 4 | Draw the closed hour with the operator token. Start this drill at about :50 Colombo time so the hour closes within 10 minutes. | Operator authentication and draw creation work. | The response state is `drawn`; no token or raw code is shown in notes or chat. |
| 5 | Confirm the winner screen. | The winner is selected and displayed. | The winner nickname and score match the draw response. |
| 6 | Verify the claim online. | Online claim verification works with the operator token. | The card shows `valid: true` and the winner details. |
| 7 | Redeem the claim online. | Online redemption and the idempotency guard work. | The redeem returns `ok: true`; reloading the claim shows it as redeemed. |
| 8 | Repeat the redeem action from the operator UI. | A repeated action does not create a second redemption. | The claim stays redeemed and the original redemption time is unchanged. |
| 9 | Check drill notes, logs, and the queue file for raw codes. | The team keeps only masked codes. | Only masked codes such as `****-1234` appear; no raw claim code is present. |

## Drill B — Offline drill

Run after Drill A. Estimated time: **20–25 minutes**.

| # | Action | Proves | Pass condition |
|---:|---|---|---|
| 1 | Use a test claim created in Preview or demo mode, never a real winner's code. While Preview is online, sync that test claim into the laptop cache. Record only the nickname, hour, and masked code. | The laptop has a fresh offline reference without storing a raw code in notes. | The sync succeeds and the cache age is fresh. |
| 2 | Start the current hour and submit one player entry on Preview. | The current hour has a live entry before the connection is lost. | The entry appears on the Preview leaderboard. |
| 3 | Disconnect only the laptop's internet link, keeping `Scanner3D` connected. **Ethernet:** unplug the cable, or open **Settings -> Network & internet -> Ethernet** and disable the adapter. **Phone tether:** disable USB tethering on the phone, or unplug the USB cable. Do not disconnect Wi-Fi `Scanner3D`. | The laptop can reach hardware but not the cloud. | `Test-NetConnection 1.1.1.1 -Port 443` fails; `Test-NetConnection 192.168.4.1 -Port 80` succeeds; **Check Network** shows hardware reachable and internet unreachable. |
| 4 | Verify the known-good claim offline. | Local cache verification works without the cloud. | The card shows `Valid` and the decision line is exactly `OK to give the print slot (offline check)`. |
| 5 | Verify an already redeemed, expired, revoked, or redrawn code offline. | The offline check rejects codes that must not be accepted. | The decision line is exactly `Do not give the print slot yet`. |
| 6 | After a stale sync, verify a code that is newer than the cache. Do not sync after the code was issued. | The laptop does not guess about a code it has never seen. | The card shows exactly `Not in the offline cache. It may be newer than the last sync. Retry when online.` |
| 7 | Queue the redeem for the known-good claim. | Offline redeem queuing works and keeps only a masked code. | The queue row shows only `****-1234`; the queue file contains no raw code. |
| 8 | Try to redraw that hour while the redeem is queued. | The queue blocks a conflicting redraw. | The operator sees exactly `A redeem for this hour is queued. Send it before redrawing.` and no redraw is created. |
| 9 | Reconnect the internet link: plug in Ethernet, or re-enable USB tethering. Keep `Scanner3D` connected. | The laptop can return to the cloud without losing hardware access. | Health is reachable again and `Scanner3D` hardware checks still pass. |
| 10 | Let the automatic sync and flush run, or press **Retry queued**. | Queued redeems flush after reconnection. | The queue row becomes **Done** and the cloud shows the claim as redeemed. |
| 11 | Press **Retry queued** again. | A repeated flush is idempotent. | The row stays **Done** and no second redemption appears. |
| 12 | Check drill notes, logs, and `data/quiz_redeem_queue.json` for raw codes. | The team has not leaked a raw code into notes, logs, or the queue file. | Only masked codes such as `****-1234` appear; no raw claim code is present. |

A repeated flush is safe: press Retry queued again; the row stays Done.

## Production smoke check on the day

Production is read-only. Do not run Drill A or Drill B against it.

1. Open `GET /api/quiz/v2/health` and confirm `ok: true`.
2. Open `GET /api/quiz/v2/leaderboard` and confirm the current Asia/Colombo hour.
3. Check the laptop and cloud clocks agree in Asia/Colombo.
4. Do not play, submit, draw, verify, or redeem against Production.
