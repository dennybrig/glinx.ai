#!/usr/bin/env bash
# EDDiE v0.1.2 — unprivileged sandbox runner (EDD-012/§3, PARTIAL boundary).
#
# Works WITHOUT admin rights on the current host. Combines:
#   * ulimit-based resource bounds (CPU, address space, file size, procs)
#   * read-only source mount point IF the operator pre-mounts one, e.g.
#     a squashfs/9p/fuse mount, or an ACL-restricted directory owned by
#     another user — EDDiE itself never writes under --source
#   * EDDiE's own app-level guards (SafeRoot: symlink-escape, traversal,
#     special-file and file-replacement refusal; no archive extraction;
#     no active content execution; bounded reads)
#
# LIMITATIONS that make this defense-in-depth and NOT a security
# boundary (the full boundary requires ops/run_readonly_docker.sh or
# bwrap with admin enablement — see ops/ADMIN_BOUNDARY.md):
#   * NO network isolation (impossible unprivileged on this host)
#   * NO filesystem namespace: other host paths remain visible unless
#     the operator restricts them by ownership/ACL
#   * ulimit is per-process-table, not a cgroup guarantee under
#     concurrent load
set -euo pipefail

SRC="${1:?usage: run_sandboxed_local.sh /authorized/source /output-dir [eddie args...]}"
OUT="${2:?usage: run_sandboxed_local.sh /authorized/source /output-dir [eddie args...]}"
shift 2
PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"

ulimit -t "${EDDIE_ULIMIT_CPU:-600}"       # CPU seconds
ulimit -v "${EDDIE_ULIMIT_KB:-4194304}"    # 4 GiB address space
ulimit -f "${EDDIE_ULIMIT_FSIZE:-524288}"  # file size blocks (512B): 256 MiB
ulimit -u 256                              # max user processes
ulimit -n 4096                             # max open files
ulimit -c 0                                # no core dumps (may contain source content)

exec "$PROJECT_DIR/.venv/bin/python" -m eddie.cli discover \
     --source "$SRC" --full --out "$OUT" "$@"
