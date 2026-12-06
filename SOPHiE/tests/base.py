"""Shared test fixtures for SOPHiE tests."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
CORPUS = PROJECT / "synthetic" / "corpus"
REPORT = PROJECT / "synthetic" / "eddie_discovery" / "eddie_report_corpus.json"


class SophieTestCase(unittest.TestCase):
    """Base: fresh temp workspace per test; never touches project data/."""

    def setUp(self):
        self.ws = Path(tempfile.mkdtemp(prefix="sophie_test_"))
        self.addCleanup(shutil.rmtree, self.ws, ignore_errors=True)

    def corpus_copy(self) -> Path:
        dst = self.ws / "corpus"
        shutil.copytree(CORPUS, dst, symlinks=True)  # preserve symlink layout exactly
        return dst
