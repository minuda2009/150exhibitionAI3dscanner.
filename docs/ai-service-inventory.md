# AI service inventory

What it does: lists every AI model and remote service the scanner can use, what data leaves
the laptop, and what happens when the service is offline.
How to run: read this before enabling the automatic AI step or using the Colab backup.

## Scope

This inventory covers the AI path only: SAM 2 masking, keyframe selection, image-to-3D
generation, and the optional VGGT point cloud. The cloud quiz is a separate service; see
[`quiz-offline-checklist.md`](quiz-offline-checklist.md).

The scanner never sends hardware commands, configuration files, quiz data, visitor names, or
claim codes to an AI service. The only object sent automatically is one masked keyframe image.

The AI precheck also opens a TCP connection to `server.internet_check_host` (default
`1.1.1.1:443`) through `check_internet_reachable()`. It sends no image or application data. The
cloud quiz uses `quiz.public_url` separately; it is covered by the quiz checklist, not this
inventory.

## Services

| Service or model | Runs on | Trigger | Network destination | Data sent | Data returned | Credentials |
| --- | --- | --- | --- | --- | --- | --- |
| SAM 2 tiny (`sam2_t.pt`, Ultralytics) | Kiosk laptop CPU | `POST /api/process/<scan>/mask`; also before keyframes if masks are missing | `github.com/ultralytics/assets/releases` during first download only; inference is local | None | Model weights | None |
| TRELLIS Space (`JeffreyXiang/TRELLIS`) | Hugging Face Space (third party) | `POST /api/process/<scan>/ai` when the internet check passes | `huggingface.co` and the Space's `*.hf.space` host over HTTPS, through `gradio_client` | One PNG: the sharpest, best-lit masked side keyframe | A mesh file (`.glb`, `.obj`, `.stl`, or `.ply`) | Anonymous; no token is configured in `config.json` or `config.local.json` |
| TripoSR Space (`stabilityai/TripoSR`) | Hugging Face Space (third party) | Same route, only after the TRELLIS Space fails | Same as TRELLIS | Same single keyframe PNG | A mesh file | Anonymous |
| Colab TripoSR | Google Colab T4, manual operator run | Operator uploads `keyframes.zip` and runs `colab_ai.ipynb` | Google Drive and Colab; `github.com/VAST-AI-Research/TripoSR`; `huggingface.co/stabilityai/TripoSR` | `keyframes.zip`, containing 8–16 masked/lit keyframes | `mesh.obj` imported through the operator screen | The operator's Google account and Drive mount |
| Colab VGGT (optional) | Google Colab T4, manual operator run | `RUN_VGGT = True` in `colab_ai.ipynb` | Google Drive and Colab; `github.com/facebookresearch/vggt`; `huggingface.co/facebook/VGGT-1B` | The same keyframes | `points.ply` | The operator's Google account and Drive mount |

## Data flow

1. The laptop captures photos and lasers on `Scanner3D`. Nothing leaves the laptop during capture.
2. `scanner/mask.py` runs SAM 2 locally and writes masks under `scans/<scan>/masks/`.
3. `scanner/pick_keyframes.py` writes masked, lit PNGs under `scans/<scan>/keyframes/`.
4. `run_huggingface_ai()` picks one PNG and uploads it to the configured Hugging Face Space.
5. The returned mesh is copied to `scans/<scan>/ai_mesh.<ext>`.
6. `scanner/merge.py` aligns and scales that mesh against the local laser point cloud.
7. If the internet check fails, the Space fails, or the mesh is unusable, the backend finishes
   with the laser-only model and offers **Retry AI** later.

The automatic AI path is opt-in: the operator must press **Auto AI + Merge**. It is not started
by capture, by a visitor action, or by the quiz.

## Secrets and privacy

- No AI token is stored in the repository, `config.json`, or `config.local.example.json`.
- `HF_TOKEN`, if set in the laptop environment, may be picked up implicitly by
  `huggingface_hub` or `gradio_client`. The project does not read or log it.
- `public_config()` exposes the whole `processing` block to browsers. Do not put a token,
  password, or private endpoint credential in `processing`.
- The image may show the object's background and the exhibition room. Do not scan people,
  identity documents, screens, or anything the visitor has not agreed to share.
- Hugging Face Spaces and Google Colab are third-party services. Their retention, logging, and
  model-use terms are outside the scanner's control. Use the Colab backup only with the same
  object-only rule.
- The automatic path is not a private service. A public Space can be unavailable, changed, or
  rate-limited without notice.

## Current limits

- `processing.ai_timeout_s` exists in `config.json` but is not read by the backend. A slow Space
  can hold the job until `gradio_client` or the network times out.
- The downloaded mesh is extension-checked, but its contents are not size-limited or fully
  validated before Open3D/trimesh parse it.
- Space IDs are configuration values, not pinned revisions. A Space update can change its API.
- The Colab notebook clones Git repositories from their default branches and downloads model
  weights without a checksum.

See [`ai-hardening-plan.md`](ai-hardening-plan.md) for the proposed fixes. That document is a
plan only; the changes are not implemented yet.
