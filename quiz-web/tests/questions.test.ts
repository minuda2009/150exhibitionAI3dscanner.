import { describe, expect, it } from "vitest";
import {
  InsufficientQuestionsError,
  QUESTIONS,
  QUESTION_COUNT,
  loadQuestions,
  pickRound,
  publicQuestion,
} from "../lib/questions";
import type { Difficulty, Question, RandomInt } from "../lib/types";

function seeded(seed: number): RandomInt {
  let state = seed >>> 0;
  return (min, max) => {
    state = (state * 1_664_525 + 1_013_904_223) >>> 0;
    return min + (state % (max - min));
  };
}

function counts(round: Question[]): Record<Difficulty, number> {
  return {
    easy: round.filter((q) => q.difficulty === "easy").length,
    medium: round.filter((q) => q.difficulty === "medium").length,
    hard: round.filter((q) => q.difficulty === "hard").length,
  };
}

describe("question pool", () => {
  it("loads all 20 current questions with difficulty tags", () => {
    expect(QUESTIONS).toHaveLength(20);
    expect(QUESTION_COUNT).toBe(8);
    expect(QUESTIONS.every((q) => ["easy", "medium", "hard"].includes(q.difficulty))).toBe(true);
  });

  it("has unique ids and four options per question", () => {
    expect(new Set(QUESTIONS.map((q) => q.id)).size).toBe(QUESTIONS.length);
    expect(QUESTIONS.every((q) => q.options.length === 4)).toBe(true);
  });

  it("picks 3 easy, 3 medium and 2 hard every round", () => {
    for (let seed = 1; seed <= 50; seed += 1) {
      const round = pickRound(QUESTIONS, undefined, seeded(seed));
      expect(round).toHaveLength(8);
      expect(counts(round)).toEqual({ easy: 3, medium: 3, hard: 2 });
      expect(new Set(round.map((q) => q.id)).size).toBe(8);
    }
  });

  it("does not send answer keys to the client", () => {
    const publicRound = QUESTIONS.map(publicQuestion);
    expect(publicRound[0]).toEqual({
      id: QUESTIONS[0]?.id,
      question: QUESTIONS[0]?.question,
      options: QUESTIONS[0]?.options,
    });
    expect(publicRound[0]).not.toHaveProperty("answer_index");
    expect(publicRound[0]).not.toHaveProperty("explanation");
    expect(publicRound[0]).not.toHaveProperty("difficulty");
  });

  it("fails clearly when a difficulty is short", () => {
    const pool = QUESTIONS.filter((q) => q.difficulty !== "hard");
    expect(() => pickRound(pool, { easy: 3, medium: 3, hard: 2 }, seeded(1))).toThrow(
      InsufficientQuestionsError,
    );
  });

  it("rejects an invalid question file", () => {
    expect(() => loadQuestions([{ id: 1 }])).toThrow();
    expect(() =>
      loadQuestions([
        {
          id: 1,
          question: "Q",
          options: ["a", "b", "c", "d"],
          answer_index: 0,
          explanation: "E",
          difficulty: "impossible",
        },
      ]),
    ).toThrow(/difficulty/);
  });
});
