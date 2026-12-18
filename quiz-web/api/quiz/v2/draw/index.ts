import type { VercelRequest, VercelResponse } from "@vercel/node";
import { handleDraw } from "../../../../lib/server/handlers";
import { getHeader, methodNotAllowed, readJson, run } from "../../../../lib/server/http";

export default async function handler(req: VercelRequest, res: VercelResponse): Promise<void> {
  if (req.method !== "POST") return methodNotAllowed(res, "POST");
  const body = await readJson(req);
  await run(res, (deps) =>
    handleDraw(deps, {
      authorization: getHeader(req, "authorization"),
      hour: body.hour,
      actor: typeof body.actor === "string" ? body.actor : "operator",
    }),
  );
}
