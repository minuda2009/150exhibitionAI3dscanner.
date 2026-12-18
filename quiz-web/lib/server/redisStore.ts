import { Redis } from "@upstash/redis";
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

const PREFIX = "triscan:quiz";
function makeKeys(prefix: string) {
  return {
    round: (rid: string) => `${prefix}:round:${rid}`,
    nonce: (nonce: string) => `${prefix}:nonce:${nonce}`,
    device: (hour: string, hash: string) => `${prefix}:hour:${hour}:device:${hash}`,
    entry: (entryId: string) => `${prefix}:entry:${entryId}`,
    entryToken: (hash: string) => `${prefix}:entrytoken:${hash}`,
    hourEntries: (hour: string) => `${prefix}:hour:${hour}:entries`,
    hourAttempts: (hour: string) => `${prefix}:hour:${hour}:attempts`,
    allAttempts: `${prefix}:lb:all`,
    draw: (hour: string) => `${prefix}:draw:${hour}`,
    drawRecord: (drawId: string) => `${prefix}:draw:record:${drawId}`,
    drawHistory: (hour: string) => `${prefix}:draw:${hour}:history`,
    drawIndex: `${prefix}:draw:index`,
    claim: (hash: string) => `${prefix}:claim:${hash}`,
    claimIndex: `${prefix}:claim:index`,
    redemptionIndex: `${prefix}:claim:redemption:index`,
  };
}

function parseJson<T>(value: unknown): T | null {
  if (value == null) return null;
  if (typeof value === "object") return value as T;
  if (typeof value !== "string" || value === "") return null;
  try {
    return JSON.parse(value) as T;
  } catch {
    return null;
  }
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

export class UpstashQuizStore implements QuizStore {
  private readonly redis: Redis;
  private readonly K: ReturnType<typeof makeKeys>;

  constructor(url: string, token: string, prefix = PREFIX) {
    this.redis = new Redis({ url, token });
    this.K = makeKeys(prefix);
  }

  async createRound(round: RoundRecord, ttlSeconds: number): Promise<void> {
    await this.redis.set(this.K.round(round.rid), JSON.stringify(round), { ex: ttlSeconds });
  }

  async getRound(rid: string): Promise<RoundRecord | null> {
    return parseJson<RoundRecord>(await this.redis.get<string>(this.K.round(rid)));
  }

  async consumeNonce(nonce: string, ttlSeconds: number): Promise<boolean> {
    const result = await this.redis.set(this.K.nonce(nonce), "1", { nx: true, ex: ttlSeconds });
    return result === "OK";
  }

  async registerEntry(input: RegisterEntryInput): Promise<RegisterEntryResult> {
    const { entry, hour, deviceHash, ttlSeconds } = input;
    const result = (await this.redis.eval(
      `
      local existing = redis.call('GET', KEYS[1])
      redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[4])
      redis.call('ZADD', KEYS[4], ARGV[5], ARGV[1])
      redis.call('EXPIRE', KEYS[4], ARGV[4])
      redis.call('ZADD', KEYS[5], ARGV[5], ARGV[1])
      redis.call('EXPIRE', KEYS[5], ARGV[4])
      if existing then
        return {0, existing}
      end
      redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[4])
      if ARGV[3] == '1' then
        redis.call('SADD', KEYS[3], ARGV[1])
        redis.call('EXPIRE', KEYS[3], ARGV[4])
      end
      return {1, ARGV[1]}
      `,
      [
        this.K.device(hour, deviceHash),
        this.K.entry(entry.entry_id),
        this.K.hourEntries(hour),
        this.K.hourAttempts(hour),
        this.K.allAttempts,
      ],
      [entry.entry_id, JSON.stringify(entry), entry.qualified ? "1" : "0", String(ttlSeconds), String(entry.score)],
    )) as [number, string];
    return { firstAttempt: Number(result[0]) === 1, entryId: result[1] };
  }

  async getEntry(entryId: string): Promise<EntryRecord | null> {
    return parseJson<EntryRecord>(await this.redis.get<string>(this.K.entry(entryId)));
  }

  async saveEntryToken(tokenHash: string, entryId: string, ttlSeconds: number): Promise<void> {
    await this.redis.set(this.K.entryToken(tokenHash), entryId, { ex: ttlSeconds });
  }

  async getEntryIdByToken(tokenHash: string): Promise<string | null> {
    return this.redis.get<string>(this.K.entryToken(tokenHash));
  }

  async getHourEntries(hour: string): Promise<EntryRecord[]> {
    const ids = await this.redis.smembers<string[]>(this.K.hourEntries(hour));
    const entries = await Promise.all(ids.map((id) => this.getEntry(id)));
    return entries.filter((entry): entry is EntryRecord => Boolean(entry));
  }

  async getLeaderboard(hour: string, limit: number): Promise<LeaderboardRow[]> {
    const ids = await this.redis.zrange<string[]>(this.K.hourAttempts(hour), 0, limit * 3 - 1, { rev: true });
    const entries = (await Promise.all(ids.map((id) => this.getEntry(id)))).filter(
      (entry): entry is EntryRecord => Boolean(entry),
    );
    const draw = await this.getDraw(hour);
    return sortLeaderboard(entries, draw?.winner_entry_id ?? null, limit);
  }

  async getAllTimeLeaderboard(limit: number): Promise<LeaderboardRow[]> {
    const ids = await this.redis.zrange<string[]>(this.K.allAttempts, 0, limit * 3 - 1, { rev: true });
    const entries = (await Promise.all(ids.map((id) => this.getEntry(id)))).filter(
      (entry): entry is EntryRecord => Boolean(entry),
    );
    return sortLeaderboard(entries, null, limit);
  }

  async getDraw(hour: string): Promise<DrawRecord | null> {
    return parseJson<DrawRecord>(await this.redis.get<string>(this.K.draw(hour)));
  }

  async getDrawRecord(drawId: string): Promise<DrawRecord | null> {
    return parseJson<DrawRecord>(await this.redis.get<string>(this.K.drawRecord(drawId)));
  }

  async createDraw(
    hour: string,
    draw: DrawRecord,
    ttlSeconds: number,
  ): Promise<{ created: boolean; existing: DrawRecord | null }> {
    const drawJson = JSON.stringify(draw);
    const result = (await this.redis.eval(
      `
      if redis.call('EXISTS', KEYS[1]) == 1 then
        return {0, redis.call('GET', KEYS[1])}
      end
      redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[2])
      redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[2])
      redis.call('ZADD', KEYS[3], ARGV[3], ARGV[4])
      redis.call('EXPIRE', KEYS[3], ARGV[2])
      redis.call('LPUSH', KEYS[4], ARGV[1])
      redis.call('EXPIRE', KEYS[4], ARGV[2])
      return {1, ARGV[1]}
      `,
      [this.K.draw(hour), this.K.drawRecord(draw.draw_id), this.K.drawIndex, this.K.drawHistory(hour)],
      [drawJson, String(ttlSeconds), String(Date.parse(draw.drawn_at)), draw.draw_id],
    )) as [number, string];
    return {
      created: Number(result[0]) === 1,
      existing: Number(result[0]) === 1 ? null : parseJson<DrawRecord>(result[1]),
    };
  }

  async replaceDraw(
    hour: string,
    expectedDrawId: string,
    previousDraw: DrawRecord,
    nextDraw: DrawRecord,
    ttlSeconds: number,
  ): Promise<boolean> {
    const result = (await this.redis.eval(
      `
      local current = redis.call('GET', KEYS[1])
      if not current then return 0 end
      local decoded = cjson.decode(current)
      if decoded.draw_id ~= ARGV[1] then return 0 end
      redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
      redis.call('SET', KEYS[3], ARGV[4], 'EX', ARGV[3])
      redis.call('ZADD', KEYS[4], ARGV[5], ARGV[6])
      redis.call('EXPIRE', KEYS[4], ARGV[3])
      redis.call('SET', KEYS[1], ARGV[4], 'EX', ARGV[3])
      redis.call('LPUSH', KEYS[5], ARGV[4])
      redis.call('EXPIRE', KEYS[5], ARGV[3])
      return 1
      `,
      [
        this.K.draw(hour),
        this.K.drawRecord(previousDraw.draw_id),
        this.K.drawRecord(nextDraw.draw_id),
        this.K.drawIndex,
        this.K.drawHistory(hour),
      ],
      [
        expectedDrawId,
        JSON.stringify(previousDraw),
        String(ttlSeconds),
        JSON.stringify(nextDraw),
        String(Date.parse(nextDraw.drawn_at)),
        nextDraw.draw_id,
      ],
    )) as number;
    return Number(result) === 1;
  }

  async getDrawHistory(hour: string): Promise<DrawRecord[]> {
    const rows = await this.redis.lrange<unknown>(this.K.drawHistory(hour), 0, -1);
    return rows.map((row) => parseJson<DrawRecord>(row)).filter((row): row is DrawRecord => Boolean(row));
  }

  async markEntryNoShow(entryId: string, at: string): Promise<void> {
    await this.redis.eval(
      `
      local raw = redis.call('GET', KEYS[1])
      if not raw then return 0 end
      local entry = cjson.decode(raw)
      entry.no_show_at = ARGV[1]
      redis.call('SET', KEYS[1], cjson.encode(entry), 'KEEPTTL')
      return 1
      `,
      [this.K.entry(entryId)],
      [at],
    );
  }

  async saveClaim(claim: ClaimRecord, ttlSeconds: number): Promise<void> {
    await this.redis.set(this.K.claim(claim.code_hash), JSON.stringify(claim), { ex: ttlSeconds });
    await this.redis.zadd(this.K.claimIndex, { score: Date.parse(claim.issued_at), member: claim.code_hash });
    await this.redis.expire(this.K.claimIndex, ttlSeconds);
  }

  async getClaim(codeHash: string): Promise<ClaimRecord | null> {
    return parseJson<ClaimRecord>(await this.redis.get<string>(this.K.claim(codeHash)));
  }

  async redeemClaim(
    codeHash: string,
    redemption: { at: string; by: string; idempotencyKey: string },
    ttlSeconds: number,
  ): Promise<RedeemResult> {
    const result = (await this.redis.eval(
      `
      local raw = redis.call('GET', KEYS[1])
      if not raw then return {0, 'missing'} end
      local claim = cjson.decode(raw)
      local function present(v) return v ~= nil and v ~= cjson.null end
      if present(claim.revoked_at) then return {0, 'revoked'} end
      if present(claim.redeemed_at) then
        if claim.idempotency_key == ARGV[1] then return {1, raw} end
        return {0, 'already_redeemed'}
      end
      claim.redeemed_at = ARGV[2]
      claim.redeemed_by = ARGV[3]
      claim.idempotency_key = ARGV[1]
      local encoded = cjson.encode(claim)
      redis.call('SET', KEYS[1], encoded, 'KEEPTTL')
      redis.call('ZADD', KEYS[2], ARGV[4], ARGV[5])
      redis.call('EXPIRE', KEYS[2], ARGV[6])
      redis.call('ZADD', KEYS[3], ARGV[4], ARGV[5])
      redis.call('EXPIRE', KEYS[3], ARGV[6])
      return {1, encoded}
      `,
      [this.K.claim(codeHash), this.K.redemptionIndex, this.K.claimIndex],
      [
        redemption.idempotencyKey,
        redemption.at,
        redemption.by,
        String(Date.parse(redemption.at)),
        codeHash,
        String(ttlSeconds),
      ],
    )) as [number, string];
    const claim = parseJson<ClaimRecord>(result[1]);
    if (Number(result[0]) === 1) return { ok: true, claim: claim ?? undefined };
    return {
      ok: false,
      reason: result[1] as "missing" | "revoked" | "already_redeemed",
      claim: claim ?? undefined,
    };
  }

  async revokeClaim(codeHash: string, at: string): Promise<void> {
    await this.redis.eval(
      `
      local raw = redis.call('GET', KEYS[1])
      if not raw then return 0 end
      local claim = cjson.decode(raw)
      claim.revoked_at = ARGV[1]
      redis.call('SET', KEYS[1], cjson.encode(claim), 'KEEPTTL')
      redis.call('ZADD', KEYS[2], ARGV[2], ARGV[3])
      return 1
      `,
      [this.K.claim(codeHash), this.K.claimIndex],
      [at, String(Date.parse(at)), codeHash],
    );
  }

  async listDrawsSince(sinceMs: number): Promise<DrawRecord[]> {
    const ids = await this.redis.zrange<string[]>(this.K.drawIndex, sinceMs, "+inf", { byScore: true });
    const draws = await Promise.all(ids.map((id) => this.getDrawRecord(id)));
    return draws.filter((draw): draw is DrawRecord => Boolean(draw));
  }

  async listClaimsSince(sinceMs: number): Promise<ClaimRecord[]> {
    const hashes = await this.redis.zrange<string[]>(this.K.claimIndex, sinceMs, "+inf", { byScore: true });
    const claims = await Promise.all(hashes.map((hash) => this.getClaim(hash)));
    return claims.filter((claim): claim is ClaimRecord => Boolean(claim));
  }

  async listRedemptionsSince(sinceMs: number): Promise<ClaimRecord[]> {
    const hashes = await this.redis.zrange<string[]>(this.K.redemptionIndex, sinceMs, "+inf", { byScore: true });
    const claims = await Promise.all(hashes.map((hash) => this.getClaim(hash)));
    return claims.filter((claim): claim is ClaimRecord => Boolean(claim));
  }

  async incrementRate(key: string, ttlSeconds: number): Promise<number> {
    const count = await this.redis.incr(key);
    if (count === 1) await this.redis.expire(key, ttlSeconds);
    return count;
  }

  async acquireLock(key: string, ttlSeconds: number): Promise<boolean> {
    return (await this.redis.set(key, "1", { nx: true, ex: ttlSeconds })) === "OK";
  }

  async releaseLock(key: string): Promise<void> {
    await this.redis.del(key);
  }
}
