import rawBlocklist from "../data/nickname-blocklist.json";
import type { NicknameReason, NicknameResult } from "./types";

interface Blocklist {
  min_length: number;
  max_length: number;
  reserved: string[];
  blocked: string[];
  leet: Record<string, string>;
}

const BLOCKLIST = rawBlocklist as Blocklist;
const RESERVED = BLOCKLIST.reserved.map((term) => term.toLowerCase());
const BLOCKED = new Set(BLOCKLIST.blocked.map((term) => term.toLowerCase()));
const LEET = BLOCKLIST.leet;
const LINK_RE = /(https?:\/\/|www\.|\.com\b|\.lk\b|@[^\s]+\.[^\s]+)/iu;
const REPEATED_RE = /(.)\1{4,}/u;
const ALLOWED_RE = /^[\p{L}\p{M}\p{N} _-]+$/u;
const TOKEN_RE = /[\p{L}\p{M}\p{N}]+/gu;

function fail(reason: NicknameReason): NicknameResult {
  return { ok: false, nickname: "", reason };
}

function leetFold(text: string): string {
  let out = "";
  for (const ch of text.toLowerCase()) out += LEET[ch] ?? ch;
  return out;
}

function collapseRepeats(text: string): string {
  return text.replace(/(.)\1{2,}/gu, "$1");
}

function tokens(text: string): string[] {
  return text.match(TOKEN_RE) ?? [];
}

export function cleanNickname(raw: string): NicknameResult {
  const normalized = String(raw ?? "")
    .normalize("NFKC")
    .replace(/\p{C}/gu, "");
  const display = normalized.replace(/\s+/gu, " ").trim();
  if (!display) return fail("empty");

  const length = Array.from(display).length;
  if (length < BLOCKLIST.min_length) return fail("too_short");
  if (length > BLOCKLIST.max_length) return fail("too_long");

  const lower = display.toLowerCase();
  if (LINK_RE.test(lower)) return fail("link");
  if ((display.match(/\d/g) ?? []).length >= 7) return fail("phone");
  if (REPEATED_RE.test(lower)) return fail("repeated");
  if (!ALLOWED_RE.test(display)) return fail("chars");

  const folded = leetFold(display);
  for (const term of RESERVED) {
    if (folded.startsWith(term)) return fail("reserved");
  }

  const parts = tokens(display);
  for (const token of parts) {
    const foldedToken = leetFold(token);
    const collapsed = collapseRepeats(foldedToken);
    if (BLOCKED.has(collapsed)) return fail("blocked");
    for (const term of BLOCKED) {
      if (term.length >= 5 && (collapsed.startsWith(term) || collapsed.endsWith(term))) {
        return fail("blocked");
      }
    }
  }

  if (parts.length > 1 && parts.every((part) => Array.from(part).length === 1)) {
    const joined = collapseRepeats(parts.map(leetFold).join(""));
    if (BLOCKED.has(joined)) return fail("blocked");
  }

  return { ok: true, nickname: display, reason: null };
}
