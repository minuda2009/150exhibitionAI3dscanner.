import { beforeEach, describe, expect, test } from "vitest";
import { QUESTION_BY_ID } from "../lib/questions";
import type { ServerConfig } from "../lib/server/config";
import {
  handleClaimRedeem,
  handleClaimVerify,
  handleDraw,
  handleDrawStatus,
  handleHealth,
  handleLeaderboard,
  handleRedraw,
  handleRound,
  handleSubmit,
  handleSync,
  type ApiResult,
  type HandlerDeps,
} from "../lib/server/handlers";
import { MemoryQuizStore } from "../lib/server/memoryStore";

const HOUR = "2026-12-15T09";
const HOUR_START = "2026-12-15T03:30:00.000Z";
const AFTER_DRAW = new Date("2026-12-15T04:30:00.000Z");
const AFTER_WINDOW = new Date("2026-12-15T04:41:00.000Z");

const baseConfig: ServerConfig = {
  hmacSecret: "h".repeat(64),
  claimSecret: "c".repeat(64),
  claimHashPepper: "p".repeat(64),
  operatorToken: "o".repeat(64),
  syncToken: "s".repeat(64),
  redisUrl: "http://127.0.0.1:8079",
  redisToken: "test",
  drawMode: "operator",
  claimWindowMinutes: 10,
  secondsPerQuestion: 20,
  roundTtlSeconds: 30 * 60,
  entryTtlSeconds: 30 * 24 * 60 * 60,
  hourTtlSeconds: 7 * 24 * 60 * 60,
  claimTtlSeconds: 30 * 24 * 60 * 60,
  deviceRatePerMin: 12,
  ipRatePerMin: 60,
  statusRatePerMin: 10,
  now: () => new Date(HOUR_START),
};

let now: Date;
let deps: HandlerDeps;

function auth(token = baseConfig.operatorToken): string {
  return `Bearer ${token}`;
}

function expectStatus(result: ApiResult, status: number): void {
  expect(result.status, JSON.stringify(result.body)).toBe(status);
}

async function startRound(deviceId: string, ip = "1.2.3.4"): Promise<ApiResult> {
  return handleRound(deps, { deviceId, ip });
}

function answersFor(round: ApiResult, score: number): number[] {
  const questions = round.body.questions as Array<{ id: number }>;
  return questions.map((question, index) => {
    const source = QUESTION_BY_ID.get(question.id);
    if (!source) throw new Error("missing question");
    return index < score ? source.answer_index : (source.answer_index + 1) % 4;
  });
}

async function submitScore(
  deviceId: string,
  nickname: string,
  score: number,
  ip = "1.2.3.4",
): Promise<ApiResult> {
  const round = await startRound(deviceId, ip);
  expectStatus(round, 200);
  return handleSubmit(deps, {
    token: round.body.token,
    deviceId,
    nickname,
    answers: answersFor(round, score),
    ip,
  });
}

function entryToken(result: ApiResult): string {
  const draw = result.body.draw as Record<string, unknown>;
  expect(typeof draw.entry_token).toBe("string");
  return draw.entry_token as string;
}

async function draw(hour?: string): Promise<ApiResult> {
  return handleDraw(deps, { authorization: auth(), hour });
}

async function status(token: string): Promise<ApiResult> {
  return handleDrawStatus(deps, { entryToken: token });
}

async function claimCodeFor(token: string): Promise<string> {
  const result = await status(token);
  expectStatus(result, 200);
  expect(result.body.state).toBe("won");
  return result.body.claim_code as string;
}

beforeEach(() => {
  now = new Date("2026-12-15T03:35:00.000Z");
  deps = {
    config: { ...baseConfig, now: () => now },
    store: new MemoryQuizStore(() => now.getTime()),
  };
});

describe("rounds and health", () => {
  test("health reports the Colombo hour without secrets", async () => {
    const result = await handleHealth(deps);
    expectStatus(result, 200);
    expect(result.body).toMatchObject({
      ok: true,
      service: "scanner-quiz",
      colombo_hour: HOUR,
      draw_mode: "operator",
      question_count: 8,
    });
    expect(JSON.stringify(result.body)).not.toContain(baseConfig.operatorToken);
  });

  test("round returns 8 questions with a 3/3/2 mix and no answer key", async () => {
    const result = await startRound("device-aaaaaaaa");
    expectStatus(result, 200);
    const questions = result.body.questions as Array<Record<string, unknown>>;
    expect(questions).toHaveLength(8);
    const counts = questions.reduce<Record<string, number>>((acc, question) => {
      const source = QUESTION_BY_ID.get(Number(question.id));
      const difficulty = source?.difficulty ?? "missing";
      acc[difficulty] = (acc[difficulty] ?? 0) + 1;
      return acc;
    }, {});
    expect(counts).toEqual({ easy: 3, medium: 3, hard: 2 });
    for (const question of questions) {
      expect(question).not.toHaveProperty("answer_index");
      expect(question).not.toHaveProperty("explanation");
    }
    expect(result.body.hour).toBe(HOUR);
    expect(result.body.draw_at_label).toBe("10:00");
  });
});

describe("entries and draw states", () => {
  test("8/8 gets pending, then wins with a readable claim code", async () => {
    const submitted = await submitScore("device-aaaaaaaa", "Minuda", 8);
    expectStatus(submitted, 200);
    const drawState = submitted.body.draw as Record<string, unknown>;
    expect(drawState.state).toBe("pending");
    expect(drawState.hour).toBe(HOUR);
    expect(String(drawState.message)).toContain("10:00");
    const token = entryToken(submitted);

    const before = await status(token);
    expectStatus(before, 200);
    expect(before.body.state).toBe("pending");

    now = AFTER_DRAW;
    const drawn = await draw();
    expectStatus(drawn, 200);
    expect(drawn.body.state).toBe("drawn");
    expect(drawn.body.winner_nickname).toBe("Minuda");
    expect(drawn.body).not.toHaveProperty("claim_code");

    const after = await status(token);
    expectStatus(after, 200);
    expect(after.body.state).toBe("won");
    const code = after.body.claim_code as string;
    expect(code).toMatch(/^[0-9A-Z]{4}-[0-9A-Z]{4}$/);
    expect((await status(token)).body.claim_code).toBe(code);
  });

  test("a 7/8 first attempt is pending_fallback and can win when no 8/8 appears", async () => {
    const submitted = await submitScore("device-aaaaaaaa", "Seven", 7);
    const drawState = submitted.body.draw as Record<string, unknown>;
    expect(drawState.state).toBe("pending_fallback");
    expect(drawState.message).toBe("You're in the draw only if nobody gets 8/8 this hour.");
    const token = entryToken(submitted);

    now = AFTER_DRAW;
    const drawn = await draw();
    expectStatus(drawn, 200);
    expect(drawn.body.mode).toBe("top_score");
    expect(drawn.body.winner_nickname).toBe("Seven");
    expect((await status(token)).body.state).toBe("won");
  });

  test("a 7/8 fallback loses when someone else gets 8/8", async () => {
    const seven = await submitScore("device-aaaaaaaa", "Seven", 7);
    const eight = await submitScore("device-bbbbbbbb", "Eight", 8);
    now = AFTER_DRAW;
    const drawn = await draw();
    expectStatus(drawn, 200);
    expect(drawn.body.winner_nickname).toBe("Eight");
    expect((await status(entryToken(seven))).body.state).toBe("lost");
    expect((await status(entryToken(eight))).body.state).toBe("won");
  });

  test("below 6/8 is not qualified and a 0/8 hour has no draw", async () => {
    const five = await submitScore("device-aaaaaaaa", "Five", 5);
    expect((five.body.draw as Record<string, unknown>).state).toBe("not_qualified");
    expect((five.body.draw as Record<string, unknown>).entry_token).toBeUndefined();

    now = AFTER_DRAW;
    const drawn = await draw();
    expectStatus(drawn, 200);
    expect(drawn.body.state).toBe("no_entries");
    expect(drawn.body.mode).toBe("none");
  });

  test("only the first attempt per device per hour counts", async () => {
    const first = await submitScore("device-aaaaaaaa", "FirstFive", 5);
    const second = await submitScore("device-aaaaaaaa", "LaterEight", 8);
    expect((second.body.draw as Record<string, unknown>).state).toBe("replay_not_entered");
    expect((second.body.draw as Record<string, unknown>).entry_token).toBeUndefined();
    expect((first.body.draw as Record<string, unknown>).state).toBe("not_qualified");

    now = AFTER_DRAW;
    const drawn = await draw();
    expect(drawn.body.state).toBe("no_entries");
  });

  test("an early 8/8 is kept even when the same device later scores 5/8", async () => {
    const first = await submitScore("device-aaaaaaaa", "FirstEight", 8);
    const second = await submitScore("device-aaaaaaaa", "LaterFive", 5);
    expect((second.body.draw as Record<string, unknown>).state).toBe("replay_not_entered");

    now = AFTER_DRAW;
    const drawn = await draw();
    expectStatus(drawn, 200);
    expect(drawn.body.winner_nickname).toBe("FirstEight");
    expect((await status(entryToken(first))).body.state).toBe("won");
    const leaderboard = await handleLeaderboard(deps, { hour: HOUR });
    const rows = leaderboard.body.rows as Array<{ nickname: string }>;
    expect(rows.map((row) => row.nickname)).toEqual(["FirstEight", "LaterFive"]);
  });

  test("duplicate nicknames from different devices both enter the draw", async () => {
    const one = await submitScore("device-aaaaaaaa", "Same", 8);
    const two = await submitScore("device-bbbbbbbb", "Same", 8);
    now = AFTER_DRAW;
    const drawn = await draw();
    expectStatus(drawn, 200);
    expect(drawn.body.winner_nickname).toBe("Same");
    const states = await Promise.all([status(entryToken(one)), status(entryToken(two))]);
    expect(states.map((state) => state.body.state).sort()).toEqual(["lost", "won"]);
  });
});

describe("round token protection", () => {
  test("rejects a replayed round token", async () => {
    const round = await startRound("device-aaaaaaaa");
    const answers = answersFor(round, 8);
    const first = await handleSubmit(deps, {
      token: round.body.token,
      deviceId: "device-aaaaaaaa",
      nickname: "Replay",
      answers,
      ip: "1.2.3.4",
    });
    expectStatus(first, 200);
    const second = await handleSubmit(deps, {
      token: round.body.token,
      deviceId: "device-aaaaaaaa",
      nickname: "Replay",
      answers,
      ip: "1.2.3.4",
    });
    expectStatus(second, 409);
    expect(second.body.code).toBe("replay");
  });

  test("rejects a tampered round token", async () => {
    const round = await startRound("device-aaaaaaaa");
    const tampered = `${round.body.token}x`;
    const result = await handleSubmit(deps, {
      token: tampered,
      deviceId: "device-aaaaaaaa",
      nickname: "Tamper",
      answers: answersFor(round, 8),
      ip: "1.2.3.4",
    });
    expectStatus(result, 401);
  });

  test("an invalid nickname does not burn the round token", async () => {
    const round = await startRound("device-aaaaaaaa");
    const rejected = await handleSubmit(deps, {
      token: round.body.token,
      deviceId: "device-aaaaaaaa",
      nickname: "winner",
      answers: answersFor(round, 8),
      ip: "1.2.3.4",
    });
    expectStatus(rejected, 400);
    const accepted = await handleSubmit(deps, {
      token: round.body.token,
      deviceId: "device-aaaaaaaa",
      nickname: "Nimal",
      answers: answersFor(round, 8),
      ip: "1.2.3.4",
    });
    expectStatus(accepted, 200);
    expect((accepted.body.draw as Record<string, unknown>).state).toBe("pending");
  });
});

describe("draw operator flow", () => {
  test("refuses to draw an open hour", async () => {
    const result = await draw(HOUR);
    expectStatus(result, 400);
  });

  test("refuses a malformed hour", async () => {
    const result = await draw("2026-13-99T99");
    expectStatus(result, 400);
  });

  test("records an auditable no-entry draw", async () => {
    now = AFTER_DRAW;
    const result = await draw();
    expectStatus(result, 200);
    expect(result.body.state).toBe("no_entries");
    const history = await deps.store.getDrawHistory(HOUR);
    expect(history).toHaveLength(1);
    expect(history[0]?.mode).toBe("none");
    expect(history[0]?.entries_count).toBe(0);
    expect(history[0]?.drawn_at).toBe(AFTER_DRAW.toISOString());
  });

  test("audit records entries, winner, time and hashed device ids", async () => {
    await submitScore("device-aaaaaaaa", "Alpha", 8);
    await submitScore("device-bbbbbbbb", "Beta", 8);
    now = AFTER_DRAW;
    const result = await draw();
    expectStatus(result, 200);
    const history = await deps.store.getDrawHistory(HOUR);
    const record = history[0];
    expect(record?.mode).toBe("full_marks");
    expect(record?.entries_count).toBe(2);
    expect(record?.entries).toHaveLength(2);
    expect(record?.entries.map((entry) => entry.nickname).sort()).toEqual(["Alpha", "Beta"]);
    for (const entry of record?.entries ?? []) {
      expect(entry.device_id_hash).toMatch(/^[0-9a-f]{64}$/);
      expect(entry.device_id_hash).not.toBe("device-aaaaaaaa");
    }
    expect(record?.random_source).toBe("crypto.randomInt");
    expect(record?.winner_entry_id).toBeTruthy();
    expect(record?.drawn_by).toBe("operator");
    expect(JSON.stringify(record)).not.toContain("claim_code");
  });

  test("a claim code is visible only to the winning entry token", async () => {
    const winner = await submitScore("device-aaaaaaaa", "Champ", 8);
    const loser = await submitScore("device-bbbbbbbb", "Runner", 8);
    now = AFTER_DRAW;
    const drawn = await draw();
    expectStatus(drawn, 200);
    const winnerToken = drawn.body.winner_nickname === "Champ" ? entryToken(winner) : entryToken(loser);
    const loserToken = drawn.body.winner_nickname === "Champ" ? entryToken(loser) : entryToken(winner);
    const winnerState = await status(winnerToken);
    const loserState = await status(loserToken);
    expect(winnerState.body.state).toBe("won");
    expect(loserState.body.state).toBe("lost");
    expect(winnerState.body.claim_code).toBeTruthy();
    expect(loserState.body).not.toHaveProperty("claim_code");
  });
});

describe("claims", () => {
  test("verifies and redeems once, idempotently", async () => {
    const winner = await submitScore("device-aaaaaaaa", "Champ", 8);
    now = AFTER_DRAW;
    await draw();
    const code = await claimCodeFor(entryToken(winner));

    const verify = await handleClaimVerify(deps, { authorization: auth(), code });
    expectStatus(verify, 200);
    expect(verify.body.valid).toBe(true);
    expect(verify.body.nickname).toBe("Champ");
    expect(verify.body.redeemed).toBe(false);

    const redeem = await handleClaimRedeem(deps, {
      authorization: auth(),
      code,
      idempotencyKey: "claim-once-1",
    });
    expectStatus(redeem, 200);
    expect(redeem.body.ok).toBe(true);

    const repeat = await handleClaimRedeem(deps, {
      authorization: auth(),
      code,
      idempotencyKey: "claim-once-1",
    });
    expectStatus(repeat, 200);

    const different = await handleClaimRedeem(deps, {
      authorization: auth(),
      code,
      idempotencyKey: "claim-once-2",
    });
    expectStatus(different, 409);
    expect(different.body.reason).toBe("already_redeemed");

    const after = await handleClaimVerify(deps, { authorization: auth(), code });
    expect(after.body.redeemed).toBe(true);
  });

  test("same idempotency key still succeeds after the claim window", async () => {
    const winner = await submitScore("device-aaaaaaaa", "Champ", 8);
    now = AFTER_DRAW;
    await draw();
    const code = await claimCodeFor(entryToken(winner));
    expectStatus(
      await handleClaimRedeem(deps, { authorization: auth(), code, idempotencyKey: "retry-after-window" }),
      200,
    );
    now = new Date("2026-12-15T06:00:00.000Z");
    const retry = await handleClaimRedeem(deps, {
      authorization: auth(),
      code,
      idempotencyKey: "retry-after-window",
    });
    expectStatus(retry, 200);
    expect(retry.body.redeemed_at).toBe("2026-12-15T04:30:00.000Z");
  });

  test("rejects claim calls without the operator token", async () => {
    const verify = await handleClaimVerify(deps, { authorization: "Bearer wrong", code: "ABCD-EFGH" });
    expectStatus(verify, 401);
    const redeem = await handleClaimRedeem(deps, {
      authorization: "Bearer wrong",
      code: "ABCD-EFGH",
      idempotencyKey: "no-operator-token",
      redeemedAt: "2026-12-15T04:35:00.000Z",
    });
    expectStatus(redeem, 401);
  });

  test.each([
    { label: "inside the window", key: "offline-inside", at: "2026-12-15T04:35:00.000Z", status: 200 },
    { label: "outside the window but inside tolerance", key: "offline-tolerance", at: "2026-12-15T04:41:00.000Z", status: 200 },
    { label: "outside the tolerance", key: "offline-late", at: "2026-12-15T04:43:00.000Z", status: 409 },
  ])("accepts offline redeemed_at $label", async ({ at, status, key }) => {
    const winner = await submitScore("device-aaaaaaaa", "Offline", 8);
    now = AFTER_DRAW;
    await draw();
    const code = await claimCodeFor(entryToken(winner));

    now = new Date("2026-12-15T05:00:00.000Z");
    const result = await handleClaimRedeem(deps, {
      authorization: auth(),
      code,
      idempotencyKey: key,
      redeemedAt: at,
    });
    expectStatus(result, status);
    if (status === 200) {
      expect(result.body.redeemed_at).toBe(at);
    } else {
      expect(result.body.reason).toBe("expired");
    }
  });

  test("double redeem in parallel allows only one redemption", async () => {
    const winner = await submitScore("device-aaaaaaaa", "Champ", 8);
    now = AFTER_DRAW;
    await draw();
    const code = await claimCodeFor(entryToken(winner));
    const results = await Promise.all([
      handleClaimRedeem(deps, { authorization: auth(), code, idempotencyKey: "parallel-1" }),
      handleClaimRedeem(deps, { authorization: auth(), code, idempotencyKey: "parallel-2" }),
    ]);
    expect(results.map((result) => result.status).sort()).toEqual([200, 409]);
  });
});

describe("redraw", () => {
  test("waits for the claim window and excludes the no-show winner", async () => {
    const one = await submitScore("device-aaaaaaaa", "One", 8);
    const two = await submitScore("device-bbbbbbbb", "Two", 8);
    now = AFTER_DRAW;
    const firstDraw = await draw();
    expectStatus(firstDraw, 200);
    const oldWinnerNickname = firstDraw.body.winner_nickname as string;
    const oldWinnerToken = oldWinnerNickname === "One" ? entryToken(one) : entryToken(two);
    const oldCode = await claimCodeFor(oldWinnerToken);

    now = new Date("2026-12-15T04:35:00.000Z");
    const early = await handleRedraw(deps, { authorization: auth(), hour: HOUR });
    expectStatus(early, 409);

    now = AFTER_WINDOW;
    const redrawn = await handleRedraw(deps, { authorization: auth(), hour: HOUR });
    expectStatus(redrawn, 200);
    expect(redrawn.body.winner_nickname).not.toBe(oldWinnerNickname);
    const oldStatus = await status(oldWinnerToken);
    expect(oldStatus.body.state).toBe("lost");
    expect(oldStatus.body.reason).toBe("no_show");
    const oldVerify = await handleClaimVerify(deps, { authorization: auth(), code: oldCode });
    expect(oldVerify.body.valid).toBe(false);
    expect(oldVerify.body.reason).toBe("revoked");

    const newWinnerToken = redrawn.body.winner_nickname === "One" ? entryToken(one) : entryToken(two);
    const newCode = await claimCodeFor(newWinnerToken);
    expect(newCode).not.toBe(oldCode);
  });

  test("refuses to redraw after the claim was redeemed", async () => {
    const winner = await submitScore("device-aaaaaaaa", "Champ", 8);
    now = AFTER_DRAW;
    await draw();
    const code = await claimCodeFor(entryToken(winner));
    expectStatus(
      await handleClaimRedeem(deps, {
        authorization: auth(),
        code,
        idempotencyKey: "redraw-redeemed-1",
      }),
      200,
    );
    now = AFTER_WINDOW;
    const redrawn = await handleRedraw(deps, { authorization: auth(), hour: HOUR });
    expectStatus(redrawn, 409);
  });

  test("two parallel draws for one hour produce one winner", async () => {
    await submitScore("device-aaaaaaaa", "Champ", 8);
    now = AFTER_DRAW;
    const results = await Promise.all([draw(), draw()]);
    expect(results.map((result) => result.status).sort()).toEqual([200, 409]);
  });

  test("two parallel submits from one device keep one draw entry", async () => {
    const roundOne = await startRound("device-aaaaaaaa");
    const roundTwo = await startRound("device-aaaaaaaa");
    const results = await Promise.all([
      handleSubmit(deps, {
        token: roundOne.body.token,
        deviceId: "device-aaaaaaaa",
        nickname: "Race",
        answers: answersFor(roundOne, 8),
        ip: "1.2.3.4",
      }),
      handleSubmit(deps, {
        token: roundTwo.body.token,
        deviceId: "device-aaaaaaaa",
        nickname: "Race",
        answers: answersFor(roundTwo, 8),
        ip: "1.2.3.4",
      }),
    ]);
    expect(results.map((result) => result.status)).toEqual([200, 200]);
    const states = results.map((result) => (result.body.draw as Record<string, unknown>).state).sort();
    expect(states).toEqual(["pending", "replay_not_entered"]);
    now = AFTER_DRAW;
    const drawn = await draw();
    expectStatus(drawn, 200);
    expect(drawn.body.entries_count).toBe(1);
  });
});

describe("rate limits and sync", () => {
  test("limits a device before the IP ceiling", async () => {
    for (let i = 0; i < 12; i += 1) {
      expectStatus(await startRound("device-aaaaaaaa"), 200);
    }
    const limited = await startRound("device-aaaaaaaa");
    expectStatus(limited, 429);
    expect(limited.headers?.["Retry-After"]).toBe("60");
  });

  test("applies the IP ceiling to round and submit but not to health or leaderboard", async () => {
    for (let i = 0; i < 60; i += 1) {
      expectStatus(await startRound(`device-${String(i).padStart(4, "0")}`, "9.9.9.9"), 200);
    }
    expectStatus(await startRound("device-last", "9.9.9.9"), 429);
    for (let i = 0; i < 70; i += 1) {
      expectStatus(await handleHealth(deps), 200);
      expectStatus(await handleLeaderboard(deps, {}), 200);
    }
  });

  test("limits status polling per entry token", async () => {
    const submitted = await submitScore("device-aaaaaaaa", "Poll", 8);
    const token = entryToken(submitted);
    for (let i = 0; i < 10; i += 1) expectStatus(await status(token), 200);
    expectStatus(await status(token), 429);
  });

  test("sync returns claims updated after next_since", async () => {
    const winner = await submitScore("device-aaaaaaaa", "Champ", 8);
    now = AFTER_DRAW;
    await draw();
    const code = await claimCodeFor(entryToken(winner));

    const first = await handleSync(deps, { authorization: `Bearer ${baseConfig.syncToken}`, since: 0 });
    expectStatus(first, 200);
    const since = first.body.next_since as string;

    now = new Date("2026-12-15T04:35:00.000Z");
    expectStatus(
      await handleClaimRedeem(deps, {
        authorization: auth(),
        code,
        idempotencyKey: "sync-update-1",
      }),
      200,
    );

    const second = await handleSync(deps, { authorization: `Bearer ${baseConfig.syncToken}`, since });
    expectStatus(second, 200);
    const claims = second.body.claims as Array<Record<string, unknown>>;
    const updated = claims.find((claim) => claim.hour === HOUR);
    expect(updated?.redeemed_at).toBe("2026-12-15T04:35:00.000Z");
    expect(typeof updated?.claim_fingerprint).toBe("string");
    expect(String(updated?.claim_fingerprint)).toMatch(/^[0-9a-f]{64}$/);
  });

  test("sync returns draws, claims and redemptions with the sync token", async () => {
    const winner = await submitScore("device-aaaaaaaa", "Champ", 8);
    now = AFTER_DRAW;
    await draw();
    const code = await claimCodeFor(entryToken(winner));
    await handleClaimRedeem(deps, { authorization: auth(), code, idempotencyKey: "sync-redeem-1" });
    const sync = await handleSync(deps, { authorization: `Bearer ${baseConfig.syncToken}`, since: 0 });
    expectStatus(sync, 200);
    expect((sync.body.draws as unknown[]).length).toBe(1);
    expect((sync.body.claims as unknown[]).length).toBe(1);
    expect((sync.body.redemptions as unknown[]).length).toBe(1);
    expect(JSON.stringify(sync.body)).not.toContain(code);
    const syncedClaim = (sync.body.claims as Array<Record<string, unknown>>)[0];
    expect(typeof syncedClaim.claim_fingerprint).toBe("string");
    expectStatus(await handleSync(deps, { authorization: "Bearer wrong", since: 0 }), 401);
  });
});
