export type Difficulty = "easy" | "medium" | "hard";
export type RandomInt = (min: number, max: number) => number;

export interface Question {
  id: number;
  question: string;
  options: string[];
  answer_index: number;
  explanation: string;
  difficulty: Difficulty;
}

export interface PublicQuestion {
  id: number;
  question: string;
  options: string[];
}

export interface QuizEntry {
  entry_id: string;
  device_id: string;
  nickname: string;
  score: number;
  total: number;
  submitted_at: string;
  hour_key: string;
}

export type QualificationMode = "full_marks" | "top_score" | "none";

export interface Qualification {
  mode: QualificationMode;
  entries: QuizEntry[];
  top_score: number;
  total: number;
}

export interface AuditEntry {
  entry_id: string;
  nickname: string;
  score: number;
  total: number;
  submitted_at: string;
  device_id_hash: string;
}

export interface DrawAudit {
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
}

export interface DrawResult {
  mode: QualificationMode;
  entries: QuizEntry[];
  winner: QuizEntry | null;
  audit: DrawAudit;
}

export type NicknameReason =
  | "empty"
  | "too_short"
  | "too_long"
  | "chars"
  | "reserved"
  | "blocked"
  | "link"
  | "phone"
  | "repeated";

export interface NicknameResult {
  ok: boolean;
  nickname: string;
  reason: NicknameReason | null;
}

export interface RoundTokenPayload {
  v: 2;
  rid: string;
  nonce: string;
  qids: number[];
  iat: number;
  exp: number;
}

export type TokenVerifyResult =
  | { ok: true; payload: RoundTokenPayload }
  | {
      ok: false;
      reason:
        | "malformed"
        | "bad_signature"
        | "expired"
        | "not_yet_valid"
        | "invalid_payload";
    };
