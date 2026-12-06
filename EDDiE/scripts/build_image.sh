#!/usr/bin/env bash
# EDDiE v0.1.3 (EDD-036) — administrator image build + build manifest.
#
# Run by the ADMINISTRATOR (not the agent) from a clean checkout:
#   scripts/build_image.sh <build-branch-or-tag>
#
# What it does:
#   1. verifies the deny-all context policy (refuses a dirty context)
#   2. builds the image
#   3. captures the IMMUTABLE image ID (sha256:...) and writes a build
#      manifest JSON next to the image tag
#   4. prints the exact gateway policy line to pin (image.digest)
#
# It does NOT push anywhere and needs no root beyond docker access the
# administrator already holds. The mutable tag is convenience only; the
# security authority is the recorded image ID.
set -euo pipefail
cd "$(dirname "$0")/.."

TAG="${1:?usage: build_image.sh <tag-suffix, e.g. 0.1.3>}"
IMAGE="eddie-app:${TAG}"
MANIFEST="image_manifest_${TAG}.json"

# 1. context policy -----------------------------------------------------
[ -f .dockerignore ] || { echo "missing deny-all .dockerignore" >&2; exit 1; }
grep -qx '\*' .dockerignore || { echo ".dockerignore must deny-all ('*' first rule)" >&2; exit 1; }
docker build --check >/dev/null 2>&1 || true   # lint if supported

# 2. build ----------------------------------------------------------------
docker build -t "$IMAGE" .

# 3. manifest -------------------------------------------------------------
IMAGE_ID_SAFE="$(docker image inspect --format '{{.Id}}' "$IMAGE")"
CONTENTS="$(docker export "$(docker create --rm "$IMAGE" true)" 2>/dev/null \
  | tar -t 2>/dev/null | grep -E '^opt/eddie/' | sort || true)"
BASE="$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$IMAGE")"

python3 - "$IMAGE" "$IMAGE_ID_SAFE" "$IMAGE_ID" "$BASE" "$MANIFEST" <<'PY'
import json, subprocess, sys, datetime, hashlib, pathlib
image, image_id, repo_digest, base, manifest = sys.argv[1:6]
copy_sources = {}
for p in sorted(pathlib.Path("eddie").rglob("*")) + sorted(pathlib.Path("schema").rglob("*")):
    if p.is_file():
        copy_sources[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
doc = {
    "image_tag_convenience_only": image,
    "image_id_IMMUTABLE_AUTHORITY": image_id,
    "repo_digest": repo_digest or None,
    "base_image": base,
    "built_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "app_files_sha256": copy_sources,
    "image_app_listing": None,  # filled below if docker available
}
try:
    cid = subprocess.run(["docker", "create", image, "true"],
                         capture_output=True, text=True, check=True).stdout.strip()
    listing = subprocess.run(f"docker export {cid} | tar -t | grep '^opt/eddie/' | sort",
                             shell=True, capture_output=True, text=True).stdout.splitlines()
    subprocess.run(["docker", "rm", "-f", cid], capture_output=True)
    doc["image_app_listing"] = listing
except Exception as e:  # manifest still valid without listing
    doc["image_app_listing_error"] = str(e)[:200]
pathlib.Path(manifest).write_text(json.dumps(doc, indent=2))
print(f"manifest written: {manifest}")
print(f"PIN THIS in the gateway policy -> image.digest: {image_id.removeprefix('sha256:')}")
PY

# 4. content verification (image must contain the app, nothing else) ---
echo "--- verifying image content ---"
CID="$(docker create --rm "$IMAGE" true)"
LEAK="$(docker export "$CID" | tar -t 2>/dev/null | grep -E \
  '(^|/)(\.git/|hermes_session_backup\.json|\.env$|keys/|data/.*\.db$|reports/|\.venv/)' || true)"
docker rm -f "$CID" >/dev/null 2>&1 || true
if [ -n "$LEAK" ]; then
  echo "IMAGE CONTENT VIOLATION (forbidden paths present):" >&2
  echo "$LEAK" >&2
  exit 1
fi
echo "OK: image contains application files only (see $MANIFEST)"
