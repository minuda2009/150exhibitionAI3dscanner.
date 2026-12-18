import type { VercelRequest, VercelResponse } from "@vercel/node";
import { handleSubmit } from "../../../lib/server/handlers";
import { getIp, methodNotAllowed, readJson, run } from "../../../lib/server/http";

export default async function handler(req: VercelRequest, res: VercelResponse): Promise<void> {
  if (req.method !== "POST") return methodNotAllowed(res, "POST");
  const body = await readJson(req);
  await run(res, (deps) =>
    handleSubmit(deps, {
      token: body.token,
      deviceId: body.device_id,
      nickname: body.nickname,
      answers: body.answers,
      ip: getIp(req),
    }),
  );
}
