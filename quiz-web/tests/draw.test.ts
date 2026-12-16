import { randomInt as cryptoRandomInt } from "node:crypto";
import { describe, expect, it } from "vitest";
import {
  claimWindowEndsAt,
  drawHour,
  firstAttemptPerDevice,
  isRedrawAllowed,
  issueClaimCode,
  pickWinner,
  qualifyEntries,
  redrawHour,
  selectDrawEntries,
} from "../lib/draw";
import type { QuizEntry, RandomInt } from "../lib/types";

function entry(overrides: Partial<QuizEntry> = {}): QuizEntry {
  return {
    entry_id: "entry-1",
    device_id: "device-1",
    nickname: "Player",
    score: 8,
    total: 8,
    submitted_at: "2026-12-15T08:00:00Z",
    hour_key: "2026-12-15T13",
    ...overrides,
  };
}

function seeded(seed: number): RandomInt {
  let state = seed >>> 0;
  return (min, max) => {
    state = (state * 1_664_525 + 1_013_904_223) >>> 0;
    return min + (state % (max - min));
  };
}

describe("entry qualification", () => {
  it("uses 8/8 entries when any exist", () => {
    const result = qualifyEntries([
      entry({ entry_id: "a", score: 8 }),
      entry({ entry_id: "b", score: 7 }),
    ]);
    expect(result.mode).toBe("full_marks");
    expect(result.entries.map((e) => e.entry_id)).toEqual(["a"]);
  });

  it("falls back to the top score when it is at least 6/8", () => {
    const result = qualifyEntries([
      entry({ entry_id: "a", score: 7 }),
      entry({ entry_id: "b", score: 6 }),
      entry({ entry_id: "c", score: 5 }),
    ]);
    expect(result.mode).toBe("top_score");
    expect(result.entries.map((e) => e.entry_id)).toEqual(["a"]);
  });

  it("has no draw below 6/8", () => {
    expect(qualifyEntries([entry({ score: 5 })]).mode).toBe("none");
    expect(qualifyEntries([entry({ score: 0 })]).mode).toBe("none");
    expect(qualifyEntries([]).mode).toBe("none");
  });

  it("never lets a 0/8 player win", () => {
    const result = drawHour({
      hour: "2026-12-15T13",
      allEntries: [entry({ score: 0 })],
      randomInt: () => 0,
      drawnAt: "2026-12-15T09:30:00Z",
      drawnBy: "operator",
    });
    expect(result.mode).toBe("none");
    expect(result.winner).toBeNull();
  });

  it("uses only the first attempt per device", () => {
    const attempts = [
      entry({ entry_id: "first", device_id: "d1", score: 5, submitted_at: "2026-12-15T08:00:00Z" }),
      entry({ entry_id: "second", device_id: "d1", score: 8, submitted_at: "2026-12-15T08:05:00Z" }),
      entry({ entry_id: "other", device_id: "d2", score: 7, submitted_at: "2026-12-15T08:01:00Z" }),
    ];
    const first = firstAttemptPerDevice(attempts);
    expect(first.map((e) => e.entry_id).sort()).toEqual(["first", "other"]);
    const qualified = selectDrawEntries(attempts);
    expect(qualified.mode).toBe("top_score");
    expect(qualified.entries.map((e) => e.entry_id)).toEqual(["other"]);
  });

  it("keeps an 8/8 first attempt even if the replay is lower", () => {
    const attempts = [
      entry({ entry_id: "first", device_id: "d1", score: 8, submitted_at: "2026-12-15T08:00:00Z" }),
      entry({ entry_id: "second", device_id: "d1", score: 5, submitted_at: "2026-12-15T08:05:00Z" }),
    ];
    expect(selectDrawEntries(attempts).entries.map((e) => e.entry_id)).toEqual(["first"]);
  });

  it("allows duplicate nicknames from different devices", () => {
    const result = qualifyEntries([
      entry({ entry_id: "a", device_id: "d1", nickname: "Minuda" }),
      entry({ entry_id: "b", device_id: "d2", nickname: "Minuda" }),
    ]);
    expect(result.entries).toHaveLength(2);
  });
});

describe("draw selection", () => {
  it("only ever picks a real qualified entrant", () => {
    const entries = [
      entry({ entry_id: "a", device_id: "d1" }),
      entry({ entry_id: "b", device_id: "d2" }),
      entry({ entry_id: "c", device_id: "d3" }),
    ];
    for (let i = 0; i < 100; i += 1) {
      const result = drawHour({
        hour: "2026-12-15T13",
        allEntries: entries,
        randomInt: cryptoRandomInt,
        drawnAt: "2026-12-15T09:30:00Z",
        drawnBy: "operator",
      });
      expect(entries).toContain(result.winner);
    }
  });

  it("returns no winner for an hour with no entries", () => {
    const result = drawHour({
      hour: "2026-12-15T13",
      allEntries: [],
      randomInt: () => 0,
      drawnAt: "2026-12-15T09:30:00Z",
      drawnBy: "operator",
    });
    expect(result.winner).toBeNull();
    expect(result.audit.entries_count).toBe(0);
    expect(result.audit.entries).toEqual([]);
  });

  it("excludes no-shows on a redraw", () => {
    const entries = [
      entry({ entry_id: "a", device_id: "d1" }),
      entry({ entry_id: "b", device_id: "d2" }),
      entry({ entry_id: "c", device_id: "d3" }),
    ];
    for (let i = 0; i < 100; i += 1) {
      const result = redrawHour({
        hour: "2026-12-15T13",
        allEntries: entries,
        excludedEntryIds: ["a"],
        randomInt: cryptoRandomInt,
        drawnAt: "2026-12-15T09:40:00Z",
        drawnBy: "operator",
        redrawOf: "draw-1",
      });
      expect(result.winner?.entry_id).not.toBe("a");
    }
  });

  it("has no redraw winner when every entrant is excluded", () => {
    const result = redrawHour({
      hour: "2026-12-15T13",
      allEntries: [entry({ entry_id: "a" })],
      excludedEntryIds: ["a"],
      randomInt: () => 0,
      drawnAt: "2026-12-15T09:40:00Z",
      drawnBy: "operator",
      redrawOf: "draw-1",
    });
    expect(result.mode).toBe("none");
    expect(result.winner).toBeNull();
  });

  it("writes an auditable record without raw device ids", () => {
    const result = drawHour({
      hour: "2026-12-15T13",
      allEntries: [
        entry({ entry_id: "a", device_id: "secret-device", nickname: "Minuda" }),
        entry({ entry_id: "b", device_id: "other-device", nickname: "Nimal" }),
      ],
      randomInt: () => 0,
      drawnAt: "2026-12-15T09:30:00Z",
      drawnBy: "operator",
    });
    expect(result.audit.hour).toBe("2026-12-15T13");
    expect(result.audit.entries_count).toBe(2);
    expect(result.audit.entries.map((e) => e.nickname)).toEqual(["Minuda", "Nimal"]);
    expect(result.audit.entries[0]?.device_id_hash).toMatch(/^[0-9a-f]{64}$/);
    expect(JSON.stringify(result.audit)).not.toContain("secret-device");
    expect(result.audit.winner_nickname).toBe("Minuda");
    expect(result.audit.random_source).toBe("crypto.randomInt");
    expect(result.audit.redraw_of).toBeNull();
  });

  it("picks null from an empty list", () => {
    expect(pickWinner([], () => 0)).toBeNull();
  });

  it("rejects an out-of-range random index", () => {
    expect(() => pickWinner([entry()], () => 5)).toThrow(/out-of-range/);
  });
});

describe("claim window", () => {
  it("allows redraw only after the window and only if not redeemed", () => {
    const drawnAt = "2026-12-15T09:30:00Z";
    expect(claimWindowEndsAt(drawnAt, 10).toISOString()).toBe("2026-12-15T09:40:00.000Z");
    expect(
      isRedrawAllowed({
        drawnAt,
        now: new Date("2026-12-15T09:39:59Z"),
        claimWindowMinutes: 10,
        claimRedeemed: false,
      }),
    ).toBe(false);
    expect(
      isRedrawAllowed({
        drawnAt,
        now: new Date("2026-12-15T09:40:00Z"),
        claimWindowMinutes: 10,
        claimRedeemed: false,
      }),
    ).toBe(true);
    expect(
      isRedrawAllowed({
        drawnAt,
        now: new Date("2026-12-15T09:41:00Z"),
        claimWindowMinutes: 10,
        claimRedeemed: true,
      }),
    ).toBe(false);
  });

  it("issues a code only to a winner", () => {
    expect(issueClaimCode(null, () => "CODE")).toBeNull();
    expect(issueClaimCode(entry(), () => "CODE")).toBe("CODE");
  });
});
