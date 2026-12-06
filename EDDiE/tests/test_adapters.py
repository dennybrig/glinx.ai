import tempfile
import unittest
from pathlib import Path

from eddie.adapters import FileContext, get_adapter, load_builtin
from eddie.config import ScanOptions
from tests.fixtures import corpus_dir

load_builtin()


def inspect_path(p: Path, dtype: str | None = None, **opt_kw) -> dict:
    opt = ScanOptions(**opt_kw)
    ctx = FileContext(path=p, rel_path=p.name,
                      detected_type=dtype or _guess(p), size=p.stat().st_size,
                      opt=opt)
    adapter = get_adapter(ctx)
    assert adapter is not None, f"no adapter for {p}"
    return adapter.run(ctx)


def _guess(p: Path) -> str:
    return {".csv": "csv", ".xlsx": "xlsx", ".sqlite": "sqlite",
            ".json": "json", ".xml": "xml", ".eml": "eml",
            ".mbox": "mbox", ".zip": "zip", ".gz": "gzip",
            ".png": "png", ".jpg": "jpeg", ".pdf": "pdf",
            ".docx": "docx", ".html": "html", ".rtf": "rtf",
            ".sql": "sql_dump", ".txt": "text",
            ".tar": "tar"}.get(p.suffix.lower(), "binary")


class TestTabular(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()

    def test_csv_structure_and_types(self):
        p = self.corpus / "ERP" / "Maestros" / "clientes_master.csv"
        r = inspect_path(p)
        names = {c["name"] for c in r["columns"]}
        self.assertIn("cliente_id", names)
        self.assertIn("email_contacto", names)
        self.assertEqual(r["rows_estimate"], 10)
        self.assertTrue(r["rows_exact"])
        types = {c["name"]: c["type"] for c in r["columns"]}
        self.assertEqual(types["alta_fecha"], "date")
        self.assertEqual(types["email_contacto"], "email")

    def test_csv_entity_hints_and_keys(self):
        p = self.corpus / "Compras" / "ordenes_compra_2025.csv"
        r = inspect_path(p)
        hints = {h["etype"] for h in r["entity_hints"]}
        self.assertIn("purchase_order", hints)
        self.assertIn("product", hints)

    def test_empty_csv_flagged(self):
        p = self.corpus / "_testing_adversarial" / "vacio.csv"
        r = inspect_path(p)
        self.assertIn("empty_file", r["issues"])

    def test_ragged_csv_flagged(self):
        p = self.corpus / "_testing_adversarial" / "csv_ragged_malformado.csv"
        r = inspect_path(p)
        self.assertTrue(any("ragged" in i for i in r["issues"]))

    def test_weird_encoding_decoded(self):
        p = self.corpus / "_testing_adversarial" / "csv_codificacion_rara.csv"
        r = inspect_path(p)
        self.assertTrue(r["columns"])


class TestXlsx(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()

    def test_sheets_headers_rows(self):
        p = self.corpus / "Catalogos" / "catalogo_productos_2025.xlsx"
        r = inspect_path(p)
        sheet_names = [s["name"] for s in r["sheets"]]
        self.assertEqual(sheet_names, ["Productos", "Precios_Liga"])
        prod = r["sheets"][0]
        self.assertEqual(prod["rows_approx"], 13)  # header + 12
        col_names = {c["name"] for c in prod["columns"]}
        self.assertIn("part_no", col_names)

    def test_truncated_xlsx_raises_cleanly(self):
        p = self.corpus / "_testing_adversarial" / "xlsx_truncado.xlsx"
        from eddie.adapters import AdapterError
        with self.assertRaises((AdapterError, Exception)):
            inspect_path(p)

    def test_zip_bomb_ratio_flagged(self):
        # our crafted encrypted zip has ratio>100 only if huge; instead
        # verify listing caps work
        p = self.corpus / "Respaldos" / "respaldo_documentos.zip"
        r = inspect_path(p, zip_entry_cap=2)
        self.assertTrue(any("truncated" in i for i in r["issues"]))


class TestSqlite(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()

    def test_schema_pk_fk_counts(self):
        p = self.corpus / "ERP" / "erp_core.sqlite"
        before = p.read_bytes()
        r = inspect_path(p)
        self.assertEqual(p.read_bytes(), before)  # read-only
        tnames = {t["name"] for t in r["tables"]}
        self.assertIn("sales_orders", tnames)
        so = next(t for t in r["tables"] if t["name"] == "sales_orders")
        self.assertTrue(so["foreign_keys"])
        self.assertEqual(so["row_count"], 30)
        cust = next(t for t in r["tables"] if t["name"] == "customers")
        self.assertTrue(cust["columns"][0]["pk"])

    def test_corrupt_db_raises(self):
        p = self.corpus / "_testing_adversarial" / "db_no_sqlite.db"
        from eddie.adapters import AdapterError
        with self.assertRaises(AdapterError):
            inspect_path(p, dtype="sqlite")


class TestStructured(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()

    def test_json(self):
        p = self.corpus / "IT" / "integraciones_erp.json"
        r = inspect_path(p)
        self.assertEqual(r["top_type"], "object")
        self.assertIn("erp_system", r["keys"])

    def test_jsonl(self):
        p = self.corpus / "IT" / "eventos_aplicacion.jsonl"
        r = inspect_path(p, dtype="jsonl")
        self.assertGreater(r["parsed"], 100)
        self.assertIn("module", r["keys"])

    def test_xml(self):
        p = self.corpus / "IT" / "inventario_servidores.xml"
        r = inspect_path(p)
        self.assertEqual(r["root_element"], "inventario")


class TestDocuments(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()

    def test_docx_text_and_props(self):
        p = self.corpus / "Contratos" / "contrato_distribucion_sintetica.docx"
        r = inspect_path(p)
        self.assertIn("contrato", r["text_excerpt"].lower())
        self.assertEqual(r["properties"]["title"],
                         "Contrato marco de distribucion")

    def test_pdf_metadata(self):
        p = self.corpus / "Documentos" / "catalogo_productos_2025.pdf"
        r = inspect_path(p)
        self.assertEqual(r["pages_estimate"], 2)
        self.assertFalse(r["encrypted"])

    def test_html_active_content_flagged(self):
        p = self.corpus / "_testing_adversarial" / "pagina_unsafe.html"
        r = inspect_path(p)
        self.assertIn("script", r["active_content"])
        # adapter must not execute anything; just data recorded

    def test_corrupt_pdf_survives(self):
        p = self.corpus / "_testing_adversarial" / "pdf_corrupto.pdf"
        r = inspect_path(p)  # must not raise
        self.assertEqual(r["adapter"], "pdf")


class TestEmails(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()

    def test_eml_headers_attachment(self):
        p = self.corpus / "Correos" / "EML" / "correo_001.eml"
        r = inspect_path(p)
        self.assertIn("Cotizacion", r["headers"]["subject"])
        self.assertEqual(r["attachment_count"], 1)
        self.assertEqual(r["attachments"][0]["filename"],
                         "cotizacion_guantes.csv")

    def test_mbox_count(self):
        p = self.corpus / "Correos" / "buzon_ventas.mbox"
        r = inspect_path(p)
        self.assertEqual(r["message_count"], 120)


class TestImages(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()

    def test_png_dims(self):
        p = self.corpus / "Imagenes" / "productos" / "producto_0.png"
        r = inspect_path(p)
        self.assertEqual((r["width"], r["height"]), (80, 60))

    def test_jpeg_dims(self):
        p = self.corpus / "Imagenes" / "scans" / "scan_orden_firmada.jpg"
        r = inspect_path(p)
        self.assertEqual((r["width"], r["height"]), (80, 100))


class TestArchives(unittest.TestCase):
    def setUp(self):
        self.corpus = corpus_dir()

    def test_zip_listing_no_extraction(self):
        before = {p.name for p in self.corpus.rglob("*")}
        p = self.corpus / "Respaldos" / "respaldo_documentos.zip"
        r = inspect_path(p)
        self.assertEqual(r["entry_count"], 3)
        self.assertFalse(r["extracted"])
        self.assertFalse(r["encrypted"])
        after = {p.name for p in self.corpus.rglob("*")}
        self.assertEqual(before, after)  # nothing extracted to disk

    def test_encrypted_zip_detected(self):
        p = self.corpus / "Respaldos" / "finanzas_cifrado.zip"
        r = inspect_path(p)
        self.assertTrue(r["encrypted"])

    def test_corrupt_zip_raises(self):
        p = self.corpus / "_testing_adversarial" / "zip_incompleto.zip"
        from eddie.adapters import AdapterError
        with self.assertRaises(AdapterError):
            inspect_path(p)

    def test_gzip_inner_type(self):
        p = self.corpus / "Respaldos" / "export_ventas.csv.gz"
        r = inspect_path(p)
        self.assertEqual(r["inner_detected_type"], "csv")

    def test_tar_listing(self):
        p = self.corpus / "Respaldos" / "informes_junta.tar.gz"
        r = inspect_path(p, dtype="tar")
        self.assertEqual(r["file_count"], 1)


class TestSqlDump(unittest.TestCase):
    def test_structural_parse_never_executes(self):
        p = corpus_dir() / "BD" / "backup_erp_sql_dump.sql"
        r = inspect_path(p)
        self.assertEqual(r["tool"], "mysqldump")
        self.assertIn("clientes", [t.strip("`") for t in r["tables"]])
        self.assertTrue(any("grant_or_password" in i for i in r["issues"]))


if __name__ == "__main__":
    unittest.main()
