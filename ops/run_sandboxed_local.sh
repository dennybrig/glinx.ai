#!/usr/bin/env bash
# EDDiE v0.1.1 — unprivileged sandbox runner (EDD-012, partial boundary).
#
# Works WITHOUT admin rights on the current host. Combines:
#   * ulimit-based resource bounds (CPU, address space, file size, procs)
#   * read-only source mount point IF the operator pre-mounts one, e.g.
#     a squashfs/9p/fuse mount, or an ACL-restricted directory owned by
#     another user — EDDiE itself never writes under --source
#   * EDDiE's own app-level guards (symlink-escape refusal, root refusal,
#     no archive extraction, no active content execution)
# This is defense-in-depth, NOT a security boundary by itself: the
# full boundary requires the container procedure in run_readonly_docker.sh.
set -euo pipefail

SRC="${1:?usage: run_sandboxed_local.sh /authorized/source /output-dir [eddie args...]}"
OUT="${2:?usage: run_sandboxed_local.sh /authorized/source /output-dir [eddie args...]}"
shift 2
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

ulimit -t "${EDDIE_ULIMIT_CPU:-600}"       # CPU seconds
ulimit -v "${EDDIE_ULIMIT_KB:-4194304}"    # 4 GiB address space
ulimit -f "${EDDIE_ULIMIT_FSIZE:-1048576}" # 512 MiB output files (1024-byte blocks *1024? bash uses blocks)
ulimit -u 256                              # max user processes
ulimit -n 4096                             # max open files

exec "$PROJECT_DIR/.venv/bin/python" -m eddie discover \
     --source "$SRC" --full --out "$OUT" "$@"
