import { describe, expect, it } from "vitest";
import {
  colomboHourKey,
  formatColomboTime,
  nextColomboHourBoundary,
} from "../lib/colombo";

describe("Colombo time", () => {
  it("uses the Colombo date at 23:29 local", () => {
    expect(colomboHourKey(new Date("2026-12-15T18:29:00Z"))).toBe("2026-12-15T23");
  });

  it("rolls to the next Colombo day at 18:30 UTC", () => {
    expect(colomboHourKey(new Date("2026-12-15T18:30:00Z"))).toBe("2026-12-16T00");
  });

  it("puts a 14:05 Colombo submission in the 15:00 draw", () => {
    const submitted = new Date("2026-12-15T08:35:00Z");
    expect(nextColomboHourBoundary(submitted).toISOString()).toBe(
      "2026-12-15T09:30:00.000Z",
    );
  });

  it("does not draw the same hour twice", () => {
    const atBoundary = new Date("2026-12-15T09:30:00Z");
    expect(nextColomboHourBoundary(atBoundary).toISOString()).toBe(
      "2026-12-15T10:30:00.000Z",
    );
  });

  it("formats a Colombo draw time", () => {
    expect(formatColomboTime(new Date("2026-12-15T09:30:00Z"))).toBe("15:00");
  });
});
