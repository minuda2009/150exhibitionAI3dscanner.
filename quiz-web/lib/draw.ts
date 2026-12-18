import { createHash } from "node:crypto";
import type {
  AuditEntry,
  DrawAudit,
  DrawResult,
  Qualification,
  QuizEntry,
  RandomInt,
} from "./types";

export const FULL_MARKS = 8;
export const MIN_TOP_SCORE = 6;

function compareEntries(a: QuizEntry, b: QuizEntry): number {
  return a.submitted_at.localeCompare(b.submitted_at) || a.entry_id.localeCompare(b.entry_id);
}

export function firstAttemptPerDevice(entries: readonly QuizEntry[]): QuizEntry[] {
  const seen = new Set<string>();
  const first: QuizEntry[] = [];
  for (const entry of [...entries].sort(compareEntries)) {
    if (seen.has(entry.device_id)) continue;
    seen.add(entry.device_id);
    first.push(entry);
  }
  return first;
}

export function qualifyEntries(
  entries: readonly QuizEntry[],
  total = FULL_MARKS,
): Qualification {
  const fullMarks = entries.filter((entry) => entry.score === total);
  if (fullMarks.length > 0) {
    return { mode: "full_marks", entries: fullMarks, top_score: total, total };
  }
  const topScore = entries.reduce((best, entry) => Math.max(best, entry.score), -1);
  if (topScore >= MIN_TOP_SCORE) {
    return {
      mode: "top_score",
      entries: entries.filter((entry) => entry.score === topScore),
      top_score: topScore,
      total,
    };
  }
  return { mode: "none", entries: [], top_score: Math.max(topScore, 0), total };
}

export function selectDrawEntries(
  allEntries: readonly QuizEntry[],
  total = FULL_MARKS,
): Qualification {
  return qualifyEntries(firstAttemptPerDevice(allEntries), total);
}

export function pickWinner(
  entries: readonly QuizEntry[],
  randomInt: RandomInt,
): QuizEntry | null {
  if (entries.length === 0) return null;
  const index = randomInt(0, entries.length);
  if (!Number.isInteger(index) || index < 0 || index >= entries.length) {
    throw new Error("randomInt returned an out-of-range index");
  }
  return entries[index] ?? null;
}

function auditEntry(entry: QuizEntry): AuditEntry {
  return {
    entry_id: entry.entry_id,
    nickname: entry.nickname,
    score: entry.score,
    total: entry.total,
    submitted_at: entry.submitted_at,
    device_id_hash: createHash("sha256").update(entry.device_id).digest("hex"),
  };
}

function buildAudit(params: {
  hour: string;
  qualification: Qualification;
  winner: QuizEntry | null;
  randomIndex: number | null;
  drawnAt: string;
  drawnBy: string;
  redrawOf: string | null;
  excludedEntryIds: string[];
}): DrawAudit {
  const { qualification, winner } = params;
  return {
    hour: params.hour,
    mode: qualification.mode,
    entries_count: qualification.entries.length,
    entries: qualification.entries.map(auditEntry),
    winner_entry_id: winner?.entry_id ?? null,
    winner_nickname: winner?.nickname ?? null,
    winner_score: winner?.score ?? null,
    winner_submitted_at: winner?.submitted_at ?? null,
    random_index: params.randomIndex,
    random_source: "crypto.randomInt",
    drawn_at: params.drawnAt,
    drawn_by: params.drawnBy,
    redraw_of: params.redrawOf,
    excluded_entry_ids: [...params.excludedEntryIds],
  };
}

export function drawHour(params: {
  hour: string;
  allEntries: readonly QuizEntry[];
  randomInt: RandomInt;
  drawnAt: string;
  drawnBy: string;
  total?: number;
}): DrawResult {
  const qualification = selectDrawEntries(params.allEntries, params.total ?? FULL_MARKS);
  const winner = pickWinner(qualification.entries, params.randomInt);
  const randomIndex = winner ? qualification.entries.indexOf(winner) : null;
  const audit = buildAudit({
    hour: params.hour,
    qualification,
    winner,
    randomIndex,
    drawnAt: params.drawnAt,
    drawnBy: params.drawnBy,
    redrawOf: null,
    excludedEntryIds: [],
  });
  return { mode: qualification.mode, entries: qualification.entries, winner, audit };
}

export function redrawHour(params: {
  hour: string;
  allEntries: readonly QuizEntry[];
  excludedEntryIds: readonly string[];
  randomInt: RandomInt;
  drawnAt: string;
  drawnBy: string;
  redrawOf: string;
  total?: number;
}): DrawResult {
  const qualification = selectDrawEntries(params.allEntries, params.total ?? FULL_MARKS);
  const excluded = new Set(params.excludedEntryIds);
  const eligible = qualification.entries.filter((entry) => !excluded.has(entry.entry_id));
  const mode = eligible.length > 0 ? qualification.mode : "none";
  const winner = pickWinner(eligible, params.randomInt);
  const randomIndex = winner ? eligible.indexOf(winner) : null;
  const audit = buildAudit({
    hour: params.hour,
    qualification: { ...qualification, mode, entries: eligible },
    winner,
    randomIndex,
    drawnAt: params.drawnAt,
    drawnBy: params.drawnBy,
    redrawOf: params.redrawOf,
    excludedEntryIds: [...excluded].sort(),
  });
  return { mode, entries: eligible, winner, audit };
}

export function claimWindowEndsAt(drawnAt: string | Date, minutes: number): Date {
  const start = typeof drawnAt === "string" ? new Date(drawnAt) : drawnAt;
  if (Number.isNaN(start.getTime())) throw new Error("Invalid draw timestamp");
  return new Date(start.getTime() + minutes * 60_000);
}

export function isRedrawAllowed(params: {
  drawnAt: string | Date;
  now?: Date;
  claimWindowMinutes: number;
  claimRedeemed: boolean;
}): boolean {
  if (params.claimRedeemed) return false;
  const now = params.now ?? new Date();
  return now.getTime() >= claimWindowEndsAt(params.drawnAt, params.claimWindowMinutes).getTime();
}

export function issueClaimCode(
  winner: QuizEntry | null,
  generate: () => string,
): string | null {
  return winner ? generate() : null;
}
