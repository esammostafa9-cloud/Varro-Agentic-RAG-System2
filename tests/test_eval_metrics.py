import json
from pathlib import Path

from eval import metrics

R = "kestrel_annual_report_2025.pdf"
P = "kestrel_rider_safety_policy.pdf"


class TestRetrievalMetrics:
    def test_hit_recall_and_reciprocal_rank(self):
        retrieved = [(P, 2), (R, 3), (R, 1), (P, 1)]
        expected = [(R, 3), (P, 3)]
        assert metrics.hit_at_k(retrieved, expected) == 1.0
        assert metrics.recall_at_k(retrieved, expected) == 0.5
        assert metrics.reciprocal_rank(retrieved, expected) == 0.5

    def test_misses(self):
        retrieved = [(P, 1), (P, 2)]
        expected = [(R, 5)]
        assert metrics.hit_at_k(retrieved, expected) == 0.0
        assert metrics.recall_at_k(retrieved, expected) == 0.0
        assert metrics.reciprocal_rank(retrieved, expected) == 0.0

    def test_duplicate_pages_count_once(self):
        assert metrics.recall_at_k([(R, 2), (R, 2)], [(R, 2), (R, 3)]) == 0.5


class TestAnswerMetrics:
    def test_facts_ignore_case_and_thousands_separators(self):
        assert metrics.contains_facts("The fleet had 1240 E-BIKES.", ["1,240", "e-bikes"])
        assert not metrics.contains_facts("The fleet had 1,204 bikes.", ["1,240"])

    def test_refusal_detection(self):
        assert metrics.is_refusal(
            "The provided documents do not contain information to answer this question."
        )
        assert metrics.is_refusal(
            '"The provided documents do not contain information to answer this question."'
        )
        assert not metrics.is_refusal("Riders must be at least 16 [1].")

    def test_citation_accuracy(self):
        cited = [{"filename": R, "page": 4}, {"filename": P, "page": 1}]
        assert metrics.citations_hit(cited, [(R, 4)])
        assert not metrics.citations_hit(cited, [(R, 5)])
        assert not metrics.citations_hit([], [(R, 4)])


class TestDataset:
    def test_dataset_is_well_formed(self):
        data = json.loads(Path("eval/dataset.json").read_text(encoding="utf-8"))
        ids = [q["id"] for q in data["questions"]]
        assert len(ids) == len(set(ids)) >= 20
        files = set(data["documents"])
        for q in data["questions"]:
            assert q["question"].strip()
            if q["answerable"]:
                assert q["expected"] and q["must_include"], q["id"]
                for name, page in q["expected"]:
                    assert name in files and page >= 1
            else:
                assert not q.get("expected")
            if "follows" in q:
                assert q["follows"] in ids and q.get("standalone"), q["id"]
        for name in files:
            assert Path("samples", name).is_file(), name

    def test_expected_facts_really_are_on_the_expected_pages(self):
        """Guards the dataset itself: every required fact must appear on the pages it cites."""
        from app.rag import pdf

        data = json.loads(Path("eval/dataset.json").read_text(encoding="utf-8"))
        pages = {name: pdf.extract_pages(Path("samples", name)) for name in data["documents"]}
        for q in data["questions"]:
            if not q["answerable"]:
                continue
            text = " ".join(pages[name][page - 1] for name, page in q["expected"])
            missing = [fact for fact in q["must_include"] if not metrics.contains_facts(text, [fact])]
            assert not missing, f"{q['id']}: {missing} not on {q['expected']}"


class TestTypographyNormalisation:
    def test_narrow_spaces_and_unicode_hyphens(self):
        assert metrics.contains_facts("58\u202f% of riders", [["58%", "58 percent"]])
        assert metrics.contains_facts("aged 16\u201117", ["16-17"])
        assert metrics.contains_facts("25\u00a0km/h", ["25 km/h"])


class TestRescore:
    def test_rescores_saved_answers_without_calling_a_model(self):
        from eval.run_eval import rescore_answers

        questions = [
            {"id": "a", "answerable": True, "expected": [[R, 1]], "must_include": ["1,240"]},
            {"id": "b", "answerable": False},
        ]
        previous = {
            "provider": "groq",
            "model": "m",
            "questions": [
                {
                    "id": "a",
                    "kind": "fact",
                    "seconds": 1.0,
                    "error": None,
                    "answer": "1240 bikes [1]",
                    "cited": [[R, 1]],
                },
                {
                    "id": "b",
                    "kind": "none",
                    "seconds": 2.0,
                    "error": None,
                    "answer": metrics.NOT_FOUND,
                    "cited": [],
                },
                {"id": "gone", "kind": "fact", "seconds": 1.0, "error": None, "answer": "x", "cited": []},
            ],
        }
        result = rescore_answers(questions, previous)
        assert (result["correct"], result["cited_right_page"], result["refused"]) == (1, 1, 1)
        assert [q["id"] for q in result["questions"]] == ["a", "b"]
