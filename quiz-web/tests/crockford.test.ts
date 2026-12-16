import { describe, expect, it } from "vitest";
import {
  CROCKFORD_ALPHABET,
  formatClaimCode,
  generateClaimCode,
  hashClaimCode,
  isValidClaimCode,
  normalizeClaimCode,
} from "../lib/crockford";

describe("claim codes", () => {
  it("generates 8 unambiguous Crockford characters", () => {
    const code = generateClaimCode();
    expect(code).toMatch(/^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$/);
    expect(normalizeClaimCode(code)).toHaveLength(8);
  });

  it("uses the injected random source", () => {
    expect(generateClaimCode(() => 0)).toBe("0000-0000");
    expect(generateClaimCode((min, max) => max - 1)).toBe("ZZZZ-ZZZZ");
  });

  it("normalizes ambiguous characters", () => {
    expect(normalizeClaimCode("O0I1L-234")).toBe("00111234");
    expect(formatClaimCode("abcd-efgh")).toBe("ABCD-EFGH");
  });

  it("rejects characters outside the alphabet", () => {
    expect(isValidClaimCode("ABCD-EFGH")).toBe(true);
    expect(isValidClaimCode("ABCD-EFGU")).toBe(false);
    expect(isValidClaimCode("ABCD-EFG")).toBe(false);
  });

  it("hashes with the pepper and is stable", () => {
    const a = hashClaimCode("ABCD-EFGH", "pepper-one");
    const b = hashClaimCode("abcd efgh", "pepper-one");
    const c = hashClaimCode("ABCD-EFGH", "pepper-two");
    expect(a).toBe(b);
    expect(a).not.toBe(c);
    expect(a).toMatch(/^[0-9a-f]{64}$/);
  });

  it("has no ambiguous letters in the alphabet", () => {
    expect(CROCKFORD_ALPHABET).not.toMatch(/[ILOU]/);
  });
});
