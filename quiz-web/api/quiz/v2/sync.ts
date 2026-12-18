import type { VercelRequest, VercelResponse } from "@vercel/node";
import { handleSync } from "../../../lib/server/handlers";
import { getHeader, methodNotAllowed, run } from "../../../lib/server/http";

export default async function handler(req: VercelRequest, res: VercelResponse): Promise<void> {
  if (req.method !== "GET") return methodNotAllowed(res, "GET");
  const since = Array.isArray(req.query.since) ? req.query.since[0] : req.query.since;
  await run(res, (deps) =>
    handleSync(deps, {
      authorization: getHeader(req, "authorization"),
      since,
    }),
  );
}
