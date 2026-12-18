import { describe, expect, test } from "vitest";
import vectors from "../../tests/fixtures/claim_normalisation.json";
import { normalizeClaimCode } from "../lib/crockford";
import { claimFingerprint } from "../lib/server/claimCode";

describe("shared claim code normalisation vectors", () => {
  test.each(vectors)("$input -> $normalized", ({ input, normalized }) => {
    expect(normalizeClaimCode(input)).toBe(normalized);
  });

  test("fingerprint ignores dashes, spaces and case", () => {
    const token = "s".repeat(64);
    expect(claimFingerprint("ABCD-1234", token)).toBe(claimFingerprint("abcd 1234", token));
    expect(claimFingerprint("ABCD-1234", token)).toMatch(/^[0-9a-f]{64}$/);
  });
});
