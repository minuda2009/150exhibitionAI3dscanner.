export interface ServerConfig {
  hmacSecret: string;
  claimSecret: string;
  claimHashPepper: string;
  operatorToken: string;
  syncToken: string;
  redisUrl: string;
  redisToken: string;
  drawMode: "operator";
  claimWindowMinutes: number;
  secondsPerQuestion: number;
  roundTtlSeconds: number;
  entryTtlSeconds: number;
  hourTtlSeconds: number;
  claimTtlSeconds: number;
  deviceRatePerMin: number;
  ipRatePerMin: number;
  statusRatePerMin: number;
  now: () => Date;
}

const MIN_SECRET_LENGTH = 32;
const DAY = 24 * 60 * 60;

function required(env: NodeJS.ProcessEnv, name: string): string {
  const value = env[name];
  if (!value) throw new Error(`${name} is required`);
  return value;
}

function secret(env: NodeJS.ProcessEnv, name: string): string {
  const value = required(env, name);
  if (value.length < MIN_SECRET_LENGTH) {
    throw new Error(`${name} must be at least ${MIN_SECRET_LENGTH} characters`);
  }
  return value;
}

function integer(env: NodeJS.ProcessEnv, name: string, fallback: number): number {
  const raw = env[name];
  if (raw === undefined || raw === "") return fallback;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < 1) throw new Error(`${name} must be a positive integer`);
  return value;
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): ServerConfig {
  const hmacSecret = secret(env, "QUIZ_HMAC_SECRET");
  const claimSecret = secret(env, "QUIZ_CLAIM_SECRET");
  const claimHashPepper = secret(env, "QUIZ_CLAIM_HASH_PEPPER");
  if (claimSecret === claimHashPepper) {
    throw new Error("QUIZ_CLAIM_SECRET and QUIZ_CLAIM_HASH_PEPPER must be different");
  }
  const drawMode = env.QUIZ_DRAW_MODE ?? "operator";
  if (drawMode !== "operator") {
    throw new Error("QUIZ_DRAW_MODE must be operator");
  }
  return {
    hmacSecret,
    claimSecret,
    claimHashPepper,
    operatorToken: secret(env, "QUIZ_OPERATOR_TOKEN"),
    syncToken: secret(env, "QUIZ_SYNC_TOKEN"),
    redisUrl: required(env, "UPSTASH_REDIS_REST_URL"),
    redisToken: required(env, "UPSTASH_REDIS_REST_TOKEN"),
    drawMode,
    claimWindowMinutes: integer(env, "QUIZ_CLAIM_WINDOW_MINUTES", 10),
    secondsPerQuestion: integer(env, "QUIZ_SECONDS_PER_QUESTION", 20),
    roundTtlSeconds: 30 * 60,
    entryTtlSeconds: 30 * DAY,
    hourTtlSeconds: 7 * DAY,
    claimTtlSeconds: 30 * DAY,
    deviceRatePerMin: integer(env, "QUIZ_RATE_DEVICE_PER_MIN", 12),
    ipRatePerMin: integer(env, "QUIZ_RATE_IP_PER_MIN", 60),
    statusRatePerMin: integer(env, "QUIZ_RATE_STATUS_PER_MIN", 10),
    now: () => new Date(),
  };
}
