import assert from "node:assert/strict";
import { randomBytes, randomInt } from "node:crypto";
import { Redis } from "@upstash/redis";
import { colomboHourKey, nextColomboHourBoundary } from "../lib/colombo.ts";
import { QUESTION_BY_ID } from "../lib/questions.ts";
import { loadConfig } from "../lib/server/config.ts";
import {
  handleClaimRedeem,
  handleClaimVerify,
  handleDraw,
  handleDrawStatus,
  handleRedraw,
  handleRound,
  handleSubmit,
  handleSync,
} from "../lib/server/handlers.ts";
import { UpstashQuizStore } from "../lib/server/redisStore.ts";

const url = process.env.UPSTASH_REDIS_REST_URL;
const token = process.env.UPSTASH_REDIS_REST_TOKEN;
if (!url || !token) {
  console.error(
    "Set UPSTASH_REDIS_REST_URL and UPSTASH_REDIS_REST_TOKEN in quiz-web/.env.local (or the environment) to a free Upstash Redis database.",
  );
  process.exit(2);
}

const env = {
  ...process.env,
  QUIZ_HMAC_SECRET: process.env.QUIZ_HMAC_SECRET || `smoke-hmac-${"h".repeat(48)}`,
  QUIZ_CLAIM_SECRET: process.env.QUIZ_CLAIM_SECRET || `smoke-claim-${"c".repeat(48)}`,
  QUIZ_CLAIM_HASH_PEPPER: process.env.QUIZ_CLAIM_HASH_PEPPER || `smoke-pepper-${"p".repeat(48)}`,
  QUIZ_OPERATOR_TOKEN: process.env.QUIZ_OPERATOR_TOKEN || `smoke-operator-${"o".repeat(48)}`,
  QUIZ_SYNC_TOKEN: process.env.QUIZ_SYNC_TOKEN || `smoke-sync-${"s".repeat(48)}`,
};

const baseConfig = loadConfig(env);
const prefix = `triscan:smoke:${Date.now()}:${randomBytes(4).toString("hex")}`;
const store = new UpstashQuizStore(url, token, prefix);
const redis = new Redis({ url, token });
const checks = [];

const base = new Date(
  Date.now() - (3 + randomInt(0, 24 * 30)) * 3_600_000 - randomInt(0, 50) * 60_000,
);
const hour = colomboHourKey(base);
const drawNow = new Date(nextColomboHourBoundary(base).getTime() + 60_000);
let now = base;
const config = {
  ...baseConfig,
  now: () => now,
  deviceRatePerMin: 1_000,
  ipRatePerMin: 1_000,
  statusRatePerMin: 1_000,
};
const deps = { config, store };
const auth = `Bearer ${config.operatorToken}`;

function answersFor(round, score) {
  return round.body.questions.map((question, index) => {
    const source = QUESTION_BY_ID.get(question.id);
    assert.ok(source, `question ${question.id} is missing`);
    return index < score ? source.answer_index : (source.answer_index + 1) % 4;
  });
}

async function cleanup() {
  const keys = await redis.keys(`${prefix}:*`);
  if (keys.length > 0) await redis.del(...keys);
}

try {
  const device = `smoke-race-${randomBytes(4).toString("hex")}`;
  const roundOne = await handleRound(deps, { deviceId: device, ip: "203.0.113.10" });
  const roundTwo = await handleRound(deps, { deviceId: device, ip: "203.0.113.10" });
  assert.equal(roundOne.status, 200);
  assert.equal(roundTwo.status, 200);

  const [submitOne, submitTwo] = await Promise.all([
    handleSubmit(deps, {
      token: roundOne.body.token,
      deviceId: device,
      nickname: "SmokeRace",
      answers: answersFor(roundOne, 8),
      ip: "203.0.113.10",
    }),
    handleSubmit(deps, {
      token: roundTwo.body.token,
      deviceId: device,
      nickname: "SmokeRace",
      answers: answersFor(roundTwo, 8),
      ip: "203.0.113.10",
    }),
  ]);
  assert.equal(submitOne.status, 200, JSON.stringify(submitOne.body));
  assert.equal(submitTwo.status, 200, JSON.stringify(submitTwo.body));
  const states = [submitOne, submitTwo]
    .map((result) => result.body.draw.state)
    .sort();
  assert.deepEqual(states, ["pending", "replay_not_entered"]);
  const entryToken = [submitOne, submitTwo].find(
    (result) => result.body.draw.state === "pending",
  ).body.draw.entry_token;
  checks.push({
    name: "first-attempt race: two parallel submits from one device",
    result: "one pending, one replay_not_entered",
  });

  const secondDevice = `smoke-second-${randomBytes(4).toString("hex")}`;
  const secondRound = await handleRound(deps, { deviceId: secondDevice, ip: "203.0.113.11" });
  assert.equal(secondRound.status, 200);
  const secondSubmit = await handleSubmit(deps, {
    token: secondRound.body.token,
    deviceId: secondDevice,
    nickname: "SmokeSecond",
    answers: answersFor(secondRound, 8),
    ip: "203.0.113.11",
  });
  assert.equal(secondSubmit.status, 200, JSON.stringify(secondSubmit.body));
  assert.equal(secondSubmit.body.draw.state, "pending");
  const secondToken = secondSubmit.body.draw.entry_token;

  now = drawNow;
  const [drawOne, drawTwo] = await Promise.all([
    handleDraw(deps, { authorization: auth, hour }),
    handleDraw(deps, { authorization: auth, hour }),
  ]);
  assert.deepEqual([drawOne.status, drawTwo.status].sort(), [200, 409]);
  const drawn = drawOne.status === 200 ? drawOne : drawTwo;
  assert.equal(drawn.body.state, "drawn");
  assert.equal(drawn.body.entries_count, 2);
  const oldWinnerNickname = drawn.body.winner_nickname;
  checks.push({
    name: "two parallel draws for the same hour",
    result: "one draw created, one request rejected with 409",
    winner: oldWinnerNickname,
  });

  const firstStatus = await handleDrawStatus(deps, { entryToken });
  const secondStatus = await handleDrawStatus(deps, { entryToken: secondToken });
  assert.equal(firstStatus.status, 200, JSON.stringify(firstStatus.body));
  assert.equal(secondStatus.status, 200, JSON.stringify(secondStatus.body));
  assert.deepEqual(
    [firstStatus.body.state, secondStatus.body.state].sort(),
    ["lost", "won"],
  );
  const oldWinnerToken = firstStatus.body.state === "won" ? entryToken : secondToken;
  const oldLoserToken = firstStatus.body.state === "won" ? secondToken : entryToken;
  const oldCode = firstStatus.body.state === "won" ? firstStatus.body.claim_code : secondStatus.body.claim_code;
  assert.match(oldCode, /^[0-9A-Z]{4}-[0-9A-Z]{4}$/);

  now = new Date(drawNow.getTime() + 11 * 60_000);
  const redrawn = await handleRedraw(deps, { authorization: auth, hour });
  assert.equal(redrawn.status, 200, JSON.stringify(redrawn.body));
  assert.notEqual(redrawn.body.winner_nickname, oldWinnerNickname);
  const oldStatus = await handleDrawStatus(deps, { entryToken: oldWinnerToken });
  assert.equal(oldStatus.body.state, "lost");
  assert.equal(oldStatus.body.reason, "no_show");
  const oldVerify = await handleClaimVerify(deps, { authorization: auth, code: oldCode });
  assert.equal(oldVerify.body.valid, false);
  assert.equal(oldVerify.body.reason, "revoked");
  const newStatus = await handleDrawStatus(deps, { entryToken: oldLoserToken });
  assert.equal(newStatus.body.state, "won");
  const code = newStatus.body.claim_code;
  assert.match(code, /^[0-9A-Z]{4}-[0-9A-Z]{4}$/);
  assert.notEqual(code, oldCode);
  checks.push({
    name: "redraw after the claim window",
    result: "no-show winner excluded, old claim revoked, new winner issued a new code",
  });

  const [redeemOne, redeemTwo] = await Promise.all([
    handleClaimRedeem(deps, {
      authorization: auth,
      code,
      idempotencyKey: "smoke-redeem-one",
    }),
    handleClaimRedeem(deps, {
      authorization: auth,
      code,
      idempotencyKey: "smoke-redeem-two",
    }),
  ]);
  assert.deepEqual([redeemOne.status, redeemTwo.status].sort(), [200, 409]);
  const verify = await handleClaimVerify(deps, { authorization: auth, code });
  assert.equal(verify.body.valid, true);
  assert.equal(verify.body.redeemed, true);
  checks.push({
    name: "double redeem in parallel",
    result: "one redemption, one request rejected with 409",
    claim_code: code,
  });

  const sync = await handleSync(deps, {
    authorization: `Bearer ${config.syncToken}`,
    since: 0,
  });
  assert.equal(sync.status, 200);
  assert.equal(sync.body.draws.length, 2);
  assert.equal(sync.body.claims.length, 2);
  assert.equal(sync.body.redemptions.length, 1);
  assert.equal(JSON.stringify(sync.body).includes(code), false);
  checks.push({
    name: "sync feed",
    result: "two draws, two claim hashes, one redemption; no plaintext code",
  });

  console.log(
    JSON.stringify(
      {
        ok: true,
        database: url.replace(/\/\/.*@/, "//***@"),
        prefix,
        colombo_hour: hour,
        checks,
      },
      null,
      2,
    ),
  );
} catch (error) {
  console.error(error);
  process.exitCode = 1;
} finally {
  await cleanup().catch((error) => {
    console.error("cleanup failed", error);
    process.exitCode = 1;
  });
}
