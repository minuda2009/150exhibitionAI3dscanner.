import { createHash } from "node:crypto";
import { colomboHourKey } from "../colombo";

export function sha256Hex(value: string): string {
  return createHash("sha256").update(value).digest("hex");
}

export function isDeviceId(value: unknown): value is string {
  return typeof value === "string" && /^[A-Za-z0-9_-]{8,128}$/.test(value);
}

export function isEntryToken(value: unknown): value is string {
  return typeof value === "string" && /^[A-Za-z0-9_-]{16,128}$/.test(value);
}

export function isAnswers(value: unknown): value is number[] {
  return (
    Array.isArray(value) &&
    value.length >= 1 &&
    value.length <= 8 &&
    value.every((answer) => Number.isInteger(answer) && answer >= -1 && answer <= 3)
  );
}

export function isHourKey(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}$/.test(value)) return false;
  const [year, month, day, hour] = value.split(/[-T]/).map(Number);
  const date = new Date(Date.UTC(year, month - 1, day, hour) - 5.5 * 60 * 60 * 1000);
  return !Number.isNaN(date.getTime()) && colomboHourKey(date) === value;
}

export function isIdempotencyKey(value: unknown): value is string {
  return typeof value === "string" && /^[A-Za-z0-9:_-]{8,128}$/.test(value);
}

export function parseSince(value: unknown): number {
  if (value === undefined || value === null || value === "") return 0;
  if (typeof value === "number" && Number.isFinite(value)) return Math.max(0, value);
  if (typeof value === "string") {
    const numeric = Number(value);
    if (Number.isFinite(numeric)) return Math.max(0, numeric);
    const parsed = Date.parse(value);
    if (Number.isFinite(parsed)) return Math.max(0, parsed);
  }
  return 0;
}
