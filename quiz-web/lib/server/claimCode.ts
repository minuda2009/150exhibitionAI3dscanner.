import { createHmac } from "node:crypto";
import { CROCKFORD_ALPHABET, formatClaimCode, hashClaimCode, normalizeClaimCode } from "../crockford";

export function deriveClaimCode(drawId: string, entryId: string, secret: string): string {
  if (secret.length < 32) throw new Error("QUIZ_CLAIM_SECRET must be at least 32 characters");
  const digest = createHmac("sha256", secret).update(`${drawId}:${entryId}`).digest();
  let code = "";
  for (let i = 0; i < 8; i += 1) {
    code += CROCKFORD_ALPHABET[(digest[i] ?? 0) % CROCKFORD_ALPHABET.length];
  }
  return formatClaimCode(code);
}

export function claimCodeHash(code: string, pepper: string): string {
  return hashClaimCode(code, pepper);
}

export function claimFingerprint(code: string, syncToken: string): string {
  return createHmac("sha256", syncToken)
    .update(`claim:${normalizeClaimCode(code)}`)
    .digest("hex");
}
