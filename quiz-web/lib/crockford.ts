import { createHash, randomInt as nodeRandomInt } from "node:crypto";
import type { RandomInt } from "./types";

export const CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";

export function normalizeClaimCode(code: string): string {
  return String(code ?? "")
    .toUpperCase()
    .replace(/[^0-9A-Z]/g, "")
    .replace(/[IL]/g, "1")
    .replace(/O/g, "0");
}

export function formatClaimCode(code: string): string {
  const normalized = normalizeClaimCode(code);
  return normalized.length === 8
    ? `${normalized.slice(0, 4)}-${normalized.slice(4)}`
    : normalized;
}

export function isValidClaimCode(code: string): boolean {
  const normalized = normalizeClaimCode(code);
  return (
    normalized.length === 8 &&
    Array.from(normalized).every((ch) => CROCKFORD_ALPHABET.includes(ch))
  );
}

export function generateClaimCode(
  randomInt: RandomInt = nodeRandomInt,
  length = 8,
): string {
  let code = "";
  for (let i = 0; i < length; i += 1) {
    const index = randomInt(0, CROCKFORD_ALPHABET.length);
    if (!Number.isInteger(index) || index < 0 || index >= CROCKFORD_ALPHABET.length) {
      throw new Error("randomInt returned an out-of-range index");
    }
    code += CROCKFORD_ALPHABET[index];
  }
  return formatClaimCode(code);
}

export function hashClaimCode(code: string, pepper: string): string {
  return createHash("sha256")
    .update(`${normalizeClaimCode(code)}:${pepper}`)
    .digest("hex");
}
