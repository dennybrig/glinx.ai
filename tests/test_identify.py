import unittest
from pathlib import Path

from eddie.identify import identify


def ident(name: str, head: bytes):
    return identify(Path(name), head)[0]


class TestSignatureIdentification(unittest.TestCase):
    def test_pdf(self):
        self.assertEqual(ident("f.pdf", b"%PDF-1.7\n..."), "pdf")

    def test_pdf_signature_beats_extension(self):
        self.assertEqual(ident("invoice.txt", b"%PDF-1.4\n"), "pdf")

    def test_xlsx_subtype(self):
        self.assertEqual(
            ident("c.xlsx", b"PK\x03\x04" + b"\x00" * 60), "xlsx")

    def test_plain_zip(self):
        self.assertEqual(ident("a.zip", b"PK\x03\x04" + b"\x00" * 60), "zip")

    def test_sqlite(self):
        self.assertEqual(ident("d.db", b"SQLite format 3\x00" + b"\x00" * 8),
                         "sqlite")

    def test_gzip(self):
        self.assertEqual(ident("x.gz", b"\x1f\x8b\x08\x00"), "gzip")

    def test_png(self):
        self.assertEqual(ident("p.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 8),
                         "png")

    def test_jpeg(self):
        self.assertEqual(ident("p.jpg", b"\xff\xd8\xff\xe0"), "jpeg")

    def test_ole_doc_fallback(self):
        self.assertEqual(
            ident("legacy.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16),
            "doc")

    def test_rtf(self):
        self.assertEqual(ident("a.rtf", b"{\\rtf1\\ansi hello}"), "rtf")

    def test_html(self):
        self.assertEqual(ident("a.html", b"<!DOCTYPE html><html>"), "html")

    def test_extension_fallback_csv(self):
        self.assertEqual(ident("a.csv", b"x,y\n1,2\n"), "csv")

    def test_tar_ustar(self):
        hdr = b"name.txt" + b"\x00" * (257 - 8) + b"ustar\x00" + b"\x00" * 300
        self.assertEqual(ident("a.bin", hdr), "tar")

    def test_plain_text(self):
        self.assertEqual(ident("notes.unknown", b"just some words here"),
                         "text")

    def test_binary(self):
        self.assertEqual(ident("blob.unknown", b"\x01\x00\x02\x00\x03\x00"),
                         "binary")

    def test_pst(self):
        self.assertEqual(ident("mail.pst", b"!BDN" + b"\x00" * 20), "pst")


class TestMime(unittest.TestCase):
    def test_mime_returned(self):
        t, mime, method = identify(Path("a.pdf"), b"%PDF-1.5")
        self.assertEqual(mime, "application/pdf")
        self.assertEqual(method, "signature")


if __name__ == "__main__":
    unittest.main()
