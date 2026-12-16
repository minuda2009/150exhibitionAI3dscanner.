import type { VercelRequest, VercelResponse } from "@vercel/node";
import { handleLeaderboard } from "../../../lib/server/handlers";
import { methodNotAllowed, run } from "../../../lib/server/http";

export default async function handler(req: VercelRequest, res: VercelResponse): Promise<void> {
  if (req.method !== "GET") return methodNotAllowed(res, "GET");
  const hour = Array.isArray(req.query.hour) ? req.query.hour[0] : req.query.hour;
  await run(res, (deps) => handleLeaderboard(deps, { hour }));
}
