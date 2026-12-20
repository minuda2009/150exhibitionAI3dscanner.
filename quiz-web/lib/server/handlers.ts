import { randomInt as cryptoRandomInt } from "node:crypto";
import {
  colomboHourKey,
  colomboHourLabel,
  colomboHourStart,
  formatColomboTime,
  isColomboHourClosed,
  nextColomboHourBoundary,
  previousColomboHourKey,
} from "../colombo";
import { FULL_MARKS, MIN_TOP_SCORE, drawHour, redrawHour } from "../draw";
import { cleanNickname } from "../nickname";
import { QUESTION_BY_ID, QUESTIONS, QUESTION_COUNT, QUESTION_MIX, pickRound, publicQuestion } from "../questions";
import { randomNonce, signRoundToken, verifyRoundToken } from "../token";
import type { QuizEntry } from "../types";
import { requireBearer } from "./auth";
import { claimCodeHash, claimFingerprint, deriveClaimCode } from "./claimCode";
import type { ServerConfig } from "./config";
import type {
  ClaimRecord,
  DrawRecord,
  EntryRecord,
  LeaderboardRow,
  QuizStore,
} from "./types";
import {
  isAnswers,
  isDeviceId,
  isEntryToken,
  isHourKey,
  isIdempotencyKey,
  parseSince,
  sha256Hex,
} from "./validation";

export interface HandlerDeps {
  config: ServerConfig;
  store: QuizStore;
}

export interface ApiResult {
  status: number;
  body: Record<string, unknown>;
  headers?: Record<string, string>;
}

const COPY_PENDING = "You're in the draw for the 3D print slot! The draw is at {time}. Keep this page open.";
const COPY_PENDING_FALLBACK = "You're in the draw only if nobody gets 8/8 this hour.";
const COPY_NOT_QUALIFIED = "You need at least 6/8 to enter the draw.";
const COPY_REPLAY = "Only your first attempt counts for the draw. This score is on the leaderboard.";

function ok(body: Record<string, unknown>, status = 200): ApiResult {
  return { status, body };
}

function fail(status: number, error: string, extra: Record<string, unknown> = {}): ApiResult {
  return { status, body: { error, ...extra } };
}

function minuteKey(date: Date): number {
  return Math.floor(date.getTime() / 60_000);
}

function withCopy(template: string, time: string): string {
  return template.replace("{time}", time);
}

async function rateLimit(
  deps: HandlerDeps,
  key: string,
  limit: number,
): Promise<ApiResult | null> {
  const count = await deps.store.incrementRate(key, 120);
  if (count <= limit) return null;
  return {
    status: 429,
    body: { error: "Too many requests. Please wait a moment." },
    headers: { "Retry-After": "60" },
  };
}

function deviceRateKey(hash: string, now: Date, action: "round" | "submit"): string {
  return `rate:device:${action}:${hash}:${minuteKey(now)}`;
}

function ipRateKey(ip: string, now: Date): string {
  return `rate:ip:${sha256Hex(ip)}:${minuteKey(now)}`;
}

function statusRateKey(tokenHash: string, now: Date): string {
  return `rate:status:${tokenHash}:${minuteKey(now)}`;
}

function drawAtForHour(hour: string): Date {
  return nextColomboHourBoundary(colomboHourStart(hour));
}

function drawAtForNow(now: Date): Date {
  return nextColomboHourBoundary(now);
}

function toQuizEntry(entry: EntryRecord): QuizEntry {
  return {
    entry_id: entry.entry_id,
    device_id: entry.device_hash,
    nickname: entry.nickname,
    score: entry.score,
    total: entry.total,
    submitted_at: entry.submitted_at,
    hour_key: entry.hour,
  };
}

function drawResponse(draw: DrawRecord): Record<string, unknown> {
  return {
    hour: draw.hour,
    draw_id: draw.draw_id,
    mode: draw.mode,
    entries_count: draw.entries_count,
    entries: draw.entries,
    winner_nickname: draw.winner_nickname,
    winner_score: draw.winner_score,
    winner_submitted_at: draw.winner_submitted_at,
    drawn_at: draw.drawn_at,
    redraw_of: draw.redraw_of,
    claim_window_ends_at: draw.claim_window_ends_at,
    status: draw.status,
  };
}

function newDrawBase(draw: DrawRecord, overrides: Partial<DrawRecord>): DrawRecord {
  return { ...draw, ...overrides };
}

export async function handleHealth(deps: HandlerDeps): Promise<ApiResult> {
  const now = deps.config.now();
  return ok({
    ok: true,
    service: "scanner-quiz",
    server_time: now.toISOString(),
    colombo_hour: colomboHourKey(now),
    draw_mode: deps.config.drawMode,
    question_count: QUESTION_COUNT,
  });
}

export async function handleRound(
  deps: HandlerDeps,
  input: { deviceId: unknown; ip: string },
): Promise<ApiResult> {
  if (!isDeviceId(input.deviceId)) {
    return fail(400, "A valid device_id is required.");
  }
  const now = deps.config.now();
  const hash = sha256Hex(input.deviceId);

  const deviceLimited = await rateLimit(
    deps,
    deviceRateKey(hash, now, "round"),
    deps.config.deviceRatePerMin,
  );
  if (deviceLimited) return deviceLimited;
  const ipLimited = await rateLimit(deps, ipRateKey(input.ip, now), deps.config.ipRatePerMin);
  if (ipLimited) return ipLimited;

  const questions = pickRound(QUESTIONS, QUESTION_MIX, cryptoRandomInt);
  const rid = randomNonce(16);
  const nonce = randomNonce(16);
  const iat = Math.floor(now.getTime() / 1000);
  const exp = iat + deps.config.roundTtlSeconds;
  const token = signRoundToken(
    { v: 2, rid, nonce, qids: questions.map((question) => question.id), iat, exp },
    deps.config.hmacSecret,
  );
  await deps.store.createRound(
    { rid, nonce, qids: questions.map((question) => question.id), iat, exp },
    deps.config.roundTtlSeconds,
  );

  const drawAt = drawAtForNow(now);
  return ok({
    hour: colomboHourKey(now),
    token,
    questions: questions.map(publicQuestion),
    seconds_per_question: deps.config.secondsPerQuestion,
    draw_at: drawAt.toISOString(),
    draw_at_label: formatColomboTime(drawAt),
    expires_at: exp,
  });
}

export async function handleSubmit(
  deps: HandlerDeps,
  input: { token: unknown; deviceId: unknown; nickname: unknown; answers: unknown; ip: string },
): Promise<ApiResult> {
  if (!isDeviceId(input.deviceId)) return fail(400, "A valid device_id is required.");
  if (typeof input.token !== "string" || !input.token) return fail(400, "A round token is required.");
  if (typeof input.nickname !== "string") return fail(400, "A nickname is required.");
  const answers = input.answers;
  if (!isAnswers(answers)) return fail(400, "Answers must be an array of -1 to 3.");

  const now = deps.config.now();
  const hash = sha256Hex(input.deviceId);
  const deviceLimited = await rateLimit(
    deps,
    deviceRateKey(hash, now, "submit"),
    deps.config.deviceRatePerMin,
  );
  if (deviceLimited) return deviceLimited;
  const ipLimited = await rateLimit(deps, ipRateKey(input.ip, now), deps.config.ipRatePerMin);
  if (ipLimited) return ipLimited;

  const verified = verifyRoundToken(
    input.token,
    deps.config.hmacSecret,
    Math.floor(now.getTime() / 1000),
  );
  if (!verified.ok) return fail(401, "This round token is not valid.", { reason: verified.reason });

  const round = await deps.store.getRound(verified.payload.rid);
  if (!round) return fail(401, "This round has expired. Start a new round.");
  if (round.nonce !== verified.payload.nonce || round.qids.join(",") !== verified.payload.qids.join(",")) {
    return fail(401, "This round token does not match the stored round.");
  }

  const cleaned = cleanNickname(input.nickname);
  if (!cleaned.ok) {
    return fail(400, "That nickname is not allowed.", { reason: cleaned.reason });
  }

  const asked = round.qids.map((id) => QUESTION_BY_ID.get(id));
  if (asked.some((question) => !question)) return fail(500, "Question pool is inconsistent.");

  const nonceOk = await deps.store.consumeNonce(round.nonce, deps.config.roundTtlSeconds);
  if (!nonceOk) {
    return fail(409, "This round was already submitted.", { code: "replay" });
  }

  let score = 0;
  const feedback = asked.map((question, index) => {
    const q = question!;
    const chosen = Number.isInteger(answers[index]) ? answers[index] : -1;
    const correct = chosen === q.answer_index;
    if (correct) score += 1;
    return {
      id: q.id,
      question: q.question,
      correct,
      timed_out: chosen < 0,
      correct_index: q.answer_index,
      correct_text: q.options[q.answer_index],
      explanation: q.explanation,
    };
  });

  const hour = colomboHourKey(now);
  const submittedAt = now.toISOString();
  const entryId = randomNonce(16);
  const qualified = score >= MIN_TOP_SCORE;
  const entry: EntryRecord = {
    entry_id: entryId,
    device_hash: hash,
    nickname: cleaned.nickname,
    score,
    total: asked.length,
    submitted_at: submittedAt,
    hour,
    qualified,
    draw_id: null,
    no_show_at: null,
    claim_id: null,
  };

  const registration = await deps.store.registerEntry({
    entry,
    hour,
    deviceHash: hash,
    ttlSeconds: deps.config.entryTtlSeconds,
  });

  const drawAt = drawAtForNow(now);
  const drawAtLabel = formatColomboTime(drawAt);
  const leaderboard = await deps.store.getLeaderboard(hour, 10);
  const draw: Record<string, unknown> = {
    hour,
    draw_at: drawAt.toISOString(),
    draw_at_label: drawAtLabel,
  };

  if (!registration.firstAttempt) {
    draw.state = "replay_not_entered";
    draw.message = COPY_REPLAY;
  } else if (qualified) {
    const entryToken = randomNonce(24);
    await deps.store.saveEntryToken(
      sha256Hex(entryToken),
      entryId,
      deps.config.entryTtlSeconds,
    );
    draw.state = score === FULL_MARKS ? "pending" : "pending_fallback";
    draw.entry_token = entryToken;
    draw.message =
      score === FULL_MARKS
        ? withCopy(COPY_PENDING, drawAtLabel)
        : COPY_PENDING_FALLBACK;
  } else {
    draw.state = "not_qualified";
    draw.message = COPY_NOT_QUALIFIED;
  }

  return ok({
    score,
    total: asked.length,
    feedback,
    leaderboard,
    draw,
  });
}

export async function handleDrawStatus(
  deps: HandlerDeps,
  input: { entryToken: unknown },
): Promise<ApiResult> {
  if (!isEntryToken(input.entryToken)) return fail(400, "A valid entry token is required.");
  const now = deps.config.now();
  const tokenHash = sha256Hex(input.entryToken);
  const limited = await rateLimit(
    deps,
    statusRateKey(tokenHash, now),
    deps.config.statusRatePerMin,
  );
  if (limited) return limited;

  const entryId = await deps.store.getEntryIdByToken(tokenHash);
  if (!entryId) return fail(404, "This entry token is not valid.");
  const entry = await deps.store.getEntry(entryId);
  if (!entry) return fail(404, "This entry is no longer available.");

  const scheduled = drawAtForHour(entry.hour);
  const draw = await deps.store.getDraw(entry.hour);
  if (!draw) {
    return ok({
      state: "pending",
      draw_at: scheduled.toISOString(),
      draw_at_label: formatColomboTime(scheduled),
      entries_count: 0,
    });
  }

  const base = {
    draw_at: draw.drawn_at,
    draw_at_label: formatColomboTime(new Date(draw.drawn_at)),
    entries_count: draw.entries_count,
    winner_nickname: draw.winner_nickname,
  };

  if (draw.winner_entry_id === entryId) {
    const claimCode = deriveClaimCode(draw.draw_id, entryId, deps.config.claimSecret);
    const claim = draw.claim_hash ? await deps.store.getClaim(draw.claim_hash) : null;
    return ok({
      ...base,
      state: "won",
      claim_code: claimCode,
      redeemed: Boolean(claim?.redeemed_at),
      redeemed_at: claim?.redeemed_at ?? null,
      claim_window_ends_at: draw.claim_window_ends_at,
    });
  }

  if (draw.mode === "none") {
    return ok({ ...base, state: "no_draw" });
  }
  return ok({
    ...base,
    state: "lost",
    reason: entry.no_show_at ? "no_show" : null,
  });
}

export async function handleLeaderboard(
  deps: HandlerDeps,
  input: { hour?: unknown },
): Promise<ApiResult> {
  const now = deps.config.now();
  const hour = isHourKey(input.hour) ? input.hour : colomboHourKey(now);
  const rows = await deps.store.getLeaderboard(hour, 15);
  const allTime = await deps.store.getAllTimeLeaderboard(15);
  return ok({
    hour,
    hour_label: colomboHourLabel(hour),
    rows,
    all_time: allTime,
  });
}

export async function handleDraw(
  deps: HandlerDeps,
  input: { authorization: string | undefined; hour?: unknown; actor?: string },
): Promise<ApiResult> {
  if (!requireBearer(deps.config.operatorToken, input.authorization)) {
    return fail(401, "Operator token required.");
  }
  const now = deps.config.now();
  if (input.hour !== undefined && input.hour !== null && !isHourKey(input.hour)) {
    return fail(400, "A valid Colombo hour is required.");
  }
  const hour = isHourKey(input.hour) ? input.hour : previousColomboHourKey(now);
  if (!isColomboHourClosed(hour, now)) {
    return fail(400, "That hour is still open. Draw it after it closes.");
  }

  const lockKey = `lock:draw:${hour}`;
  if (!(await deps.store.acquireLock(lockKey, 30))) {
    return fail(409, "A draw is already running for this hour.");
  }
  try {
    const existing = await deps.store.getDraw(hour);
    if (existing) {
      return fail(409, "A draw already exists for this hour.", { draw: drawResponse(existing) });
    }

    const entries = await deps.store.getHourEntries(hour);
    const result = drawHour({
      hour,
      allEntries: entries.map(toQuizEntry),
      randomInt: cryptoRandomInt,
      drawnAt: now.toISOString(),
      drawnBy: input.actor || "operator",
      total: FULL_MARKS,
    });

    if (!result.winner) {
      const draw: DrawRecord = newDrawBase(result.audit as unknown as DrawRecord, {
        draw_id: randomNonce(16),
        claim_window_ends_at: null,
        claim_id: null,
        claim_hash: null,
        status: "none",
        redrawn_at: null,
      });
      const created = await deps.store.createDraw(hour, draw, deps.config.claimTtlSeconds);
      if (!created.created) {
        return fail(409, "A draw already exists for this hour.", {
          draw: created.existing ? drawResponse(created.existing) : null,
        });
      }
      return ok({ state: "no_entries", ...drawResponse(draw) });
    }

    const drawId = randomNonce(16);
    const claimCode = deriveClaimCode(drawId, result.winner.entry_id, deps.config.claimSecret);
    const codeHash = claimCodeHash(claimCode, deps.config.claimHashPepper);
    const claimId = randomNonce(12);
    const expiresAt = new Date(
      now.getTime() + deps.config.claimWindowMinutes * 60_000,
    ).toISOString();
    const claim: ClaimRecord = {
      claim_id: claimId,
      entry_id: result.winner.entry_id,
      draw_id: drawId,
      hour,
      nickname: result.winner.nickname,
      score: result.winner.score,
      code_hash: codeHash,
      issued_at: now.toISOString(),
      drawn_at: now.toISOString(),
      expires_at: expiresAt,
      redeemed_at: null,
      redeemed_by: null,
      revoked_at: null,
      idempotency_key: null,
    };
    const draw: DrawRecord = newDrawBase(result.audit as unknown as DrawRecord, {
      draw_id: drawId,
      claim_window_ends_at: expiresAt,
      claim_id: claimId,
      claim_hash: codeHash,
      status: "active",
      redrawn_at: null,
    });
    const created = await deps.store.createDraw(hour, draw, deps.config.claimTtlSeconds);
    if (!created.created) {
      return fail(409, "A draw already exists for this hour.", {
        draw: created.existing ? drawResponse(created.existing) : null,
      });
    }
    await deps.store.saveClaim(claim, deps.config.claimTtlSeconds);
    return ok({ state: "drawn", ...drawResponse(draw) });
  } finally {
    await deps.store.releaseLock(lockKey);
  }
}

export async function handleRedraw(
  deps: HandlerDeps,
  input: { authorization: string | undefined; hour?: unknown; actor?: string; reason?: string },
): Promise<ApiResult> {
  if (!requireBearer(deps.config.operatorToken, input.authorization)) {
    return fail(401, "Operator token required.");
  }
  if (!isHourKey(input.hour)) return fail(400, "A closed hour is required.");
  const now = deps.config.now();
  const hour = input.hour;
  if (!isColomboHourClosed(hour, now)) {
    return fail(400, "That hour is still open. Redraw it after it closes.");
  }

  const lockKey = `lock:draw:${hour}`;
  if (!(await deps.store.acquireLock(lockKey, 30))) {
    return fail(409, "A draw is already running for this hour.");
  }
  try {
    const current = await deps.store.getDraw(hour);
    if (!current) return fail(404, "No draw exists for this hour.");
    if (current.status !== "active" || !current.winner_entry_id) {
      return fail(409, "This hour has no active winner to redraw.");
    }
    const windowEnd = current.claim_window_ends_at
      ? Date.parse(current.claim_window_ends_at)
      : Number.NaN;
    if (!Number.isFinite(windowEnd) || now.getTime() < windowEnd) {
      return fail(409, "The claim window has not ended yet.");
    }
    const claim = current.claim_hash
      ? await deps.store.getClaim(current.claim_hash)
      : null;
    if (claim?.redeemed_at) return fail(409, "The winner already redeemed the claim code.");

    const excluded = new Set(current.excluded_entry_ids);
    excluded.add(current.winner_entry_id);
    const entries = await deps.store.getHourEntries(hour);
    const result = redrawHour({
      hour,
      allEntries: entries.map(toQuizEntry),
      excludedEntryIds: [...excluded],
      randomInt: cryptoRandomInt,
      drawnAt: now.toISOString(),
      drawnBy: input.actor || "operator",
      redrawOf: current.draw_id,
      total: FULL_MARKS,
    });

    if (current.claim_hash) {
      await deps.store.revokeClaim(current.claim_hash, now.toISOString());
    }
    await deps.store.markEntryNoShow(current.winner_entry_id, now.toISOString());

    const previous: DrawRecord = {
      ...current,
      status: "redrawn",
      redrawn_at: now.toISOString(),
    };

    if (!result.winner) {
      const next: DrawRecord = newDrawBase(result.audit as unknown as DrawRecord, {
        draw_id: randomNonce(16),
        claim_window_ends_at: null,
        claim_id: null,
        claim_hash: null,
        status: "none",
        redrawn_at: null,
      });
      const replaced = await deps.store.replaceDraw(
        hour,
        current.draw_id,
        previous,
        next,
        deps.config.claimTtlSeconds,
      );
      if (!replaced) return fail(409, "The draw changed while the redraw was running.");
      return ok({ state: "no_entries", ...drawResponse(next) });
    }

    const drawId = randomNonce(16);
    const claimCode = deriveClaimCode(drawId, result.winner.entry_id, deps.config.claimSecret);
    const codeHash = claimCodeHash(claimCode, deps.config.claimHashPepper);
    const claimId = randomNonce(12);
    const expiresAt = new Date(
      now.getTime() + deps.config.claimWindowMinutes * 60_000,
    ).toISOString();
    const newClaim: ClaimRecord = {
      claim_id: claimId,
      entry_id: result.winner.entry_id,
      draw_id: drawId,
      hour,
      nickname: result.winner.nickname,
      score: result.winner.score,
      code_hash: codeHash,
      issued_at: now.toISOString(),
      drawn_at: now.toISOString(),
      expires_at: expiresAt,
      redeemed_at: null,
      redeemed_by: null,
      revoked_at: null,
      idempotency_key: null,
    };
    const next: DrawRecord = newDrawBase(result.audit as unknown as DrawRecord, {
      draw_id: drawId,
      claim_window_ends_at: expiresAt,
      claim_id: claimId,
      claim_hash: codeHash,
      status: "active",
      redrawn_at: null,
    });
    const replaced = await deps.store.replaceDraw(
      hour,
      current.draw_id,
      previous,
      next,
      deps.config.claimTtlSeconds,
    );
    if (!replaced) return fail(409, "The draw changed while the redraw was running.");
    await deps.store.saveClaim(newClaim, deps.config.claimTtlSeconds);
    return ok({ state: "drawn", ...drawResponse(next) });
  } finally {
    await deps.store.releaseLock(lockKey);
  }
}

export async function handleClaimVerify(
  deps: HandlerDeps,
  input: { authorization: string | undefined; code: unknown },
): Promise<ApiResult> {
  if (!requireBearer(deps.config.operatorToken, input.authorization)) {
    return fail(401, "Operator token required.");
  }
  if (typeof input.code !== "string" || !input.code.trim()) {
    return fail(400, "A claim code is required.");
  }
  const hash = claimCodeHash(input.code, deps.config.claimHashPepper);
  const claim = await deps.store.getClaim(hash);
  if (!claim) return ok({ valid: false, reason: "not_found" });
  const base = {
    nickname: claim.nickname,
    score: claim.score,
    hour: claim.hour,
    drawn_at: claim.drawn_at,
    issued_at: claim.issued_at,
    redeemed: Boolean(claim.redeemed_at),
    redeemed_at: claim.redeemed_at,
    claim_id: claim.claim_id,
  };
  if (claim.revoked_at) {
    return ok({ valid: false, reason: "revoked", revoked_at: claim.revoked_at, ...base });
  }
  return ok({ valid: true, ...base });
}

export async function handleClaimRedeem(
  deps: HandlerDeps,
  input: {
    authorization: string | undefined;
    code: unknown;
    idempotencyKey: unknown;
    redeemedAt?: unknown;
    actor?: string;
  },
): Promise<ApiResult> {
  if (!requireBearer(deps.config.operatorToken, input.authorization)) {
    return fail(401, "Operator token required.");
  }
  if (typeof input.code !== "string" || !input.code.trim()) {
    return fail(400, "A claim code is required.");
  }
  if (!isIdempotencyKey(input.idempotencyKey)) {
    return fail(400, "A valid idempotency_key is required.");
  }
  const now = deps.config.now();
  let redeemedAt = now;
  if (input.redeemedAt !== undefined && input.redeemedAt !== null && input.redeemedAt !== "") {
    if (typeof input.redeemedAt !== "string") return fail(400, "A valid redeemed_at is required.");
    redeemedAt = new Date(input.redeemedAt);
    if (!Number.isFinite(redeemedAt.getTime())) return fail(400, "A valid redeemed_at is required.");
  }
  const hash = claimCodeHash(input.code, deps.config.claimHashPepper);
  const existing = await deps.store.getClaim(hash);
  if (!existing) return fail(404, "Claim code not found.", { reason: "missing" });
  if (existing.redeemed_at) {
    const sameKey = existing.idempotency_key === input.idempotencyKey;
    if (sameKey) {
      return ok({
        ok: true,
        claim_id: existing.claim_id,
        nickname: existing.nickname,
        score: existing.score,
        hour: existing.hour,
        redeemed_at: existing.redeemed_at,
      });
    }
    return fail(409, "Claim code cannot be redeemed.", {
      reason: "already_redeemed",
      same_idempotency_key: false,
      claim: {
        nickname: existing.nickname,
        score: existing.score,
        hour: existing.hour,
        redeemed_at: existing.redeemed_at,
        redeemed_by: existing.redeemed_by,
      },
    });
  }

  const windowEnd = Date.parse(existing.expires_at);
  const toleranceMs = 2 * 60_000;
  if (
    Number.isFinite(windowEnd) &&
    (redeemedAt.getTime() < Date.parse(existing.issued_at) || redeemedAt.getTime() > windowEnd + toleranceMs)
  ) {
    return fail(409, "The claim window has ended.", { reason: "expired" });
  }

  const lockKey = `lock:draw:${existing.hour}`;
  if (!(await deps.store.acquireLock(lockKey, 30))) {
    return fail(409, "A draw or claim is being processed for this hour.", { reason: "locked" });
  }
  try {
    const result = await deps.store.redeemClaim(
      hash,
      {
        at: redeemedAt.toISOString(),
        by: input.actor || "operator",
        idempotencyKey: input.idempotencyKey,
      },
      deps.config.claimTtlSeconds,
    );
    if (!result.ok) {
      const status = result.reason === "missing" ? 404 : 409;
      return fail(status, result.reason === "missing" ? "Claim code not found." : "Claim code cannot be redeemed.", {
        reason: result.reason,
        same_idempotency_key: Boolean(
          result.claim?.idempotency_key && result.claim.idempotency_key === input.idempotencyKey,
        ),
        claim: result.claim
          ? {
              nickname: result.claim.nickname,
              score: result.claim.score,
              hour: result.claim.hour,
              redeemed_at: result.claim.redeemed_at,
              redeemed_by: result.claim.redeemed_by,
            }
          : null,
      });
    }
    return ok({
      ok: true,
      claim_id: result.claim?.claim_id,
      nickname: result.claim?.nickname,
      score: result.claim?.score,
      hour: result.claim?.hour,
      redeemed_at: result.claim?.redeemed_at,
    });
  } finally {
    await deps.store.releaseLock(lockKey);
  }
}

export async function handleSync(
  deps: HandlerDeps,
  input: { authorization: string | undefined; since?: unknown },
): Promise<ApiResult> {
  if (!requireBearer(deps.config.syncToken, input.authorization)) {
    return fail(401, "Sync token required.");
  }
  const now = deps.config.now();
  const sinceMs = parseSince(input.since);
  const from = Math.max(0, sinceMs - 5 * 60_000);
  const [draws, claims, redemptions] = await Promise.all([
    deps.store.listDrawsSince(from),
    deps.store.listClaimsSince(from),
    deps.store.listRedemptionsSince(from),
  ]);
  const withFingerprint = (claim: ClaimRecord): ClaimRecord & { claim_fingerprint: string } => ({
    ...claim,
    claim_fingerprint: claimFingerprint(
      deriveClaimCode(claim.draw_id, claim.entry_id, deps.config.claimSecret),
      deps.config.syncToken,
    ),
  });
  return ok({
    server_time: now.toISOString(),
    next_since: now.toISOString(),
    draws,
    claims: claims.map(withFingerprint),
    redemptions: redemptions.map(withFingerprint),
  });
}
