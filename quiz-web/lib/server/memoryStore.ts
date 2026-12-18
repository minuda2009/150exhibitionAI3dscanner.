import type {
  ClaimRecord,
  DrawRecord,
  EntryRecord,
  LeaderboardRow,
  QuizStore,
  RedeemResult,
  RegisterEntryInput,
  RegisterEntryResult,
  RoundRecord,
} from "./types";

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function sortLeaderboard(entries: EntryRecord[], winnerId: string | null, limit: number): LeaderboardRow[] {
  return [...entries]
    .sort(
      (a, b) =>
        b.score - a.score ||
        a.submitted_at.localeCompare(b.submitted_at) ||
        a.entry_id.localeCompare(b.entry_id),
    )
    .slice(0, limit)
    .map((entry) => ({
      nickname: entry.nickname,
      score: entry.score,
      total: entry.total,
      submitted_at: entry.submitted_at,
      hour: entry.hour,
      is_winner: entry.entry_id === winnerId,
    }));
}

export class MemoryQuizStore implements QuizStore {
  private readonly rounds = new Map<string, RoundRecord>();
  private readonly nonces = new Set<string>();
  private readonly deviceEntries = new Map<string, string>();
  private readonly entries = new Map<string, EntryRecord>();
  private readonly entryTokens = new Map<string, string>();
  private readonly hourEntries = new Map<string, Set<string>>();
  private readonly hourAttempts = new Map<string, Set<string>>();
  private readonly allAttempts = new Set<string>();
  private readonly draws = new Map<string, DrawRecord>();
  private readonly drawRecords = new Map<string, DrawRecord>();
  private readonly drawHistory = new Map<string, DrawRecord[]>();
  private readonly drawIndex = new Map<string, number>();
  private readonly claims = new Map<string, ClaimRecord>();
  private readonly claimIndex = new Map<string, number>();
  private readonly redemptionIndex = new Map<string, number>();
  private readonly rates = new Map<string, { count: number; expiresAt: number }>();
  private readonly locks = new Map<string, number>();

  constructor(private readonly now: () => number = () => Date.now()) {}

  async createRound(round: RoundRecord, _ttlSeconds: number): Promise<void> {
    this.rounds.set(round.rid, clone(round));
  }

  async getRound(rid: string): Promise<RoundRecord | null> {
    const round = this.rounds.get(rid);
    return round ? clone(round) : null;
  }

  async consumeNonce(nonce: string, _ttlSeconds: number): Promise<boolean> {
    if (this.nonces.has(nonce)) return false;
    this.nonces.add(nonce);
    return true;
  }

  async registerEntry(input: RegisterEntryInput): Promise<RegisterEntryResult> {
    const { entry, hour, deviceHash } = input;
    this.entries.set(entry.entry_id, clone(entry));
    this.allAttempts.add(entry.entry_id);
    const attempts = this.hourAttempts.get(hour) ?? new Set<string>();
    attempts.add(entry.entry_id);
    this.hourAttempts.set(hour, attempts);

    const deviceKey = `${hour}:${deviceHash}`;
    const existing = this.deviceEntries.get(deviceKey);
    if (existing) return { firstAttempt: false, entryId: existing };

    this.deviceEntries.set(deviceKey, entry.entry_id);
    if (entry.qualified) {
      const drawEntries = this.hourEntries.get(hour) ?? new Set<string>();
      drawEntries.add(entry.entry_id);
      this.hourEntries.set(hour, drawEntries);
    }
    return { firstAttempt: true, entryId: entry.entry_id };
  }

  async getEntry(entryId: string): Promise<EntryRecord | null> {
    const entry = this.entries.get(entryId);
    return entry ? clone(entry) : null;
  }

  async saveEntryToken(tokenHash: string, entryId: string, _ttlSeconds: number): Promise<void> {
    this.entryTokens.set(tokenHash, entryId);
  }

  async getEntryIdByToken(tokenHash: string): Promise<string | null> {
    return this.entryTokens.get(tokenHash) ?? null;
  }

  async getHourEntries(hour: string): Promise<EntryRecord[]> {
    const ids = this.hourEntries.get(hour) ?? new Set<string>();
    return [...ids]
      .map((id) => this.entries.get(id))
      .filter((entry): entry is EntryRecord => Boolean(entry))
      .map(clone);
  }

  async getLeaderboard(hour: string, limit: number): Promise<LeaderboardRow[]> {
    const ids = this.hourAttempts.get(hour) ?? new Set<string>();
    const entries = [...ids]
      .map((id) => this.entries.get(id))
      .filter((entry): entry is EntryRecord => Boolean(entry));
    return sortLeaderboard(entries, this.draws.get(hour)?.winner_entry_id ?? null, limit);
  }

  async getAllTimeLeaderboard(limit: number): Promise<LeaderboardRow[]> {
    const entries = [...this.allAttempts]
      .map((id) => this.entries.get(id))
      .filter((entry): entry is EntryRecord => Boolean(entry));
    return sortLeaderboard(entries, null, limit);
  }

  async getDraw(hour: string): Promise<DrawRecord | null> {
    const draw = this.draws.get(hour);
    return draw ? clone(draw) : null;
  }

  async getDrawRecord(drawId: string): Promise<DrawRecord | null> {
    const draw = this.drawRecords.get(drawId);
    return draw ? clone(draw) : null;
  }

  async createDraw(
    hour: string,
    draw: DrawRecord,
    _ttlSeconds: number,
  ): Promise<{ created: boolean; existing: DrawRecord | null }> {
    const existing = this.draws.get(hour);
    if (existing) return { created: false, existing: clone(existing) };
    this.draws.set(hour, clone(draw));
    this.drawRecords.set(draw.draw_id, clone(draw));
    this.drawIndex.set(draw.draw_id, Date.parse(draw.drawn_at));
    const history = this.drawHistory.get(hour) ?? [];
    history.unshift(clone(draw));
    this.drawHistory.set(hour, history);
    return { created: true, existing: null };
  }

  async replaceDraw(
    hour: string,
    expectedDrawId: string,
    previousDraw: DrawRecord,
    nextDraw: DrawRecord,
    _ttlSeconds: number,
  ): Promise<boolean> {
    const current = this.draws.get(hour);
    if (!current || current.draw_id !== expectedDrawId) return false;
    this.draws.set(hour, clone(nextDraw));
    this.drawRecords.set(previousDraw.draw_id, clone(previousDraw));
    this.drawRecords.set(nextDraw.draw_id, clone(nextDraw));
    this.drawIndex.set(nextDraw.draw_id, Date.parse(nextDraw.drawn_at));
    const history = this.drawHistory.get(hour) ?? [];
    history.unshift(clone(nextDraw));
    this.drawHistory.set(hour, history);
    return true;
  }

  async getDrawHistory(hour: string): Promise<DrawRecord[]> {
    return (this.drawHistory.get(hour) ?? []).map(clone);
  }

  async markEntryNoShow(entryId: string, at: string): Promise<void> {
    const entry = this.entries.get(entryId);
    if (entry) {
      entry.no_show_at = at;
      this.entries.set(entryId, entry);
    }
  }

  async saveClaim(claim: ClaimRecord, _ttlSeconds: number): Promise<void> {
    this.claims.set(claim.code_hash, clone(claim));
    this.claimIndex.set(claim.code_hash, Date.parse(claim.issued_at));
  }

  async getClaim(codeHash: string): Promise<ClaimRecord | null> {
    const claim = this.claims.get(codeHash);
    return claim ? clone(claim) : null;
  }

  async redeemClaim(
    codeHash: string,
    redemption: { at: string; by: string; idempotencyKey: string },
    _ttlSeconds: number,
  ): Promise<RedeemResult> {
    const claim = this.claims.get(codeHash);
    if (!claim) return { ok: false, reason: "missing" };
    if (claim.revoked_at) return { ok: false, reason: "revoked", claim: clone(claim) };
    if (claim.redeemed_at) {
      if (claim.idempotency_key === redemption.idempotencyKey) {
        return { ok: true, claim: clone(claim) };
      }
      return { ok: false, reason: "already_redeemed", claim: clone(claim) };
    }
    claim.redeemed_at = redemption.at;
    claim.redeemed_by = redemption.by;
    claim.idempotency_key = redemption.idempotencyKey;
    this.claims.set(codeHash, claim);
    this.claimIndex.set(codeHash, Date.parse(redemption.at));
    this.redemptionIndex.set(codeHash, Date.parse(redemption.at));
    return { ok: true, claim: clone(claim) };
  }

  async revokeClaim(codeHash: string, at: string): Promise<void> {
    const claim = this.claims.get(codeHash);
    if (claim) {
      claim.revoked_at = at;
      this.claims.set(codeHash, claim);
      this.claimIndex.set(codeHash, Date.parse(at));
    }
  }

  async listDrawsSince(sinceMs: number): Promise<DrawRecord[]> {
    return [...this.drawIndex.entries()]
      .filter(([, at]) => at >= sinceMs)
      .sort((a, b) => a[1] - b[1])
      .map(([drawId]) => this.drawRecords.get(drawId))
      .filter((draw): draw is DrawRecord => Boolean(draw))
      .map(clone);
  }

  async listClaimsSince(sinceMs: number): Promise<ClaimRecord[]> {
    return [...this.claimIndex.entries()]
      .filter(([, at]) => at >= sinceMs)
      .sort((a, b) => a[1] - b[1])
      .map(([codeHash]) => this.claims.get(codeHash))
      .filter((claim): claim is ClaimRecord => Boolean(claim))
      .map(clone);
  }

  async listRedemptionsSince(sinceMs: number): Promise<ClaimRecord[]> {
    return [...this.redemptionIndex.entries()]
      .filter(([, at]) => at >= sinceMs)
      .sort((a, b) => a[1] - b[1])
      .map(([codeHash]) => this.claims.get(codeHash))
      .filter((claim): claim is ClaimRecord => Boolean(claim))
      .map(clone);
  }

  async incrementRate(key: string, ttlSeconds: number): Promise<number> {
    const now = this.now();
    const current = this.rates.get(key);
    if (!current || current.expiresAt <= now) {
      this.rates.set(key, { count: 1, expiresAt: now + ttlSeconds * 1000 });
      return 1;
    }
    current.count += 1;
    this.rates.set(key, current);
    return current.count;
  }

  async acquireLock(key: string, ttlSeconds: number): Promise<boolean> {
    const now = this.now();
    const expiresAt = this.locks.get(key);
    if (expiresAt !== undefined && expiresAt > now) return false;
    this.locks.set(key, now + ttlSeconds * 1000);
    return true;
  }

  async releaseLock(key: string): Promise<void> {
    this.locks.delete(key);
  }
}
