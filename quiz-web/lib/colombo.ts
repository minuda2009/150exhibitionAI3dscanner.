const COLOMBO_TZ = "Asia/Colombo";
// Sri Lanka has used UTC+05:30 with no daylight saving since 2006.
const COLOMBO_OFFSET_MS = 5.5 * 60 * 60 * 1000;

const partsFormatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: COLOMBO_TZ,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  hourCycle: "h23",
});

const timeFormatter = new Intl.DateTimeFormat("en-GB", {
  timeZone: COLOMBO_TZ,
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});

function part(parts: Intl.DateTimeFormatPart[], type: Intl.DateTimeFormatPartTypes): string {
  return parts.find((p) => p.type === type)?.value ?? "";
}

export function colomboHourKey(date: Date): string {
  const parts = partsFormatter.formatToParts(date);
  return `${part(parts, "year")}-${part(parts, "month")}-${part(parts, "day")}T${part(parts, "hour")}`;
}

export function nextColomboHourBoundary(date: Date): Date {
  const localMs = date.getTime() + COLOMBO_OFFSET_MS;
  const nextHourMs = (Math.floor(localMs / 3_600_000) + 1) * 3_600_000;
  return new Date(nextHourMs - COLOMBO_OFFSET_MS);
}

export function formatColomboTime(date: Date): string {
  return timeFormatter.format(date);
}
