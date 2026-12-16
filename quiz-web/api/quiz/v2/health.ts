import type { VercelRequest, VercelResponse } from "@vercel/node";
import { handleHealth } from "../../../lib/server/handlers";
import { methodNotAllowed, run } from "../../../lib/server/http";

export default async function handler(req: VercelRequest, res: VercelResponse): Promise<void> {
  if (req.method !== "GET") return methodNotAllowed(res, "GET");
  await run(res, (deps) => handleHealth(deps));
}
