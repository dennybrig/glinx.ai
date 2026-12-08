"""CD4-006: DQ intent routing tests — the new intents must match their
questions and must NOT steal existing ones."""
import unittest

from eva.interpretation.rules import interpret


def intent_of(q: str) -> str | None:
    return interpret(q).intent


class DqIntentTests(unittest.TestCase):
    def test_data_quality_questions(self):
        for q in ["What problems exist in our enterprise data?",
                  "Are there data quality issues?",
                  "problems with the data",
                  "quality of our data",
                  "¿Qué problemas hay en nuestros datos?",
                  "hay problemas con los datos",
                  "calidad de los datos"]:
            self.assertEqual(intent_of(q), "data_quality", q)

    def test_findings_detail_questions(self):
        for q in ["Which purchasing records reference suppliers that "
                  "cannot be identified?",
                  "which sources are stale",
                  "what specific rows have a data quality problem",
                  "qué registros no se pueden identificar"]:
            self.assertEqual(intent_of(q), "dq_findings_detail", q)

    def test_existing_intents_not_stolen(self):
        self.assertEqual(intent_of("What information is missing?"),
                         "missing_information")
        self.assertEqual(intent_of("What is the data coverage?"),
                         "data_coverage")
        self.assertEqual(intent_of("Are there conflicting values?"),
                         "conflicts_report")


if __name__ == "__main__":
    unittest.main()
