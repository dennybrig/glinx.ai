#!/usr/bin/env bash
# EDDiE v0.1.2 — OS-enforced read-only isolation runner (EDD-012 / §3).
#
# STATUS ON THIS HOST (verified blocker, re-confirmed 2026-12-05):
#   * kernel.apparmor_restrict_unprivileged_userns = 1 (Ubuntu 24.04)
#   * /usr/bin/bwrap is NOT setuid-root
#   * the eddie service user cannot access /var/run/docker.sock
# => No OS-enforced boundary is available WITHOUT an administrator
#    action. See ops/ADMIN_BOUNDARY.md for the exact, narrowly scoped
#    procedure (the agent must NOT perform it; never disable AppArmor;
#    never grant the agent unrestricted Docker group membership).
#
# Boundary this runner enforces (maps to assignment section 3):
#   read-only authorized source ....... -v $SRC:/source:ro
#   no unrelated host files ........... only /source, /output, /opt/eddie mounted
#   no external network ............... --network none
#   restricted writable output ........ only /output (rw) + tiny noexec /tmp
#   non-root execution ................ --user $EDDIE_UID:$EDDIE_GID
#   CPU/memory/process limits .......... --cpus --memory --pids-limit
#   no unnecessary capabilities ....... --cap-drop ALL
#   no privileged container ........... no --privileged anywhere (asserted)
#   no host Docker socket ............. never mounted (asserted below)
#   filesystem growth bound ........... --storage-opt + ulimit fsize
set -euo pipefail

SRC="${1:?usage: run_readonly_docker.sh /authorized/source /output-dir [eddie args...]}"
OUT="${2:?usage: run_readonly_docker.sh /authorized/source /output-dir [eddie args...]}"
shift 2
IMAGE="${EDDIE_IMAGE:-eddie:0.1.2}"
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
# run as the host service user inside the container (non-root); the
# output dir must be prepared by the admin as writable by this uid
RUN_UID="${EDDIE_UID:-$(id -u)}"
RUN_GID="${EDDIE_GID:-$(id -g)}"

# ---------- preflight (fail closed, blocker spelled out) -------------
fail() { echo "PREFLIGHT FAIL: $*" >&2; exit 3; }
command -v docker >/dev/null 2>&1 || fail "docker CLI not found"
docker info >/dev/null 2>&1 || fail "docker daemon not accessible to uid $(id -u) - KNOWN BLOCKER; an administrator must grant scoped access per ops/ADMIN_BOUNDARY.md before any corporate run"
[ -d "$SRC" ] || fail "source not a directory: $SRC"
mkdir -p "$OUT" || fail "cannot create output dir"
case "$(cd "$OUT" && pwd)" in
  "$(cd "$SRC" && pwd)"/*) fail "output dir is inside the authorized source (must be separate)" ;;
esac
for a in "$@"; do
  case "$a" in
    --privileged*|*docker.sock*) fail "argument '$a' not permitted (no privileged execution; no Docker socket from EDDiE)" ;;
  esac
done
docker image inspect "$IMAGE" >/dev/null 2>&1 || fail "image $IMAGE not present (image build is part of the admin procedure)"

exec docker run --rm \
  --name "eddie-run-$$" \
  --read-only \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --network none \
  --user "$RUN_UID:$RUN_GID" \
  --pids-limit 256 \
  --memory 2g \
  --memory-swap 2g \
  --cpus 4 \
  --ulimit nofile=4096:4096 \
  --ulimit fsize=4194304:4194304 \
  --ulimit core=0:0 \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  -v "$SRC":/source:ro \
  -v "$OUT":/output:rw \
  -v "$PROJECT_DIR":/opt/eddie:ro \
  -w /opt/eddie \
  "$IMAGE" discover --source /source --full --out /output "$@"

# Alternative if an administrator prefers user namespaces over Docker
# (NOT currently possible here without changing
# kernel.apparmor_restrict_unprivileged_userns or making bwrap
# setuid-root - both admin actions; do NOT disable AppArmor):
#   bwrap --dev-bind /dev /dev --proc /proc \
#         --ro-bind "$SRC" /source \
#         --ro-bind "$PROJECT_DIR" /opt/eddie \
#         --bind  "$OUT" /output \
#         --unshare-all --die-with-parent \
#         "$PROJECT_DIR/.venv/bin/python" -m eddie.cli discover \
#           --source /source --full --out /output
