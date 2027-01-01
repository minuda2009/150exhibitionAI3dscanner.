# AI hardening plan

Status: **plan only.** No AI code was changed for this item. The current behaviour is recorded
in [`ai-service-inventory.md`](ai-service-inventory.md).

Why plan-only: the automatic AI step must never delay the laser-only result on exhibition day.
Changing its timeout, upload, and mesh-validation path needs a fake-Space test plus a full
demo-mode scan, so it should be a separate reviewed change.

## Goals

1. Bound every AI attempt so the operator always gets a laser-only result quickly.
2. Treat the remote mesh as untrusted input.
3. Keep AI credentials and customer images out of browser responses and logs.
4. Make the third-party data flow visible to the operator.
5. Keep the laptop free of Torch/CUDA and keep offline mode working.

## P0 — before relying on cloud AI at the exhibition

### A. Enforce the configured timeout

- Read `processing.ai_timeout_s` (currently unused) and apply it to the internet check and each
  Space attempt.
- Run each `gradio_client` call behind a deadline. If the deadline expires, log the Space ID and
  the elapsed time, abandon that Space, and continue to the fallback.
- Never leave a job stuck in `processing`; after the final failure, emit `result_ready` with the
  laser-only summary exactly as the current exception path does.
- Acceptance: a fake client that sleeps past the deadline returns a laser-only result within
  `ai_timeout_s` plus a small grace period, and the job lock is released.

### B. Validate the returned mesh

- Accept only regular files with `.glb`, `.obj`, `.stl`, or `.ply` suffixes.
- Reject symlinks, directories, zero-byte files, and files above a configured size cap.
- Resolve the reported path and require it to stay inside the expected download/temp directory.
- Do not parse the mesh until those checks pass.
- Keep the copied file name under `scans/<scan>/ai_mesh.<ext>`.
- Acceptance: tests for wrong extension, missing file, symlink, oversized file, and a valid small
  mesh. Invalid input must fall back to laser-only, not crash the job.

### C. Keep credentials out of public config

- Replace the full `processing` copy in `public_config()` with an explicit allowlist of display
  fields, or redact fields whose names contain `token`, `key`, `secret`, or `password`.
- Document that AI credentials belong in the environment or `config.local.json`, never in a
  browser-visible field.
- Acceptance: a test config with a fake AI token proves the token is absent from `/api/config`.

### D. Show a short privacy notice

- Add one plain sentence near **Auto AI + Merge**: the current object photo is sent to a public
  Hugging Face Space; use the laser-only result if that is not acceptable.
- Do not add a new modal, rename element IDs, or restyle the operator screen.
- Acceptance: the notice is visible before the operator starts the AI job and the existing
  button IDs and message types are unchanged.

## P1 — reliability and supply chain

- Pin the Space IDs and, where supported, a revision; otherwise record the resolved Space version
  in the operator log so a changed API is diagnosable.
- Pin or checksum the SAM 2 weight file and record its version in the scan log.
- Validate the mesh with trimesh/Open3D inside a size and triangle-count limit before merging.
- Add one retry at most, and only for a network error; never re-upload the same keyframe to both
  Spaces after a valid mesh was already returned.
- Add tests with a fake Gradio client: success, first Space failure then fallback, both fail,
  timeout, malformed result, and no internet.
- In `colab_ai.ipynb`, pin the TripoSR/VGGT commits, add checksum guidance for model weights, and
  repeat the object-only privacy rule at the top.

## P2 — optional, after the exhibition

- Support a private/self-hosted inference endpoint through configuration, with the token read
  from the environment and redacted from public config.
- Add operator-visible timing and success metrics per Space.
- Add a per-day on/off switch for cloud AI so a privacy-sensitive event can run laser-only
  without editing `config.json`.
- Revisit a small local CPU model only if it can run without Torch/CUDA and without slowing the
  laser path.

## Rollout order

1. Land the timeout and mesh-validation tests first; keep the current fallback messages.
2. Add the config allowlist and privacy notice.
3. Run a full demo-mode scan with the network disconnected, then with a fake Space, then with
   the real Spaces.
4. Update the inventory and README after the code matches the documented behaviour.

## Non-goals

- No Torch/CUDA on the exhibition laptop.
- No change to the current scan, merge, or quality-gate thresholds.
- No new CDN or web font.
- No automatic upload during capture; AI stays an explicit operator action.
