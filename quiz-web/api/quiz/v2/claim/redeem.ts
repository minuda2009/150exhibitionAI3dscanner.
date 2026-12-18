import type { VercelRequest, VercelResponse } from "@vercel/node";
import { handleClaimRedeem } from "../../../../lib/server/handlers";
import { getHeader, methodNotAllowed, readJson, run } from "../../../../lib/server/http";

export default async function handler(req: VercelRequest, res: VercelResponse): Promise<void> {
  if (req.method !== "POST") return methodNotAllowed(res, "POST");
  const body = await readJson(req);
  await run(res, (deps) =>
    handleClaimRedeem(deps, {
      authorization: getHeader(req, "authorization"),
      code: body.code,
      idempotencyKey: body.idempotency_key,
      redeemedAt: body.redeemed_at,
      actor: typeof body.actor === "string" ? body.actor : "operator",
    }),
  );
}
