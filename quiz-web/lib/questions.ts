import { randomInt as nodeRandomInt } from "node:crypto";
import rawQuestions from "../data/questions.json";
import type {
  Difficulty,
  PublicQuestion,
  Question,
  RandomInt,
} from "./types";

// TODO: expand quiz-web/data/questions.json to 60+ questions, each tagged
// easy/medium/hard. The round mix stays 3 easy, 3 medium and 2 hard.
export const QUESTION_MIX: Record<Difficulty, number> = {
  easy: 3,
  medium: 3,
  hard: 2,
};
export const QUESTION_COUNT = Object.values(QUESTION_MIX).reduce((a, b) => a + b, 0);

const DIFFICULTIES: Difficulty[] = ["easy", "medium", "hard"];

export class InsufficientQuestionsError extends Error {
  constructor(
    public readonly difficulty: Difficulty,
    public readonly needed: number,
    public readonly available: number,
  ) {
    super(`Need ${needed} ${difficulty} questions, only ${available} available`);
    this.name = "InsufficientQuestionsError";
  }
}

function isDifficulty(value: unknown): value is Difficulty {
  return typeof value === "string" && DIFFICULTIES.includes(value as Difficulty);
}

export function loadQuestions(raw: unknown = rawQuestions): Question[] {
  if (!Array.isArray(raw)) throw new Error("questions.json must be an array");

  const seen = new Set<number>();
  return raw.map((item, index) => {
    if (!item || typeof item !== "object") {
      throw new Error(`Question ${index} must be an object`);
    }
    const q = item as Record<string, unknown>;
    if (!Number.isInteger(q.id) || (q.id as number) <= 0) {
      throw new Error(`Question ${index} has an invalid id`);
    }
    const id = q.id as number;
    if (seen.has(id)) throw new Error(`Duplicate question id ${id}`);
    seen.add(id);
    if (typeof q.question !== "string" || !q.question.trim()) {
      throw new Error(`Question ${id} has no text`);
    }
    if (!Array.isArray(q.options) || q.options.length !== 4) {
      throw new Error(`Question ${id} must have exactly 4 options`);
    }
    if (!q.options.every((opt) => typeof opt === "string" && opt.trim())) {
      throw new Error(`Question ${id} has an empty option`);
    }
    if (
      !Number.isInteger(q.answer_index) ||
      (q.answer_index as number) < 0 ||
      (q.answer_index as number) > 3
    ) {
      throw new Error(`Question ${id} has an invalid answer_index`);
    }
    if (typeof q.explanation !== "string" || !q.explanation.trim()) {
      throw new Error(`Question ${id} has no explanation`);
    }
    if (!isDifficulty(q.difficulty)) {
      throw new Error(`Question ${id} has an invalid difficulty`);
    }
    return {
      id,
      question: q.question,
      options: q.options as string[],
      answer_index: q.answer_index as number,
      explanation: q.explanation,
      difficulty: q.difficulty,
    };
  });
}

export const QUESTIONS = loadQuestions();
export const QUESTION_BY_ID = new Map(QUESTIONS.map((question) => [question.id, question]));

export function publicQuestion(question: Question): PublicQuestion {
  return {
    id: question.id,
    question: question.question,
    options: [...question.options],
  };
}

export function shuffle<T>(items: readonly T[], randomInt: RandomInt = nodeRandomInt): T[] {
  const copy = [...items];
  for (let i = copy.length - 1; i > 0; i -= 1) {
    const j = randomInt(0, i + 1);
    if (!Number.isInteger(j) || j < 0 || j > i) {
      throw new Error("randomInt returned an out-of-range index");
    }
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy;
}

function sample<T>(items: readonly T[], count: number, randomInt: RandomInt): T[] {
  const copy = [...items];
  for (let i = 0; i < count; i += 1) {
    const j = randomInt(i, copy.length);
    if (!Number.isInteger(j) || j < i || j >= copy.length) {
      throw new Error("randomInt returned an out-of-range index");
    }
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy.slice(0, count);
}

export function pickRound(
  pool: readonly Question[],
  mix: Record<Difficulty, number> = QUESTION_MIX,
  randomInt: RandomInt = nodeRandomInt,
): Question[] {
  const picked: Question[] = [];
  for (const difficulty of DIFFICULTIES) {
    const needed = mix[difficulty] ?? 0;
    const available = pool.filter((q) => q.difficulty === difficulty);
    if (available.length < needed) {
      throw new InsufficientQuestionsError(difficulty, needed, available.length);
    }
    picked.push(...sample(available, needed, randomInt));
  }
  return shuffle(picked, randomInt);
}
