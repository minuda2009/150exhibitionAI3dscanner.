import type { AuditEntry, QualificationMode } from "../types";

export interface RoundRecord {
  rid: string;
  nonce: string;
  qids: number[];
  iat: number;
  exp: number;
}

export interface EntryRecord {
  entry_id: string;
  device_hash: string;
  nickname: string;
  score: number;
  total: number;
  submitted_at: string;
  hour: string;
  qualified: boolean;
  draw_id: string | null;
  no_show_at: string | null;
  claim_id: string | null;
}

export interface DrawRecord {
  draw_id: string;
  hour: string;
  mode: QualificationMode;
  entries_count: number;
  entries: AuditEntry[];
  winner_entry_id: string | null;
  winner_nickname: string | null;
  winner_score: number | null;
  winner_submitted_at: string | null;
  random_index: number | null;
  random_source: string;
  drawn_at: string;
  drawn_by: string;
  redraw_of: string | null;
  excluded_entry_ids: string[];
  claim_window_ends_at: string | null;
  claim_id: string | null;
  claim_hash: string | null;
  status: "active" | "redrawn" | "none";
  redrawn_at: string | null;
}

export interface ClaimRecord {
  claim_id: string;
  entry_id: string;
  draw_id: string;
  hour: string;
  nickname: string;
  score: number;
  code_hash: string;
  issued_at: string;
  drawn_at: string;
  expires_at: string;
  redeemed_at: string | null;
  redeemed_by: string | null;
  revoked_at: string | null;
  idempotency_key: string | null;
}

export interface LeaderboardRow {
  nickname: string;
  score: number;
  total: number;
  submitted_at: string;
  hour: string;
  is_winner: boolean;
}

export interface RegisterEntryInput {
  entry: EntryRecord;
  hour: string;
  deviceHash: string;
  ttlSeconds: number;
}

export interface RegisterEntryResult {
  firstAttempt: boolean;
  entryId: string;
}

export interface RedeemResult {
  ok: boolean;
  reason?: "missing" | "revoked" | "already_redeemed";
  claim?: ClaimRecord;
}

export interface QuizStore {
  createRound(round: RoundRecord, ttlSeconds: number): Promise<void>;
  getRound(rid: string): Promise<RoundRecord | null>;
  consumeNonce(nonce: string, ttlSeconds: number): Promise<boolean>;

  registerEntry(input: RegisterEntryInput): Promise<RegisterEntryResult>;
  getEntry(entryId: string): Promise<EntryRecord | null>;
  saveEntryToken(tokenHash: string, entryId: string, ttlSeconds: number): Promise<void>;
  getEntryIdByToken(tokenHash: string): Promise<string | null>;
  getHourEntries(hour: string): Promise<EntryRecord[]>;
  getLeaderboard(hour: string, limit: number): Promise<LeaderboardRow[]>;
  getAllTimeLeaderboard(limit: number): Promise<LeaderboardRow[]>;

  getDraw(hour: string): Promise<DrawRecord | null>;
  getDrawRecord(drawId: string): Promise<DrawRecord | null>;
  createDraw(
    hour: string,
    draw: DrawRecord,
    ttlSeconds: number,
  ): Promise<{ created: boolean; existing: DrawRecord | null }>;
  replaceDraw(
    hour: string,
    expectedDrawId: string,
    previousDraw: DrawRecord,
    nextDraw: DrawRecord,
    ttlSeconds: number,
  ): Promise<boolean>;
  getDrawHistory(hour: string): Promise<DrawRecord[]>;
  markEntryNoShow(entryId: string, at: string): Promise<void>;

  saveClaim(claim: ClaimRecord, ttlSeconds: number): Promise<void>;
  getClaim(codeHash: string): Promise<ClaimRecord | null>;
  redeemClaim(
    codeHash: string,
    redemption: { at: string; by: string; idempotencyKey: string },
    ttlSeconds: number,
  ): Promise<RedeemResult>;
  revokeClaim(codeHash: string, at: string): Promise<void>;

  listDrawsSince(sinceMs: number): Promise<DrawRecord[]>;
  listClaimsSince(sinceMs: number): Promise<ClaimRecord[]>;
  listRedemptionsSince(sinceMs: number): Promise<ClaimRecord[]>;

  incrementRate(key: string, ttlSeconds: number): Promise<number>;
  acquireLock(key: string, ttlSeconds: number): Promise<boolean>;
  releaseLock(key: string): Promise<void>;
}
