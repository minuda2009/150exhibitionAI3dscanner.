import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";
import type { RoundTokenPayload, TokenVerifyResult } from "./types";

const MIN_SECRET_LENGTH = 32;
const MAX_TOKEN_LIFETIME_SECONDS = 3600;

function assertSecret(secret: string): void {
  if (typeof secret !== "string" || secret.length < MIN_SECRET_LENGTH) {
    throw new Error(`QUIZ_HMAC_SECRET must be at least ${MIN_SECRET_LENGTH} characters`);
  }
}

function isRoundTokenPayload(value: unknown): value is RoundTokenPayload {
  if (!value || typeof value !== "object") return false;
  const p = value as Record<string, unknown>;
  if (p.v !== 2) return false;
  if (typeof p.rid !== "string" || p.rid.length < 1 || p.rid.length > 128) return false;
  if (typeof p.nonce !== "string" || p.nonce.length < 1 || p.nonce.length > 128) return false;
  if (!Array.isArray(p.qids) || p.qids.length < 1 || p.qids.length > 64) return false;
  if (!p.qids.every((id) => Number.isInteger(id) && (id as number) > 0)) return false;
  if (new Set(p.qids).size !== p.qids.length) return false;
  if (!Number.isInteger(p.iat) || !Number.isInteger(p.exp)) return false;
  if ((p.iat as number) <= 0 || (p.exp as number) <= (p.iat as number)) return false;
  if ((p.exp as number) - (p.iat as number) > MAX_TOKEN_LIFETIME_SECONDS) return false;
  return true;
}

export function signRoundToken(payload: RoundTokenPayload, secret: string): string {
  assertSecret(secret);
  const body = Buffer.from(JSON.stringify(payload), "utf8").toString("base64url");
  const signature = createHmac("sha256", secret).update(body).digest("base64url");
  return `${body}.${signature}`;
}

export function verifyRoundToken(
  token: string,
  secret: string,
  nowSeconds = Math.floor(Date.now() / 1000),
): TokenVerifyResult {
  assertSecret(secret);
  if (typeof token !== "string") return { ok: false, reason: "malformed" };
  const pieces = token.split(".");
  if (pieces.length !== 2 || !pieces[0] || !pieces[1]) {
    return { ok: false, reason: "malformed" };
  }
  const [body, signature] = pieces;

  let expected: Buffer;
  let provided: Buffer;
  try {
    expected = Buffer.from(
      createHmac("sha256", secret).update(body).digest("base64url"),
      "base64url",
    );
    provided = Buffer.from(signature, "base64url");
  } catch {
    return { ok: false, reason: "malformed" };
  }
  if (provided.length !== expected.length || !timingSafeEqual(provided, expected)) {
    return { ok: false, reason: "bad_signature" };
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(Buffer.from(body, "base64url").toString("utf8"));
  } catch {
    return { ok: false, reason: "malformed" };
  }
  if (!isRoundTokenPayload(parsed)) return { ok: false, reason: "invalid_payload" };
  if (parsed.exp <= nowSeconds) return { ok: false, reason: "expired" };
  if (parsed.iat > nowSeconds + 60) return { ok: false, reason: "not_yet_valid" };
  return { ok: true, payload: parsed };
}

export function randomNonce(bytes = 16): string {
  return randomBytes(bytes).toString("base64url");
}
