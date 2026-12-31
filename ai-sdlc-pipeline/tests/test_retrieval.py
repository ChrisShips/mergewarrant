from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from pipeline.contracts import Plan, Task
from pipeline.retrieval import CodeRetriever, build_symbol_index, render_numbered_source


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


_GUTTER = re.compile(r"^\s*(\d+)\| (.*)$")


def _code_lines(rendered: str) -> list[tuple[int, str]]:
    """Return ``(line_number, text)`` for every non-notice line."""
    out: list[tuple[int, str]] = []
    for line in rendered.splitlines():
        if line.startswith("[..."):
            continue
        match = _GUTTER.match(line)
        assert match is not None, f"line is missing its gutter: {line!r}"
        out.append((int(match.group(1)), match.group(2)))
    return out


def _plan_for(*files: str) -> Plan:
    return Plan(
        tasks=[
            Task(file=rel, symbol="thing", change_type="modify", why="x") for rel in files
        ]
    )


class SymbolIndexTests(unittest.TestCase):
    def test_indexes_python_with_ast_including_async(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/mod.py", "class Foo:\n    def bar(self):\n        pass\n\nasync def baz():\n    pass\n")
            index = build_symbol_index(root)
            symbols = {(e.symbol, e.kind) for e in index}
            self.assertIn(("Foo", "class"), symbols)
            self.assertIn(("bar", "function"), symbols)
            self.assertIn(("baz", "function"), symbols)
            self.assertTrue(all(e.language == "python" for e in index))

    def test_indexes_other_languages_with_regex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "app.go", "package main\nfunc Handler() {}\ntype Server struct {}\n")
            _write(root, "ui.ts", "export class Widget {}\nfunction render() {}\n")
            index = build_symbol_index(root)
            languages = {e.language for e in index}
            symbols = {e.symbol for e in index}
            self.assertIn("go", languages)
            self.assertIn("typescript", languages)
            self.assertTrue({"Handler", "Server", "Widget", "render"} <= symbols)

    def test_indexes_html_ids_for_frontend_plan_grounding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "static/index.html", '<select id="pageSize"><option>6</option></select>\n')

            index = build_symbol_index(root)

            entry = next(item for item in index if item.symbol == "pageSize")
            self.assertEqual("static/index.html", entry.file)
            self.assertEqual("element", entry.kind)
            self.assertEqual("html", entry.language)


class RetrievalTests(unittest.TestCase):
    def test_ranks_relevant_file_and_excludes_unrelated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/pagination.py", "def paginate(items, limit, offset):\n    return items[offset:offset + limit]\n")
            _write(root, "src/unrelated.py", "def greet(name):\n    return 'hello ' + name\n")
            got = CodeRetriever(root).retrieve("pagination limit offset", None, budget_bytes=10000)
            self.assertIn("src/pagination.py", got)
            self.assertNotIn("src/unrelated.py", got)

    def test_plan_files_are_always_included(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/target.py", "def thing():\n    return 1\n")
            _write(root, "src/other.py", "def lorem():\n    return 2\n")
            plan = Plan(tasks=[Task(file="src/target.py", symbol="thing", change_type="modify", why="x")])
            got = CodeRetriever(root).retrieve("completely unrelated query", plan, budget_bytes=10000)
            self.assertIn("src/target.py", got)

    def test_ranks_chinese_query_via_cjk_bigrams(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/tasks.py", "# 任务列表分页实现\ndef list_tasks(limit, offset):\n    return []\n")
            _write(root, "src/mailer.py", "# 邮件发送\ndef send(msg):\n    return msg\n")

            got = CodeRetriever(root).retrieve("给任务列表接口加分页", None, budget_bytes=10000)

            self.assertIn("src/tasks.py", got)
            self.assertNotIn("src/mailer.py", got)

    def test_include_unscored_fills_budget_when_query_matches_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/a.py", "def alpha():\n    return 1\n")
            _write(root, "src/b.py", "def beta():\n    return 2\n")
            retriever = CodeRetriever(root)

            self.assertEqual({}, retriever.retrieve("zzz_no_match", None, budget_bytes=10000))

            got = retriever.retrieve(
                "zzz_no_match", None, budget_bytes=10000, include_unscored=True
            )

            self.assertEqual(["src/a.py", "src/b.py"], sorted(got))

    def test_respects_byte_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            filler = "def f():\n" + ("    x = 1  # filler\n" * 1000)
            _write(root, "src/a.py", filler)
            _write(root, "src/b.py", filler)
            got = CodeRetriever(root).retrieve("filler x", None, budget_bytes=500, per_file_bytes=500)
            self.assertLessEqual(sum(len(v) for v in got.values()), 500)


class CodeContextRenderingTests(unittest.TestCase):
    """Context handed to a model must be citable and honest about what it omits.

    Run 2b474437240c produced an unusable patch because the last plan file was
    silently cut: the model saw 118 of 133 lines, concluded the file ended
    there and appended a test method that already existed below the cut.
    """

    def test_context_carries_the_real_line_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = "".join(f"value_{i} = {i}\n" for i in range(1, 21))
            _write(root, "src/target.py", source)

            got = CodeRetriever(root).retrieve("x", _plan_for("src/target.py"), 10000)

            numbered = _code_lines(got["src/target.py"])
            self.assertEqual(20, len(numbered))
            for index, (number, text) in enumerate(numbered, start=1):
                self.assertEqual(index, number)
                self.assertEqual(f"value_{index} = {index}", text)

    def test_truncated_plan_file_states_which_lines_were_omitted(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = "".join(f"value_{i} = {i}\n" for i in range(1, 201))
            _write(root, "src/target.py", source)

            got = CodeRetriever(root).retrieve("x", _plan_for("src/target.py"), 1200)
            rendered = got["src/target.py"]

            match = re.search(
                r"lines 1-(\d+) of (\d+) shown; lines (\d+)-(\d+) are NOT included",
                rendered,
            )
            self.assertIsNotNone(match)
            assert match is not None
            shown, total, omitted_from, omitted_to = (int(g) for g in match.groups())
            self.assertEqual(200, total)
            self.assertEqual(200, omitted_to)
            self.assertEqual(shown + 1, omitted_from)
            self.assertIn("does NOT end here", rendered)
            # The advertised count is the count actually shown, and the cut
            # lands on a line boundary rather than mid-line.
            numbered = _code_lines(rendered)
            self.assertEqual(shown, len(numbered))
            self.assertEqual(shown, numbered[-1][0])
            self.assertEqual(f"value_{shown} = {shown}", numbered[-1][1])

    def test_oversized_plan_files_share_the_budget_instead_of_starving_the_last(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/small.py", "".join(f"s_{i} = {i}\n" for i in range(1, 16)))
            _write(root, "src/first.py", "".join(f"a_{i} = {i}\n" for i in range(1, 401)))
            _write(root, "src/last.py", "".join(f"b_{i} = {i}\n" for i in range(1, 401)))
            plan = _plan_for("src/small.py", "src/first.py", "src/last.py")

            got = CodeRetriever(root).retrieve("x", plan, 4000)

            # Every plan file is present; none is dropped to make room.
            self.assertEqual(
                {"src/small.py", "src/first.py", "src/last.py"}, set(got) & set(plan_files(plan))
            )
            # The small file still fits whole.
            self.assertNotIn("CONTEXT TRUNCATED", got["src/small.py"])
            self.assertEqual(15, len(_code_lines(got["src/small.py"])))
            # The two oversized files are cut to comparable size: the file that
            # happens to be listed last is not left with the scraps.
            first = len(_code_lines(got["src/first.py"]))
            last = len(_code_lines(got["src/last.py"]))
            self.assertGreater(last, 0)
            self.assertLessEqual(abs(first - last), max(first, last) * 0.2)

    def test_plan_file_is_not_capped_by_per_file_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = "".join(f"value_{i} = {i}\n" for i in range(1, 101))
            _write(root, "src/target.py", source)

            got = CodeRetriever(root).retrieve(
                "x", _plan_for("src/target.py"), 20000, per_file_bytes=100
            )

            self.assertNotIn("CONTEXT TRUNCATED", got["src/target.py"])
            self.assertEqual(100, len(_code_lines(got["src/target.py"])))

    def test_budget_accounts_for_the_gutter_and_the_notice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("a", "b", "c"):
                _write(root, f"src/{name}.py", "".join(f"{name}_{i} = {i}\n" for i in range(1, 301)))
            plan = _plan_for("src/a.py", "src/b.py", "src/c.py")

            got = CodeRetriever(root).retrieve("x", plan, 2500)

            self.assertLessEqual(sum(len(v) for v in got.values()), 2500)

    def test_non_positive_budget_disables_retrieval(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _write(root, "src/target.py", "value = 1\n")

            got = CodeRetriever(root).retrieve("x", _plan_for("src/target.py"), 0)

            self.assertEqual({}, got)

    def test_render_preserves_original_line_terminators(self) -> None:
        # A model must reproduce preimage lines exactly; showing CRLF content as
        # LF would reintroduce the "context does not match the file" defect.
        rendered, truncated = render_numbered_source("a = 1\r\nb = 2\r\n")

        self.assertFalse(truncated)
        self.assertEqual("1| a = 1\r\n2| b = 2\r\n", rendered)

    def test_render_reports_omission_when_nothing_fits(self) -> None:
        rendered, truncated = render_numbered_source("a = 1\nb = 2\n", 10)

        self.assertTrue(truncated)
        self.assertIn("CONTEXT OMITTED", rendered)
        self.assertIn("2 lines", rendered)

    def test_render_leaves_a_fitting_file_untouched(self) -> None:
        rendered, truncated = render_numbered_source("a = 1\nb = 2\n", 10000)

        self.assertFalse(truncated)
        self.assertEqual(["1| a = 1", "2| b = 2"], rendered.splitlines())


def plan_files(plan: Plan) -> list[str]:
    return [task.file for task in plan.tasks]



if __name__ == "__main__":
    unittest.main()
