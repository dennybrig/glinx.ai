"""EDD-036/EDD-038: image content policy and mount/persistence
configuration tests. These validate the DECLARATIVE artifacts (Dockerfile,
.dockerignore, spec argv) — they do not require a container runtime and
do not claim runtime isolation (that is EDD-034's gated territory).
"""
import re
import unittest
from pathlib import Path

from eddie.gateway import Gateway, GatewayError, validate_policy
from tests.test_gateway_v013 import policy, request, DIG

ROOT = Path(__file__).resolve().parent.parent


class TestDockerIgnore(unittest.TestCase):
    def setUp(self):
        self.lines = [l.strip() for l in (ROOT / ".dockerignore")
                      .read_text().splitlines()
                      if l.strip() and not l.strip().startswith("#")]

    def test_deny_all_baseline(self):
        self.assertEqual(self.lines[0], "*",
                         ".dockerignore must be deny-all")

    def test_only_app_trees_are_included(self):
        includes = [l for l in self.lines if l.startswith("!")]
        tops = {i.lstrip("!").split("/")[0] for i in includes}
        self.assertTrue(tops <= {"eddie", "schema"},
                        f"unexpected build inclusions: {tops}")

    def test_forbidden_patterns_explicitly_listed(self):
        blob = "\n".join(self.lines)
        for must in (".git", "hermes_session_backup.json", "*.key",
                     "*.db", ".env", ".venv", "reports", "tests",
                     "synthetic", "*.log", "data"):
            self.assertIn(must, blob, f"missing explicit exclusion: {must}")


class TestDockerfile(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / "Dockerfile").read_text()
        self.lines = [l.strip() for l in self.text.splitlines()
                      if l.strip() and not l.strip().startswith("#")]

    def test_no_blind_copy(self):
        for line in self.lines:
            if line.upper().startswith("COPY"):
                parts = line.split()
                srcs = [p for p in parts if not p.startswith("--")]
                self.assertNotIn(".", srcs[1:2],
                                 "COPY . is forbidden (EDD-036)")

    def test_copy_sources_enumerated_and_exist(self):
        copied = []
        for line in self.lines:
            if line.upper().startswith("COPY"):
                parts = [p for p in line.split()
                         if not p.startswith("--")]
                srcs, dest = parts[1:-1], parts[-1]
                for s in srcs:
                    self.assertTrue((ROOT / s).exists(),
                                    f"COPY source missing: {s}")
                    self.assertTrue(s in ("eddie/", "schema/"),
                                    f"COPY source not the app: {s}")
                    copied.append(s)
        self.assertIn("eddie/", copied)

    def test_non_root_user(self):
        self.assertIn("USER eddie", self.text)
        self.assertNotIn("USER root", self.text)
        m = re.search(r"--uid (\d+)", self.text)
        self.assertTrue(m and m.group(1) != "0")
        # uid must agree with the gateway example policy run_user
        import json
        pol = json.loads((ROOT / "ops" / "gateway_policy.example.json")
                         .read_text())
        uids = {d["run_user"]["uid"] for d in pol["datasets"].values()}
        self.assertIn(int(m.group(1)), uids,
                      "image user must match policy run_user")

    def test_exec_form_entrypoint(self):
        self.assertIn('ENTRYPOINT ["python3", "-m", "eddie.cli"]',
                      self.text)


class TestNoLiveRepoMount(unittest.TestCase):
    """EDD-036: the runtime must not mount the live development repo."""

    def test_runner_has_no_project_mount(self):
        text = (ROOT / "ops" / "run_readonly_docker.sh").read_text()
        self.assertNotIn("/opt/eddie", text)
        self.assertNotIn('-v "$PROJECT_DIR"', text)
        # no env-var reads (mentions in comments are fine; $-forms are
        # the actual authority paths)
        for var in ("$EDDIE_IMAGE", "${EDDIE_IMAGE", "$EDDIE_UID",
                    "${EDDIE_UID", "$EDDIE_GID", "${EDDIE_GID"):
            self.assertNotIn(var, text)


class TestMountConfiguration(unittest.TestCase):
    """EDD-038: explicit container paths via the execution spec."""

    def setUp(self):
        self.gw = Gateway(policy())
        _, self.spec = self.gw.evaluate(request())
        self.argv = [str(a) for a in self.spec.argv]

    def _mounts(self):
        return [self.argv[i + 1] for i, a in enumerate(self.argv)
                if a == "-v"]

    def test_explicit_paths(self):
        mounts = self._mounts()
        self.assertTrue(any(m.endswith(":/source:ro") for m in mounts))
        self.assertTrue(any(m.endswith(":/output") for m in mounts),
                        f"no rw /output mount in {mounts}")
        self.assertTrue(any(
            m.endswith(":/run/eddie/keys/pseudo.key:ro") for m in mounts))
        i = self.argv.index("--db")
        self.assertEqual(self.argv[i + 1], "/output/eddie.db")
        # report destination is inside /output
        joined = " ".join(self.argv)
        self.assertIn("/output/reports", joined)

    def test_root_filesystem_read_only(self):
        self.assertIn("--read-only", self.argv)

    def test_tmpfs_scoped(self):
        i = self.argv.index("--tmpfs")
        tmp = self.argv[i + 1]
        self.assertIn("/tmp", tmp)
        for flag in ("noexec", "nosuid", "size="):
            self.assertIn(flag, tmp)

    def test_source_output_overlap_refused_both_directions(self):
        for out in ("/srv/eddie/src",           # equal
                    "/srv/eddie/src/nested",    # output under source
                    "/srv/eddie"):              # source under output
            p = policy()
            p["datasets"]["acme-d"]["output"] = out
            with self.subTest(out=out), self.assertRaises(GatewayError):
                validate_policy(p)

    def test_normalised_overlap_refused(self):
        p = policy()
        p["datasets"]["acme-d"]["output"] = "/srv/eddie/src/."
        with self.assertRaises(GatewayError):
            validate_policy(p)

    def test_key_mount_outside_source_and_output(self):
        p = policy()
        p["datasets"]["acme-d"]["key_reference"] = "/srv/eddie/out/keys/k.key"
        with self.assertRaises(GatewayError):
            validate_policy(p)

    def test_key_never_in_env_or_argv(self):
        joined = " ".join(self.argv)
        self.assertNotIn("EDDIE_PSEUDO_KEY=", joined)
        self.assertIn("EDDIE_PSEUDO_KEY_FILE=/run/eddie/keys/pseudo.key",
                      joined)


if __name__ == "__main__":
    unittest.main()
