import type { VercelRequest, VercelResponse } from "@vercel/node";
import { loadConfig } from "./config";
import type { ApiResult, HandlerDeps } from "./handlers";
import { UpstashQuizStore } from "./redisStore";

export function getDeps(): HandlerDeps {
  const config = loadConfig();
  return {
    config,
    store: new UpstashQuizStore(config.redisUrl, config.redisToken),
  };
}

export function getIp(req: VercelRequest): string {
  const forwarded = req.headers["x-forwarded-for"];
  const raw = Array.isArray(forwarded) ? forwarded[0] : forwarded;
  if (raw) return raw.split(",")[0]?.trim() || "unknown";
  return req.socket.remoteAddress || "unknown";
}

export function getHeader(req: VercelRequest, name: string): string | undefined {
  const value = req.headers[name.toLowerCase()];
  return Array.isArray(value) ? value[0] : value;
}

export async function readJson(req: VercelRequest): Promise<Record<string, unknown>> {
  if (req.body && typeof req.body === "object") {
    return req.body as Record<string, unknown>;
  }
  if (typeof req.body === "string" && req.body.trim()) {
    const parsed = JSON.parse(req.body);
    return parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : {};
  }
  return {};
}

export function send(res: VercelResponse, result: ApiResult): void {
  if (result.headers) {
    for (const [key, value] of Object.entries(result.headers)) res.setHeader(key, value);
  }
  res.status(result.status).json(result.body);
}

export function methodNotAllowed(res: VercelResponse, allowed: string): void {
  res.setHeader("Allow", allowed);
  res.status(405).json({ error: "Method not allowed." });
}

export async function run(
  res: VercelResponse,
  fn: (deps: HandlerDeps) => Promise<ApiResult>,
): Promise<void> {
  try {
    const deps = getDeps();
    send(res, await fn(deps));
  } catch (error) {
    console.error("quiz api error", error);
    res.status(500).json({ error: "Internal server error." });
  }
}
