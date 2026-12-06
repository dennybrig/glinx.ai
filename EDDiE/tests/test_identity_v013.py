"""EDD-028 (cryptographic tag length) and EDD-032 (corporate-mode key
policy) regression tests.

No test ever prints or embeds production key material; all keys here
are throwaway synthetic fixtures created inside tempdirs.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
BIN = PROJECT / "bin" / "eddie"

from eddie import identity
from eddie.config import ScanOptions, stage_policy_hash


def _env(**kw):
    """Set env vars for this test, restoring afterwards."""
    def apply():
        for k, v in kw.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        identity.invalidate_provider()
    apply()
    def restore():
        for k in kw:
            os.environ.pop(k, None)
        identity.invalidate_provider()
    return restore


def _keyfile(tmpdir: Path, version="v1", nbytes=32, mode=0o600,
             raw_hex=None, name="k.key"):
    p = tmpdir / name
    mat = raw_hex if raw_hex is not None else "ab" * nbytes
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"{version}:{mat}\n")
    os.chmod(p, mode)
    return p


class TestTagLength(unittest.TestCase):
    """EDD-028: effective tag entropy >= 128 bits, scheme separation."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        kf = _keyfile(self.tmpdir)
        self.addCleanup(_env(EDDIE_PSEUDO_KEY_FILE=str(kf),
                             EDDIE_PSEUDO_SCOPE="unit-scope",
                             EDDIE_MODE=None))

    def test_tag_is_26_chars_130_bits(self):
        prov = identity.get_provider()
        p = prov.pseudo("email", "ana.operez@example.invalid")
        tag = p.split("~", 1)[1]
        self.assertEqual(len(tag), identity.TAG_CHARS)
        self.assertGreaterEqual(identity.TAG_CHARS * 5, 128)
        self.assertEqual(identity.TAG_CHARS * 5, 130)

    def test_deterministic_within_context(self):
        prov = identity.get_provider()
        self.assertEqual(prov.pseudo("email", "x@example.invalid"),
                         prov.pseudo("email", "X@EXAMPLE.invalid"))

    def test_legacy_16_char_tag_never_produced(self):
        prov = identity.get_provider()
        p = prov.pseudo("email", "x@example.invalid")
        tag = p.split("~", 1)[1]
        self.assertNotEqual(len(tag), 16,
                            "v0.1.2 80-bit truncation must not recur")
        # and the legacy MAC layout (no scheme constant, [:16]) must
        # yield a DIFFERENT string for the same key: domains disjoint
        msg = identity._SEP.join((prov.scope, prov.version, "email",
                                  "x@example.invalid"))
        import hmac as _h, hashlib
        legacy = base64.b32encode(
            _h.new(prov._key, msg.encode(), hashlib.sha256)
            .digest()).decode().rstrip("=").lower()[:16]
        self.assertNotEqual(tag, legacy)

    def test_type_scope_version_separation(self):
        prov = identity.get_provider()
        v = "0123456789"
        self.assertNotEqual(prov.pseudo("email", v),
                            prov.pseudo("phone_mx", v))
        p2 = identity.KeyProvider(key=prov._key, version=prov.version,
                                  scope="other-scope")
        self.assertNotEqual(p2.pseudo("email", "x@example.invalid"),
                            prov.pseudo("email", "x@example.invalid"))
        p3 = identity.KeyProvider(key=prov._key, version="v2",
                                  scope="unit-scope")
        self.assertNotEqual(p3.pseudo("email", "x@example.invalid"),
                            prov.pseudo("email", "x@example.invalid"))

    def test_identity_block_states_effective_bits(self):
        blk = identity.get_provider().identity_block()
        self.assertIn("130-bit", blk["scheme"])
        self.assertEqual(blk["mode"], "synthetic")
        self.assertEqual(len(blk["identity_fingerprint"]), 11)


class TestCorporateKeyPolicy(unittest.TestCase):
    """EDD-032: fail-closed provisioning matrix."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def _try_corporate(self, **env):
        base = dict(EDDIE_MODE="corporate",
                    EDDIE_PSEUDO_SCOPE="acme-mx",
                    EDDIE_PSEUDO_KEY=None,
                    EDDIE_PSEUDO_KEY_FILE=None,
                    EDDIE_PSEUDO_KEY_VERSION=None)
        base.update(env)
        restore = _env(**base)
        try:
            prov = identity.KeyProvider()
            return prov, None
        except identity.CorporateKeyError as e:
            return None, str(e)
        finally:
            restore()

    def test_absent_key_refused(self):
        _, err = self._try_corporate(EDDIE_PSEUDO_KEY_FILE=str(
            self.tmpdir / "nope.key"))
        self.assertIn("no pseudonym key", err)

    def test_malformed_key_refused(self):
        kf = _keyfile(self.tmpdir, raw_hex="not-hex!!")
        _, err = self._try_corporate(EDDIE_PSEUDO_KEY_FILE=str(kf))
        self.assertIn("malformed", err)

    def test_short_key_refused(self):
        kf = _keyfile(self.tmpdir, nbytes=16)  # 128 bits < 256 floor
        _, err = self._try_corporate(EDDIE_PSEUDO_KEY_FILE=str(kf))
        self.assertIn("minimum 256 bits", err)

    def test_loose_permissions_refused(self):
        kf = _keyfile(self.tmpdir, mode=0o644)
        _, err = self._try_corporate(EDDIE_PSEUDO_KEY_FILE=str(kf))
        self.assertIn("mode 644", err)

    def test_default_scope_refused(self):
        kf = _keyfile(self.tmpdir)
        _, err = self._try_corporate(EDDIE_PSEUDO_KEY_FILE=str(kf),
                                     EDDIE_PSEUDO_SCOPE="default-scope")
        self.assertIn("explicit enterprise identity scope", err)

    def test_env_key_refused(self):
        _, err = self._try_corporate(
            EDDIE_PSEUDO_KEY="v1:" + "cd" * 32)
        self.assertIn("does not accept EDDIE_PSEUDO_KEY", err)

    def test_version_mismatch_refused(self):
        kf = _keyfile(self.tmpdir, version="v1")
        _, err = self._try_corporate(EDDIE_PSEUDO_KEY_FILE=str(kf),
                                     EDDIE_PSEUDO_KEY_VERSION="v9")
        self.assertIn("does not match", err)

    def test_valid_provisioning_accepted(self):
        kf = _keyfile(self.tmpdir, version="v3")
        prov, err = self._try_corporate(EDDIE_PSEUDO_KEY_FILE=str(kf),
                                        EDDIE_PSEUDO_KEY_VERSION="v3")
        self.assertIsNone(err, err)
        self.assertEqual(prov.version, "v3")
        self.assertFalse(prov.ephemeral)
        self.assertEqual(prov.identity_block()["mode"], "corporate")

    def test_synthetic_mode_still_allows_ephemeral(self):
        restore = _env(EDDIE_MODE=None, EDDIE_PSEUDO_KEY_FILE=None,
                       EDDIE_PSEUDO_KEY=None)
        try:
            prov = identity.KeyProvider()
            self.assertTrue(prov.ephemeral)
            self.assertEqual(prov.identity_block()["mode"], "synthetic")
        finally:
            restore()

    def test_fingerprint_tracks_key_version_scope(self):
        kf1 = _keyfile(self.tmpdir, version="v1")
        kf1b = _keyfile(self.tmpdir, version="v1", raw_hex="cd" * 32,
                        name="k_other_material.key")
        kf2 = self.tmpdir / "v2.key"
        kf2.write_text("v2:" + "ab" * 32 + "\n")
        kf2.chmod(0o600)
        kf2b = self.tmpdir / "v2b.key"
        kf2b.write_text("v1:" + "ab" * 32 + "\n")
        kf2b.chmod(0o600)

        def fp(**env):
            base = dict(EDDIE_MODE=None, EDDIE_PSEUDO_KEY=None,
                        EDDIE_PSEUDO_KEY_VERSION=None)
            base.update(env)
            restore = _env(**base)
            try:
                return identity.KeyProvider().rotation_fingerprint()
            finally:
                restore()

        fp_a = fp(EDDIE_PSEUDO_KEY_FILE=str(kf1),
                  EDDIE_PSEUDO_SCOPE="s1")
        self.assertEqual(fp_a, fp(EDDIE_PSEUDO_KEY_FILE=str(kf1),
                                  EDDIE_PSEUDO_SCOPE="s1"))
        self.assertNotEqual(fp_a, fp(EDDIE_PSEUDO_KEY_FILE=str(kf1),
                                     EDDIE_PSEUDO_SCOPE="s2"))
        self.assertNotEqual(fp_a, fp(EDDIE_PSEUDO_KEY_FILE=str(kf2),
                                     EDDIE_PSEUDO_SCOPE="s1"))
        # different key material, same labels -> different fingerprint
        self.assertNotEqual(fp(EDDIE_PSEUDO_KEY_FILE=str(kf1),
                               EDDIE_PSEUDO_SCOPE="s1"),
                            fp(EDDIE_PSEUDO_KEY_FILE=str(kf1b),
                               EDDIE_PSEUDO_SCOPE="s1"))

    def test_key_change_invalidates_stage_policy_hash(self):
        opt = ScanOptions()
        kf1 = _keyfile(self.tmpdir, version="v1")
        kf2 = self.tmpdir / "rot.key"
        kf2.write_text("v2:" + "ef" * 32 + "\n")
        kf2.chmod(0o600)

        def ph(**env):
            base = dict(EDDIE_MODE=None, EDDIE_PSEUDO_KEY=None)
            base.update(env)
            restore = _env(**base)
            try:
                return stage_policy_hash(
                    "sensitive", opt,
                    extra={"identity": identity.KeyProvider()
                           .rotation_fingerprint()})
            finally:
                restore()

        h1 = ph(EDDIE_PSEUDO_KEY_FILE=str(kf1),
                EDDIE_PSEUDO_SCOPE="s1")
        self.assertEqual(h1, ph(EDDIE_PSEUDO_KEY_FILE=str(kf1),
                                EDDIE_PSEUDO_SCOPE="s1"))
        self.assertNotEqual(h1, ph(EDDIE_PSEUDO_KEY_FILE=str(kf2),
                                   EDDIE_PSEUDO_SCOPE="s1"))
        self.assertNotEqual(h1, ph(EDDIE_PSEUDO_KEY_FILE=str(kf1),
                                   EDDIE_PSEUDO_SCOPE="s2"))


class TestCrossProcessAndCli(unittest.TestCase):
    """EDD-032: identity stability across processes; CLI fail-closed."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _pseudo_in_process(self, kf, scope="proc-scope", mode=None):
        env = dict(os.environ)
        env.pop("EDDIE_PSEUDO_KEY", None)
        env.pop("EDDIE_PSEUDO_SCOPE", None)
        env.pop("EDDIE_MODE", None)
        env.pop("EDDIE_PSEUDO_KEY_VERSION", None)
        env["EDDIE_PSEUDO_KEY_FILE"] = str(kf)
        env["EDDIE_PSEUDO_SCOPE"] = scope
        if mode:
            env["EDDIE_MODE"] = mode
        r = subprocess.run(
            [sys.executable, "-s", "-c",
             "from eddie.identity import get_provider;"
             "print(get_provider().pseudo('email','x@example.invalid'))"],
            capture_output=True, text=True, env=env, cwd=PROJECT,
            timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr[-300:])
        return r.stdout.strip()

    def test_same_key_same_pseudonym_across_processes(self):
        kf = _keyfile(self.tmpdir)
        a = self._pseudo_in_process(kf)
        b = self._pseudo_in_process(kf)
        self.assertEqual(a, b)
        self.assertEqual(len(a.split("~", 1)[1]), identity.TAG_CHARS)

    def test_rotated_key_changes_pseudonym_across_processes(self):
        kf1 = _keyfile(self.tmpdir)
        kf2 = self.tmpdir / "rot.key"
        kf2.write_text("v2:" + "ef" * 32 + "\n")
        kf2.chmod(0o600)
        self.assertNotEqual(self._pseudo_in_process(kf1),
                            self._pseudo_in_process(kf2))

    def _cli(self, *args, env_extra):
        env = dict(os.environ)
        env.pop("EDDIE_PSEUDO_KEY", None)
        env.pop("EDDIE_PSEUDO_KEY_VERSION", None)
        env.update(env_extra)
        return subprocess.run([str(BIN), *args], capture_output=True,
                              text=True, env=env, cwd=PROJECT,
                              timeout=180)

    def test_cli_corporate_without_key_exits5(self):
        corpus = self.tmpdir / "src"
        corpus.mkdir()
        (corpus / "a.txt").write_text("hola\n")
        r = self._cli("--db", str(self.tmpdir / "x.db"), "--json",
                      "discover", "--source", str(corpus), "--full",
                      "--report-format", "json",
                      "--out", str(self.tmpdir / "rep"),
                      env_extra=dict(EDDIE_MODE="corporate",
                                     EDDIE_PSEUDO_SCOPE="acme-mx",
                                     EDDIE_PSEUDO_KEY_FILE=str(
                                         self.tmpdir / "absent.key")))
        self.assertEqual(r.returncode, 5)
        d = json.loads(r.stdout)
        self.assertEqual(d["status"], "security_refusal")
        self.assertIn("no pseudonym key", d["message"])
        # NO inventory was written - failed closed before work
        self.assertFalse((self.tmpdir / "x.db").exists()
                         and (self.tmpdir / "x.db").stat().st_size > 0)

    def test_cli_corporate_loose_perm_exits5(self):
        corpus = self.tmpdir / "src2"
        corpus.mkdir()
        (corpus / "a.txt").write_text("hola\n")
        kf = _keyfile(self.tmpdir, mode=0o644)
        r = self._cli("--db", str(self.tmpdir / "y.db"), "--json",
                      "discover", "--source", str(corpus),
                      env_extra=dict(EDDIE_MODE="corporate",
                                     EDDIE_PSEUDO_SCOPE="acme-mx",
                                     EDDIE_PSEUDO_KEY_FILE=str(kf)))
        self.assertEqual(r.returncode, 5)
        self.assertIn("mode 644", json.loads(r.stdout)["message"])

    def test_cli_keys_status_diagnoses_without_crashing(self):
        r = self._cli("--json", "keys", "status",
                      env_extra=dict(EDDIE_MODE="corporate",
                                     EDDIE_PSEUDO_SCOPE="acme-mx",
                                     EDDIE_PSEUDO_KEY_FILE=str(
                                         self.tmpdir / "absent.key")))
        self.assertEqual(r.returncode, 5)
        d = json.loads(r.stdout)
        self.assertEqual(d["command"], "keys.status")
        self.assertEqual(d["corporate_validation"], "FAILED")
        self.assertNotIn("abab", r.stdout + r.stderr)  # no key material


if __name__ == "__main__":
    unittest.main()