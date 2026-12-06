"""EDD-013/014/015: unified sensitive-information protection,
keyed pseudonymization and recursive sanitization.

All values here are SYNTHETIC (example.invalid / RFC/CURP checksums are
synthetic-corpus style). Positive controls prove the test could detect
the raw values if they leaked.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from eddie import identity
from eddie.config import ScanOptions
from eddie.db import DataStore
from eddie.sensitive import (PATTERNS, PROTECT_MODE, PROTECTION_VERSION,
                             REDACT_TYPES, classify_identity, protect_identity,
                             scan_text, scrub_payload, scrub_text)

EMAIL_A = "ana.sintetica@example.invalid"
EMAIL_B = "ana.otra@example.invalid"        # same initial, same domain
EMAIL_C = "ana.sintetica@otrodominio.invalid"
PHONE = "55 1234 5678"
RFC = "GOML850101HDF"   # synthetic persona-física RFC (13 chars)
CURP = "GOML850101HVERRR01"
SSN = "123-45-6789"
PAN = "4111 1111 1111 1111"   # Luhn-valid synthetic Visa test number
PASSWORD = "Sup3rs3cret!"
APIKEY = "sk-proj-abcdefghij0123456789KLMN"
TOKEN = "bearer abcdefghijklmnopQRSTUV0123"

ALL_TYPES = {"email", "phone_mx", "rfc_mx", "curp_mx", "ssn_us",
             "credit_card", "password", "api_key", "auth_token",
             "secret_assignment"}


def _detected(text: str) -> dict:
    return scan_text(text)


class TestPolicyCoverage(unittest.TestCase):
    """EDD-013: every protected class is detected AND nothing raw is
    persisted in the scan output."""

    def test_policy_table_is_complete(self):
        self.assertEqual(set(PROTECT_MODE), ALL_TYPES)
        self.assertEqual(set(PATTERNS), ALL_TYPES)
        for t in ("credit_card", "password", "api_key", "auth_token"):
            self.assertEqual(PROTECT_MODE[t], "redact")
        self.assertEqual(PROTECT_MODE["secret_assignment"], "redact")
        for t in ("email", "phone_mx", "rfc_mx", "curp_mx", "ssn_us"):
            self.assertEqual(PROTECT_MODE[t], "pseudonym")

    def test_every_class_detected_and_never_raw(self):
        samples = {
            "email": f"correo {EMAIL_A} fin",
            "phone_mx": f"tel {PHONE} fin",
            "rfc_mx": f"rfc {RFC} fin",
            "curp_mx": f"curp {CURP} fin",
            "ssn_us": f"ssn {SSN} fin",
            "credit_card": f"tarjeta {PAN} fin",
            "password": f"password: {PASSWORD}",
            "api_key": f"key={APIKEY}",
            "auth_token": f"Authorization: {TOKEN}",
            "secret_assignment": f"api_key: {APIKEY}",
        }
        for tname, text in samples.items():
            hits = _detected(text)
            self.assertIn(tname, hits, tname)
            blob = json.dumps(hits)
            raw = text.split(tname)[-1] if tname not in (
                "password", "api_key", "auth_token",
                "secret_assignment") else ""
            self.assertNotIn(EMAIL_A, blob, "email leaked")
            self.assertNotIn(PASSWORD, blob, "password leaked")
            self.assertNotIn(APIKEY, blob, "api key leaked")
            self.assertNotIn(TOKEN.split()[1], blob, "token leaked")
            self.assertNotIn(CURP, blob, "curp leaked")
            self.assertNotIn(RFC, blob, "rfc leaked")
            self.assertNotIn(SSN, blob, "ssn leaked")
            self.assertNotIn("4111 1111 1111 1111", blob, "pan leaked")
            self.assertNotIn("1111111111111111", blob, "pan digits leaked")
            self.assertEqual(hits[tname]["protection"],
                             PROTECT_MODE[tname], tname)

    def test_positive_control_audit_can_see_raw_values(self):
        """the leak checks above are meaningful: raw text DOES contain
        the values when unprocessed."""
        raw = json.dumps({"raw": f"{EMAIL_A} {CURP} {PAN}"})
        for probe in (EMAIL_A, CURP, PAN):
            self.assertIn(probe, raw)
        scrubbed = scrub_text(f"{EMAIL_A} {CURP} {PAN}")
        for probe in (EMAIL_A, CURP, PAN):
            self.assertNotIn(probe, scrubbed)
        # documented limitation: a bare high-entropy token WITHOUT any
        # field/keyword context is not detectable by pattern policy
        self.assertIn(PASSWORD, scrub_text(PASSWORD))
        # but credential field context redacts it
        self.assertNotIn(PASSWORD, json.dumps(
            scrub_payload({"password": PASSWORD})))

    def test_contextual_detection_limits_false_positives(self):
        # a bare 4-4-4-4 digit group that fails Luhn is not flagged as a
        # payment card; words like "clave" alone (no assignment) are not
        hits = _detected("pedido 1234 5678 9012 3456 y la clave del exito")
        self.assertNotIn("credit_card", hits)
        self.assertNotIn("secret_assignment", hits)

    def test_pan_never_business_identifier(self):
        kind, stored, display = protect_identity(PAN, column="card_number",
                                                 etype="credit_card")
        self.assertEqual(kind, "redacted")
        self.assertNotIn("4111", stored)
        self.assertNotIn("4111", display)


class TestPseudonymization(unittest.TestCase):
    """EDD-014/018: determinism, separation, key handling."""

    def setUp(self):
        self.p1 = identity.KeyProvider(key=os.urandom(32), version="v1")
        self.p2 = identity.KeyProvider(key=os.urandom(32), version="v1")

    def test_determinism_same_key_same_pseudonym(self):
        self.assertEqual(self.p1.pseudo("email", EMAIL_A),
                         self.p1.pseudo("email", EMAIL_A))
        self.assertEqual(self.p1.pseudo("email", " Ana@Example.Invalid "),
                         self.p1.pseudo("email", "ana@example.invalid"),
                         "normalization must fold case/whitespace")

    def test_same_initial_same_domain_stay_distinct(self):
        a = self.p1.pseudo("email", EMAIL_A)
        b = self.p1.pseudo("email", EMAIL_B)
        self.assertNotEqual(a, b)
        c = self.p1.pseudo("email", EMAIL_C)
        self.assertNotEqual(a, c)

    def test_identifier_type_domain_separation(self):
        v = "ABC123"
        self.assertNotEqual(self.p1.pseudo("rfc_mx", v),
                            self.p1.pseudo("email", v))

    def test_different_keys_do_not_match(self):
        self.assertNotEqual(self.p1.pseudo("email", EMAIL_A),
                            self.p2.pseudo("email", EMAIL_A))

    def test_key_version_rotation_changes_pseudonyms(self):
        p1 = identity.KeyProvider(key=os.urandom(32), version="v1")
        p2 = identity.KeyProvider(key=b"\x01" * 32, version="v2")
        same = identity.KeyProvider(key=b"\x01" * 32, version="v1")
        self.assertNotEqual(p2.pseudo("email", EMAIL_A),
                            same.pseudo("email", EMAIL_A),
                            "key_version must be part of the pseudonym")
        self.assertIn("v2", p2.pseudo("email", EMAIL_A))
        self.assertIn("v1", same.pseudo("email", EMAIL_A))

    def test_scope_separation(self):
        key = os.urandom(32)
        sa = identity.KeyProvider(key=key, version="v1", scope="alpha")
        sb = identity.KeyProvider(key=key, version="v1", scope="beta")
        self.assertNotEqual(sa.pseudo("email", EMAIL_A),
                            sb.pseudo("email", EMAIL_A),
                            "different scopes must not automatically match")

    def test_same_identifier_matchable_across_files(self):
        # relationship matching depends on this: same value -> same key
        rows = {self.p1.pseudo("email", EMAIL_A) for _ in range(3)}
        self.assertEqual(len(rows), 1)

    def test_pseudonym_is_not_anonymous_claim(self):
        blk = self.p1.identity_block()
        self.assertIn("not anonymization", blk["note"].lower())
        self.assertIs(blk["ephemeral_key"], False)


class TestKeyManagement(unittest.TestCase):
    """EDD-014 key provisioning: fail-safe, permissions, no printing."""

    def setUp(self):
        self._env = dict(os.environ)
        self.tmp = tempfile.TemporaryDirectory(prefix="eddie-keys-")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self._restore)

    def _restore(self):
        os.environ.clear()
        os.environ.update(self._env)
        identity.reset_provider()

    def test_missing_key_fails_safe_ephemeral(self):
        os.environ["EDDIE_PSEUDO_KEY_FILE"] = str(
            Path(self.tmp.name) / "absent.key")
        os.environ.pop("EDDIE_PSEUDO_KEY", None)
        p = identity.reset_provider()
        self.assertTrue(p.ephemeral)
        self.assertTrue(p.warnings)
        # still produces protected output (never raw)
        self.assertNotIn(EMAIL_A, p.pseudo("email", EMAIL_A))

    def test_ephemeral_pseudonyms_not_stable_across_processes(self):
        # requires that NO key is provisioned anywhere the provider
        # resolves by default (env or project secrets/)
        project_default = identity.project_root() / identity.KEY_FILE_DEFAULT
        if project_default.exists():
            self.skipTest("project pseudonym key provisioned on this host")
        os.environ.pop("EDDIE_PSEUDO_KEY", None)
        os.environ.pop("EDDIE_PSEUDO_KEY_FILE", None)
        p1 = identity.KeyProvider()  # no file/env -> ephemeral
        p2 = identity.KeyProvider()
        self.assertTrue(p1.ephemeral and p2.ephemeral)
        self.assertNotEqual(p1.pseudo("email", EMAIL_A),
                            p2.pseudo("email", EMAIL_A),
                            "ephemeral keys must not reproduce identities")

    def test_generate_key_file_permissions_and_no_material_output(self):
        tgt = Path(self.tmp.name) / "k" / "pseudo.key"
        identity.generate_key_file(tgt, version="v7")
        mode = tgt.stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)
        os.environ["EDDIE_PSEUDO_KEY_FILE"] = str(tgt)
        os.environ.pop("EDDIE_PSEUDO_KEY", None)
        blk = identity.reset_provider().identity_block()
        raw = tgt.read_bytes()
        self.assertNotIn(raw.decode("ascii").strip(), json.dumps(blk),
                         "identity_block must never contain key material")
        self.assertEqual(blk["key_version"], "v7")
        self.assertIs(blk["ephemeral_key"], False)

    def test_malformed_key_fails_safe(self):
        tgt = Path(self.tmp.name) / "bad.key"
        tgt.write_text("not-a-key-file")
        os.environ["EDDIE_PSEUDO_KEY_FILE"] = str(tgt)
        os.environ.pop("EDDIE_PSEUDO_KEY", None)
        p = identity.reset_provider()
        self.assertTrue(p.ephemeral)
        self.assertTrue(any("malformed" in w for w in p.warnings))


class TestRecursiveScrubbing(unittest.TestCase):
    """EDD-015: dict keys, nested containers, numerics, JSON strings."""

    def test_values_and_nested_containers(self):
        payload = {
            "note": f"contact {EMAIL_A}",
            "rows": [[1, PHONE], {"c": CURP}],
            "meta": {"deep": {"auth": f"password: {PASSWORD}"}},
        }
        out = scrub_payload(payload)
        blob = json.dumps(out)
        for probe in (EMAIL_A, CURP, PASSWORD):
            self.assertNotIn(probe, blob)

    def test_dict_keys_scrubbed(self):
        payload = {EMAIL_A: "subject", f"tel-{PHONE}": "x"}
        out = scrub_payload(payload)
        blob = json.dumps(out)
        self.assertNotIn(EMAIL_A, blob)
        self.assertNotIn(PHONE, blob)

    def test_no_silent_key_collision(self):
        # two distinct keys that normalize similarly must both survive
        payload = {EMAIL_A: "a", EMAIL_B: "b"}
        out = scrub_payload(payload)
        self.assertIsInstance(out, dict)
        self.assertEqual(len(out), 2)
        vals = sorted(out.values())
        self.assertEqual(vals, ["a", "b"])

    def test_numeric_identifiers_with_field_context(self):
        payload = {"telefono": 5512345678, "cantidad": 5512345678,
                   "precio": 12.5, "anio": 2025,
                   "card_number": 4111111111111111,
                   "ssn": "123-45-6789"}
        out = scrub_payload(payload)
        self.assertIsInstance(out, dict)
        self.assertNotEqual(out["telefono"], 5512345678,
                            "phone-field numeric must be pseudonymized")
        self.assertNotIn("4111111111111111", json.dumps(out),
                         "PAN numeric must be redacted")
        self.assertNotIn("123-45-6789", json.dumps(out),
                         "ssn field must be pseudonymized")
        self.assertEqual(out["cantidad"], 5512345678,
                         "ordinary business numbers must be preserved")
        self.assertEqual(out["precio"], 12.5)
        self.assertEqual(out["anio"], 2025)

    def test_json_serialized_content_scrubbed(self):
        inner = json.dumps({"email": EMAIL_A})
        out = scrub_payload({"blob": inner})
        self.assertNotIn(EMAIL_A, out["blob"])

    def test_tuples_and_mixed_sequences(self):
        out = scrub_payload((EMAIL_A, [CURP], (PASSWORD,)))
        self.assertNotIn(EMAIL_A, json.dumps(out, default=str))

    def test_credential_structured_fields(self):
        cfg = {"connection": {"user": "svc",
                              "password": PASSWORD,
                              "dsn": f"postgres://svc:{PASSWORD}@db/app"}}
        out = scrub_payload(cfg)
        blob = json.dumps(out)
        self.assertNotIn(PASSWORD, blob)


class TestPersistenceNoRaw(unittest.TestCase):
    """EDD-013/015 end-to-end: nothing raw reaches storage via payloads
    written through the scrubber, while positive controls confirm the
    detection method works on raw text."""

    def test_scrubbed_payload_survives_json_roundtrip(self):
        payload = {"e": EMAIL_A, "n": {"p": PHONE}}
        s = json.dumps(scrub_payload(payload))
        for probe in (EMAIL_A, PHONE):
            self.assertNotIn(probe, s)
        self.assertIn(EMAIL_A, json.dumps(payload), "positive control")

    def test_exception_text_scrubbed(self):
        try:
            raise ValueError(f"cannot parse {EMAIL_A}")
        except ValueError as e:
            scrubbed = scrub_text(f"{type(e).__name__}: {e}")
            self.assertNotIn(EMAIL_A, scrubbed)

    def test_protection_version_recorded(self):
        self.assertTrue(PROTECTION_VERSION)
        hits = _detected(f"x {EMAIL_A}")
        self.assertEqual(hits["email"]["protection"], "pseudonym")


class TestEntityProtection(unittest.TestCase):
    """EDD-018 protect_identity: identity key vs display, plain
    business identifiers pass through, type separation."""

    def test_plain_business_identifier_passthrough(self):
        kind, stored, disp = protect_identity("ABC-123", column="part_no")
        self.assertEqual(kind, "plain")
        self.assertEqual(stored, "ABC-123")
        self.assertEqual(disp, "ABC-123")

    def test_email_hint_becomes_pseudo_key(self):
        p = identity.KeyProvider(key=os.urandom(32), version="v1")
        identity.reset_provider(p)
        kind, stored, disp = protect_identity(EMAIL_A, column="correo",
                                              etype="email")
        self.assertEqual(kind, "pseudo")
        self.assertNotIn("ana.sintetica", stored)
        kind_b, stored_b, _ = protect_identity(EMAIL_B, column="correo",
                                               etype="email")
        self.assertNotEqual(stored, stored_b,
                            "same-initial same-domain emails must stay "
                            "distinct identity keys")

    def test_credential_hint_never_a_key(self):
        kind, stored, disp = protect_identity(PASSWORD, column="password")
        self.assertEqual(kind, "redacted")
        self.assertNotIn(PASSWORD, stored)
        # redacted keys are non-discriminative: identical redaction token,
        # so distinct secrets cannot fabricate a shared identity
        kind2, stored2, _ = protect_identity("otrosecreto123",
                                             column="password")
        self.assertEqual(stored, stored2,
                         "all redacted credentials share one token; they "
                         "must never be used as join keys")

    def test_classify_identity_column_context(self):
        self.assertEqual(classify_identity("123-45-6789", column="ssn"),
                         "ssn_us")
        self.assertIsNone(classify_identity("2025", column="anio"))


if __name__ == "__main__":
    unittest.main()
