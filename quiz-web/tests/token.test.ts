import { describe, expect, it } from "vitest";
import { randomNonce, signRoundToken, verifyRoundToken } from "../lib/token";
import type { RoundTokenPayload } from "../lib/types";

const SECRET = "s".repeat(32);
const payload: RoundTokenPayload = {
  v: 2,
  rid: "round-1",
  nonce: "nonce-1",
  qids: [1, 2, 3, 4, 5, 6, 7, 8],
  iat: 1_000,
  exp: 1_300,
};

describe("round tokens", () => {
  it("round-trips a valid token", () => {
    const token = signRoundToken(payload, SECRET);
    const result = verifyRoundToken(token, SECRET, 1_100);
    expect(result).toEqual({ ok: true, payload });
  });

  it("rejects a tampered payload", () => {
    const token = signRoundToken(payload, SECRET);
    const [body, signature] = token.split(".");
    const tampered = `${body.slice(0, -1)}${body.endsWith("A") ? "B" : "A"}.${signature}`;
    expect(verifyRoundToken(tampered, SECRET, 1_100)).toEqual({
      ok: false,
      reason: "bad_signature",
    });
  });

  it("rejects a tampered signature", () => {
    const token = signRoundToken(payload, SECRET);
    const [body, signature] = token.split(".");
    const tampered = `${body}.${signature.slice(0, -1)}${signature.endsWith("A") ? "B" : "A"}`;
    expect(verifyRoundToken(tampered, SECRET, 1_100)).toEqual({
      ok: false,
      reason: "bad_signature",
    });
  });

  it("rejects the wrong secret", () => {
    const token = signRoundToken(payload, SECRET);
    expect(verifyRoundToken(token, "x".repeat(32), 1_100)).toEqual({
      ok: false,
      reason: "bad_signature",
    });
  });

  it("rejects an expired token", () => {
    const token = signRoundToken(payload, SECRET);
    expect(verifyRoundToken(token, SECRET, 1_300)).toEqual({
      ok: false,
      reason: "expired",
    });
  });

  it("rejects a token issued in the future", () => {
    const token = signRoundToken(payload, SECRET);
    expect(verifyRoundToken(token, SECRET, 900)).toEqual({
      ok: false,
      reason: "not_yet_valid",
    });
  });

  it("rejects malformed input", () => {
    expect(verifyRoundToken("not-a-token", SECRET, 1_100)).toEqual({
      ok: false,
      reason: "malformed",
    });
  });

  it("rejects a validly signed but invalid payload", () => {
    const bad = signRoundToken({ ...payload, v: 1 } as unknown as RoundTokenPayload, SECRET);
    expect(verifyRoundToken(bad, SECRET, 1_100)).toEqual({
      ok: false,
      reason: "invalid_payload",
    });
  });

  it("requires a long secret", () => {
    expect(() => signRoundToken(payload, "short")).toThrow(/at least 32/);
  });

  it("creates unique nonces", () => {
    expect(randomNonce()).not.toBe(randomNonce());
  });
});
