import type { VercelRequest, VercelResponse } from "@vercel/node";
import { handleDrawStatus } from "../../../../lib/server/handlers";
import { methodNotAllowed, readJson, run } from "../../../../lib/server/http";

export default async function handler(req: VercelRequest, res: VercelResponse): Promise<void> {
  if (req.method !== "POST") return methodNotAllowed(res, "POST");
  const body = await readJson(req);
  await run(res, (deps) => handleDrawStatus(deps, { entryToken: body.entry_token }));
}
