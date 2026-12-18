import { describe, expect, it } from "vitest";
import cases from "../data/nickname-cases.json";
import { cleanNickname } from "../lib/nickname";

interface NicknameCase {
  input: string;
  ok: boolean;
  nickname?: string;
  reason?: string;
}

describe("cleanNickname", () => {
  for (const rawCase of cases as NicknameCase[]) {
    it(`handles ${JSON.stringify(rawCase.input)}`, () => {
      const result = cleanNickname(rawCase.input);
      expect(result.ok).toBe(rawCase.ok);
      if (rawCase.ok) {
        expect(result.nickname).toBe(rawCase.nickname);
        expect(result.reason).toBeNull();
      } else {
        expect(result.nickname).toBe("");
        expect(result.reason).toBe(rawCase.reason);
      }
    });
  }

  it("allows duplicate nicknames at this layer", () => {
    expect(cleanNickname("Minuda").ok).toBe(true);
    expect(cleanNickname("Minuda").ok).toBe(true);
  });
});
