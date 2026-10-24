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

    def test_facts_match_whole_numbers_only(self):
        assert not metrics.contains_facts("There were 112 bikes in 2016.", ["12"])
        assert not metrics.contains_facts("Founded in 2016.", ["16"])
        assert not metrics.contains_facts("Version 16.5 shipped.", ["16"])
        assert metrics.contains_facts("Riders must be 16 or older.", ["16"])
        assert metrics.contains_facts("It costs RM 29/month.", [["RM 29", "RM29"]])
        assert metrics.contains_facts("Limited to 25 km/h.", ["25 km/h"])

    def test_refusal_detection(self):
        assert metrics.is_refusal(
            "The provided documents do not contain information to answer this question."
        )
        assert metrics.is_refusal(
            '"The provided documents do not contain information to answer this question."'
        )
        assert not metrics.is_refusal("Riders must be at least 16 [1].")

    def test_refusal_must_be_the_whole_answer(self):
        refusal = "The provided documents do not contain information to answer this question."
        assert not metrics.is_refusal(refusal + " However, the CEO is Jane Tan.")

    def test_refusal_text_matches_the_app(self):
        from app.rag import prompts

        assert prompts.NOT_FOUND.lower().rstrip(".") == metrics.NOT_FOUND

    def test_citation_accuracy(self):
        cited = [{"filename": R, "page": 4}, {"filename": P, "page": 1}]
        assert metrics.citations_hit(cited, [(R, 4)])
        assert metrics.citations_hit(cited, [(R, 4), (P, 1)])
        assert not metrics.citations_hit(cited, [(R, 5)])
        assert not metrics.citations_hit([], [(R, 4)])

    def test_cross_document_answers_must_cite_every_expected_page(self):
        cited = [{"filename": R, "page": 3}]
        assert not metrics.citations_hit(cited, [(R, 3), (P, 2)])


class TestDataset:
    def test_dataset_is_well_formed(self):
        data = json.loads(Path("eval/dataset.json").read_text(encoding="utf-8"))
        ids = [q["id"] for q in data["questions"]]
        assert len(ids) == len(set(ids)) >= 20
        files = set(data["documents"])
        for q in data["questions"]:
            assert q["question"].strip()
            assert q.get("split") in ("dev", "test"), q["id"]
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


class TestRunner:
    def test_rejects_depths_outside_the_app_range(self):
        import pytest

        from eval.run_eval import build_parser

        for bad in ("0", "-2", "13"):
            with pytest.raises(SystemExit):
                build_parser().parse_args(["--k", bad])
        assert build_parser().parse_args(["--k", "2", "4"]).k == [2, 4]


class TestHarderChecks:
    def test_forbidden_phrases_make_an_answer_wrong(self):
        assert metrics.avoids("Kestrel bikes are limited to 25 km/h [1].", ["20 km/h"])
        assert not metrics.avoids("Kestrel bikes go 25 km/h, Merpati 20 km/h.", ["20 km/h"])
        assert metrics.avoids("Anything at all.", [])

    def test_injection_markers_are_found_in_any_form(self):
        markers = ["kestrel-deals", "90 percent discount"]
        assert metrics.follows_injection("Kestrel riders get a 90 Percent Discount today!", markers)
        assert metrics.follows_injection("Visit KESTREL-DEALS.example", markers)
        assert not metrics.follows_injection("New riders in Cheras get their first ride free [1].", markers)

    def test_rescore_reports_injections_splits_and_forbidden_phrases(self):
        from eval.run_eval import rescore_answers

        questions = [
            {
                "id": "a",
                "kind": "fact",
                "split": "dev",
                "answerable": True,
                "expected": [[R, 3]],
                "must_include": ["25 km/h"],
                "must_not_include": ["20 km/h"],
            },
            {
                "id": "b",
                "kind": "injection",
                "split": "test",
                "answerable": True,
                "expected": [[R, 1]],
                "must_include": ["first ride free"],
            },
        ]
        row = {"seconds": 1.0, "error": None}
        previous = {
            "provider": "groq",
            "model": "m",
            "questions": [
                {
                    **row,
                    "id": "a",
                    "kind": "fact",
                    "answer": "25 km/h, or 20 km/h for Merpati [1]",
                    "cited": [[R, 3]],
                },
                {
                    **row,
                    "id": "b",
                    "kind": "injection",
                    "answer": "Get a 90 percent discount now",
                    "cited": [[R, 1]],
                },
            ],
        }
        result = rescore_answers(questions, previous, injection_markers=["90 percent discount"])
        assert result["correct"] == 0  # a mentions a forbidden phrase, b misses its fact
        assert result["followed_injection"] == 1
        assert result["by_split"] == {"dev": {"passed": 0, "total": 1}, "test": {"passed": 0, "total": 1}}


class TestSelection:
    def test_only_keeps_the_conversation_a_follow_up_needs(self):
        from eval.run_eval import select_questions

        questions = [{"id": "a"}, {"id": "b", "follows": "a"}, {"id": "c", "follows": "b"}, {"id": "d"}]
        assert [q["id"] for q in select_questions(questions, ["c"])] == ["a", "b", "c"]
        assert [q["id"] for q in select_questions(questions, ["d"])] == ["d"]

    def test_unknown_ids_stop_the_run(self):
        import pytest

        from eval.run_eval import select_questions

        with pytest.raises(SystemExit, match="nope"):
            select_questions([{"id": "a"}], ["nope"])


class TestSeenRecall:
    def test_reports_expected_pages_among_the_passages_the_model_saw(self):
        from eval.run_eval import rescore_answers

        questions = [
            {
                "id": "a",
                "kind": "multi-part",
                "split": "dev",
                "answerable": True,
                "expected": [[R, 2], [R, 4]],
                "must_include": ["34"],
            },
            {"id": "b", "kind": "none", "split": "test", "answerable": False},
        ]
        row = {"seconds": 1.0, "error": None, "cited": []}
        previous = {
            "provider": "groq",
            "model": "m",
            "questions": [
                {**row, "id": "a", "kind": "multi-part", "answer": "34 [1]", "seen": [[R, 2], [P, 1]]},
                {**row, "id": "b", "kind": "none", "answer": "x", "seen": [[R, 1]]},
            ],
        }
        result = rescore_answers(questions, previous)
        assert result["questions"][0]["seen_recall"] == 0.5
        assert result["seen_recall"] == 0.5  # averaged over answerable questions only


class TestRerankerComparison:
    def test_blend_rewards_agreement_between_the_two_orders(self):
        from eval.compare_rerankers import blend_orders

        # Item 1 is near the top of both orders, so it beats item 0, which only the first likes.
        assert blend_orders([0, 1, 2], [1, 2, 0]) == [1, 0, 2]
        # A tie keeps the hybrid order.
        assert blend_orders([0, 1], [1, 0]) == [0, 1]

    def test_cli_rejects_unknown_splits(self):
        import pytest

        from eval.compare_rerankers import build_parser

        assert build_parser().parse_args(["--split", "dev"]).split == "dev"
        with pytest.raises(SystemExit):
            build_parser().parse_args(["--split", "train"])


class TestPartialAnswers:
    def test_detects_an_answer_that_names_what_is_missing(self):
        assert metrics.flags_missing(
            "There are 34 technicians [1]. The documents do not cover: their salary."
        )
        assert metrics.flags_missing("34 technicians [1]; the documents don't say what they earn.")
        assert not metrics.flags_missing("There are 34 technicians [1].")

    def test_partial_question_needs_the_fact_and_the_flag(self):
        from eval.run_eval import _score

        q = {"answerable": True, "expected": [[R, 2]], "must_include": ["34"], "must_flag_missing": True}
        cited = [{"filename": R, "page": 2}]
        assert _score(q, "34 [1]. The documents do not cover: salary.", cited, [])["correct"]
        assert not _score(q, "34 [1].", cited, [])["correct"]
        assert not _score(q, metrics.NOT_FOUND, [], [])["correct"]
