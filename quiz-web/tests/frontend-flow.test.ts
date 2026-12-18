import { describe, expect, test } from "vitest";
import {
  ENTRY_MAX_AGE_MS,
  ENTRY_PREFIX,
  LEADERBOARD_POLL_MS,
  STATUS_POLL_MS,
  claimWindowEnded,
  clearEntry,
  clearLast,
  drawAtMs,
  entryKey,
  isTerminal,
  latestEntry,
  listEntries,
  msUntilDraw,
  pollDelay,
  readEntry,
  readLast,
  shouldPoll,
  statusView,
  submitView,
  wonResultActive,
  writeEntry,
  writeLast,
} from "../public/quizFlow.js";

class MemoryStorage {
  private readonly data = new Map<string, string>();

  get length(): number {
    return this.data.size;
  }

  key(index: number): string | null {
    return [...this.data.keys()][index] ?? null;
  }

  getItem(key: string): string | null {
    return this.data.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    this.data.set(key, String(value));
  }

  removeItem(key: string): void {
    this.data.delete(key);
  }
}

const NOW = Date.parse("2026-01-01T10:00:00.000Z");

function entry(hour: string, drawAt: string, extra: Record<string, unknown> = {}) {
  return {
    hour,
    token: `token-${hour}`,
    drawAt,
    savedAt: NOW,
    ...extra,
  };
}

describe("entry storage", () => {
  test("keys entries by Colombo hour", () => {
    expect(entryKey("2026-01-01T10")).toBe(`${ENTRY_PREFIX}2026-01-01T10`);
  });

  test("writes, reads and clears one hour without touching another", () => {
    const storage = new MemoryStorage();
    const ten = entry("2026-01-01T10", "2026-01-01T10:00:00.000Z");
    const eleven = entry("2026-01-01T11", "2026-01-01T11:00:00.000Z");
    writeEntry(storage, ten);
    writeEntry(storage, eleven);

    expect(readEntry(storage, "2026-01-01T10")?.token).toBe("token-2026-01-01T10");
    clearEntry(storage, "2026-01-01T10");

    expect(readEntry(storage, "2026-01-01T10")).toBeNull();
    expect(readEntry(storage, "2026-01-01T11")?.token).toBe("token-2026-01-01T11");
  });

  test("latestEntry picks the latest draw and drops stale entries", () => {
    const storage = new MemoryStorage();
    writeEntry(storage, entry("2026-01-01T09", "2026-01-01T09:00:00.000Z"));
    writeEntry(storage, entry("2026-01-01T11", "2026-01-01T11:00:00.000Z"));
    writeEntry(storage, entry("2026-01-01T10", "2026-01-01T10:00:00.000Z"));

    expect(latestEntry(storage, NOW)?.hour).toBe("2026-01-01T11");

    const old = entry("2026-01-01T08", "2026-01-01T08:00:00.000Z", {
      savedAt: NOW - ENTRY_MAX_AGE_MS - 1,
    });
    writeEntry(storage, old);
    expect(listEntries(storage, NOW).some((item) => item.hour === "2026-01-01T08")).toBe(false);
  });

  test("keeps a won code until the claim window ends and clears it on request", () => {
    const storage = new MemoryStorage();
    const last = {
      state: "won",
      claimCode: "ABCD-1234",
      claimWindowEndsAt: "2026-01-01T10:10:00.000Z",
      savedAt: NOW,
    };
    writeLast(storage, last);

    expect(readLast(storage, NOW)?.claimCode).toBe("ABCD-1234");
    expect(wonResultActive(last, NOW)).toBe(true);
    expect(claimWindowEnded(last, Date.parse("2026-01-01T10:10:00.000Z"))).toBe(true);
    expect(readLast(storage, Date.parse("2026-01-01T10:10:00.000Z"))).toBeNull();

    writeLast(storage, last);
    clearLast(storage);
    expect(readLast(storage, NOW)).toBeNull();
  });

  test("drops a won code once it is redeemed", () => {
    const storage = new MemoryStorage();
    writeLast(storage, {
      state: "won",
      claimCode: "ABCD-1234",
      claimWindowEndsAt: "2026-01-01T10:10:00.000Z",
      redeemed: true,
      savedAt: NOW,
    });

    expect(readLast(storage, NOW)).toBeNull();
  });

  test("does not restore a lost result or an expired won result", () => {
    const storage = new MemoryStorage();
    writeLast(storage, { state: "lost", savedAt: NOW });
    expect(readLast(storage, NOW)).toBeNull();

    writeLast(storage, { state: "won", claimCode: "ABCD-1234", savedAt: NOW - ENTRY_MAX_AGE_MS - 1 });
    expect(readLast(storage, NOW)).toBeNull();
  });
});

describe("draw timing", () => {
  const pending = entry("2026-01-01T10", "2026-01-01T10:00:00.000Z");

  test("does not poll before draw_at", () => {
    expect(shouldPoll(pending, NOW - 60_000)).toBe(false);
    expect(msUntilDraw(pending, NOW - 60_000)).toBe(60_000);
    expect(shouldPoll(pending, NOW)).toBe(true);
  });

  test("polls immediately when draw_at is missing", () => {
    expect(shouldPoll({ ...pending, drawAt: "" }, NOW)).toBe(true);
    expect(drawAtMs({ ...pending, drawAt: "not-a-date" })).toBe(0);
  });

  test("uses the requested poll intervals", () => {
    expect(STATUS_POLL_MS).toBe(20_000);
    expect(LEADERBOARD_POLL_MS).toBe(30_000);
  });

  test("backs off after status errors", () => {
    expect(pollDelay(0)).toBe(20_000);
    expect(pollDelay(1)).toBe(40_000);
    expect(pollDelay(9)).toBe(60_000);
  });

  test("knows terminal states", () => {
    expect(isTerminal("won")).toBe(true);
    expect(isTerminal("lost")).toBe(true);
    expect(isTerminal("no_draw")).toBe(true);
    expect(isTerminal("pending")).toBe(false);
  });
});

describe("visitor copy", () => {
  test("describes pending and fallback entries", () => {
    const pending = submitView({ state: "pending", draw_at_label: "10:00" });
    expect(pending.title).toBe("You're in the draw for 10:00");
    expect(pending.text).toContain("close this page");
    expect(pending.canPoll).toBe(true);

    const fallback = submitView({ state: "pending_fallback", draw_at_label: "10:00" });
    expect(fallback.text).toContain("Only if nobody gets 8/8");
  });

  test("describes replay and not-qualified results", () => {
    expect(submitView({ state: "replay_not_entered" }).title).toContain("first attempt");
    expect(submitView({ state: "not_qualified" }).text).toContain("6/8");
    expect(submitView({ state: "replay_not_entered" }).canPoll).toBe(false);
  });

  test("shows a pending status before and after draw_at", () => {
    const before = statusView(
      {
        state: "pending",
        draw_at: "2026-01-01T10:00:00.000Z",
        draw_at_label: "10:00",
        entries_count: 2,
      },
      NOW - 60_000,
    );
    expect(before.title).toBe("You're in the draw for 10:00");
    expect(before.text).toContain("Draw at 10:00");
    expect(before.meta).toBe("2 entries so far");

    const after = statusView(
      {
        state: "pending",
        draw_at: "2026-01-01T10:00:00.000Z",
        draw_at_label: "10:00",
        entries_count: 2,
      },
      NOW,
    );
    expect(after.title).toBe("The draw is running");
    expect(after.text).toContain("Keep this page open");
  });

  test("shows a winner code and claim countdown", () => {
    const view = statusView(
      {
        state: "won",
        claim_code: "ABCD-1234",
        claim_window_ends_at: "2026-01-01T10:10:00.000Z",
        entries_count: 3,
      },
      NOW,
    );
    expect(view.kind).toBe("won");
    expect(view.claimCode).toBe("ABCD-1234");
    expect(view.claimWindow).toContain("10 min left");
    expect(view.text).toContain("Prints are paid");
  });

  test("shows redeemed and expired claim windows", () => {
    const redeemed = statusView(
      {
        state: "won",
        claim_code: "ABCD-1234",
        claim_window_ends_at: "2026-01-01T10:10:00.000Z",
        redeemed: true,
        redeemed_at: "2026-01-01T10:04:00.000Z",
      },
      NOW,
    );
    expect(redeemed.claimWindow).toContain("Claimed");

    const expired = statusView(
      {
        state: "won",
        claim_code: "ABCD-1234",
        claim_window_ends_at: "2026-01-01T10:10:00.000Z",
      },
      NOW + 20 * 60_000,
    );
    expect(expired.claimWindow).toContain("ended");
  });

  test("describes a loss, a no-show redraw and a no-draw hour", () => {
    expect(statusView({ state: "lost" }, NOW).text).toContain("Try again next hour");
    expect(statusView({ state: "lost", reason: "no_show" }, NOW).text).toContain("did not claim");
    expect(statusView({ state: "no_draw" }, NOW).title).toBe("No draw this hour");
  });
});
