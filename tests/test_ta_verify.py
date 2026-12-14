#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Behavioral contract of scripts/ta-verify and the examples/ regression baseline."""

import ast
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERIFY = ROOT / "scripts" / "ta-verify"
NEGATIVE = ROOT / "examples" / "negative"
GOLDEN = {name: ROOT / "examples" / name for name in ("python-sample", "go-sample")}
SCOPES = ("create", "run", "all")
SEVERITIES = ("ERROR", "WARNING", "ADVISORY")
# Tests only ever write inside this git-ignored scratch area (AGENTS.md section 3).
SCRATCH = ROOT / "local" / "tmp" / "ta-verify-tests"

# Violations the T02 card requires as committed samples: directory name -> diagnostic code.
REQUIRED_NEGATIVES = {
    "missing-case-anchor": "CODE_FUNCTION_WITHOUT_ANCHOR",
    "manifest-field-missing": "MANIFEST_FIELD_MISSING",
    "manifest-structure-invalid": "MANIFEST_MODULE_INVALID",
    "wrong-track-prefix": "DOC_TRACK_PREFIX_INVALID",
    "orphan-case": "CASE_WITHOUT_TEST_CODE",
    "hash-mismatch": "MANIFEST_HASH_MISMATCH",
}


# ---- small file helpers ----
def read(path):
    return path.read_text(encoding="utf-8")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def replace_once(path, old, new):
    text = read(path)
    if old not in text:
        raise AssertionError("%s does not contain %r" % (path.name, old))
    write(path, text.replace(old, new, 1))


def replace_in_line(path, line_marker, old, new):
    """Replace old with new on the first line that starts with line_marker."""
    for line in read(path).splitlines():
        if line.startswith(line_marker):
            replace_once(path, line, line.replace(old, new))
            return
    raise AssertionError("%s has no line starting with %r" % (path.name, line_marker))


def drop_anchored_function(path, case_id):
    """Remove the test function bound to case_id together with its anchor comments."""
    lines = read(path).splitlines(True)
    anchor = next(i for i, line in enumerate(lines) if line.strip() == "# @case: %s" % case_id)
    end = anchor
    while end + 1 < len(lines) and lines[end + 1].strip():
        end += 1
    write(path, "".join(lines[:anchor] + lines[end + 1:]))


def drop_card(path, case_id):
    """Remove the H3 specification card of case_id, up to the next H3 heading."""
    text = read(path)
    start = text.index("### %s:" % case_id)
    write(path, text[:start] + text[text.index("### ", start + 1):])


def drop_line_containing(path, needle):
    write(path, "".join(line for line in read(path).splitlines(True) if needle not in line))


# ---- running the verifier ----
def run_raw(*args):
    """Run ta-verify as a subprocess, the way the skill workflow invokes it."""
    return subprocess.run([sys.executable, "-B", str(VERIFY), *args], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, universal_newlines=True, check=False)


def run_verify(target, *flags):
    return run_raw("--target", str(target), *flags)


def codes_by_severity(proc):
    """{severity: set(codes)} taken from the JSON summary."""
    found = {severity: set() for severity in SEVERITIES}
    for code, levels in json.loads(proc.stdout)["summary"]["codes"].items():
        for severity in levels:
            found[severity].add(code)
    return found


def snapshot(root):
    """(size, mtime_ns, sha256) of every file under root; tests/tmp is runtime scratch."""
    state = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if rel.parts[:2] == ("tests", "tmp") or not path.is_file():
            continue
        state[str(rel)] = (path.stat().st_size, path.stat().st_mtime_ns,
                           hashlib.sha256(path.read_bytes()).hexdigest())
    return state


def load_verifier_module():
    """Import scripts/ta-verify in-process without leaving bytecode in the tree."""
    loader = importlib.machinery.SourceFileLoader("ta_verify", str(VERIFY))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("ta_verify", loader))
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


def imported_modules():
    tree = ast.parse(read(VERIFY), str(VERIFY))
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return names


def is_stdlib(name):
    # Python 3.8 reports no origin for built-in modules such as sys; 3.9+ says "built-in".
    if name in sys.builtin_module_names:
        return True
    spec = importlib.util.find_spec(name)
    origin = spec.origin if spec else None
    if origin in ("built-in", "frozen"):
        return True
    stdlib = sysconfig.get_paths()["stdlib"]
    return bool(origin) and "site-packages" not in origin and origin.startswith(stdlib)


def heading_exists(text, section):
    """True when `section` is a Markdown heading in `text` (exact text, any level)."""
    return any(line.lstrip("#").strip() == section
               for line in text.splitlines() if line.startswith("#"))


class TestVerifierContract(unittest.TestCase):
    """CLI shape, exit codes, output formats and the read-only boundary."""

    def test_single_file_stdlib_script_with_python_shebang(self):
        self.assertEqual([p.name for p in (ROOT / "scripts").glob("ta*verify*")], ["ta-verify"],
                         "the verifier must stay a single file next to the governance tooling")
        self.assertTrue(os.access(str(VERIFY), os.X_OK), "scripts/ta-verify must be executable")
        self.assertTrue(read(VERIFY).startswith("#!/usr/bin/env python3\n"))
        modules = imported_modules()
        self.assertTrue(modules, "the verifier must declare its imports")
        for name in sorted(modules):
            self.assertTrue(is_stdlib(name), "scripts/ta-verify imports non-stdlib module %s" % name)

    def test_usage_errors_and_unreadable_targets_exit_2(self):
        for args in (["--scope", "nope"], ["--target", str(ROOT / "no-such-dir")],
                     ["--target", str(ROOT / "README.md")]):
            with self.subTest(args=args):
                proc = run_raw(*args)
                self.assertEqual(proc.returncode, 2)
                self.assertTrue(proc.stderr.strip(), "exit 2 must explain the problem")
                self.assertEqual(proc.stdout.strip(), "", "exit 2 must not print findings or a receipt")

    def test_exit_codes_are_0_pass_and_4_violation_in_every_output_mode(self):
        cases = [(GOLDEN["python-sample"], "all", 0), (GOLDEN["go-sample"], "all", 0),
                 (NEGATIVE / "orphan-case", "create", 4)]
        for target, scope, expected in cases:
            for flags in ((), ("--json",), ("--receipt",), ("--json", "--receipt")):
                with self.subTest(sample=target.name, flags=flags):
                    self.assertEqual(run_verify(target, "--scope", scope, *flags).returncode, expected)

    def test_json_output_shape(self):
        proc = run_verify(NEGATIVE / "hash-mismatch", "--scope", "create", "--json")
        payload = json.loads(proc.stdout)
        self.assertEqual(sorted(payload),
                         ["exit_code", "findings", "scope", "summary", "target", "tool", "version"])
        self.assertEqual((payload["tool"], payload["exit_code"], payload["scope"]),
                         ("ta-verify", 0, "create"))
        self.assertEqual(sorted(payload["summary"]), ["advisories", "codes", "errors", "warnings"])
        self.assertEqual(payload["summary"]["codes"]["MANIFEST_HASH_MISMATCH"], {"WARNING": 1})
        self.assertTrue(payload["findings"])
        for finding in payload["findings"]:
            self.assertEqual(sorted(finding), ["basis", "code", "group", "hint", "line",
                                               "message", "path", "severity"])
            self.assertTrue(finding["hint"], "every finding carries a fix hint")

    def test_receipt_reports_the_verification_in_a_fixed_format(self):
        version = load_verifier_module().VERSION
        passed = run_verify(GOLDEN["go-sample"], "--scope", "all", "--receipt").stdout.splitlines()
        self.assertTrue(passed[0].startswith("### ta-verify · "), passed[0])
        self.assertEqual(passed[1],
                         "工具 ta-verify v%s · 范围 create + run · 目标只读" % version)
        self.assertEqual([line.split("：", 1)[0] for line in passed if line.startswith("- ")],
                         ["- 门禁", "- 校验项", "- 问题", "- 处置"])
        # ADVISORY 数量随环境变化：干净检出里被忽略的 tests/tmp/ 不存在，本地跑过样例后则存在。
        self.assertRegex(passed[3], r"^- 门禁：Exit 0 · ERROR 0 · WARNING 0 · ADVISORY \d+$")
        self.assertIn("run 侧可将本结果写入运行小结", passed[-1])

        failed = run_verify(NEGATIVE / "orphan-case", "--scope", "create", "--receipt").stdout
        self.assertIn("代码锚点 ✗", failed)
        self.assertIn("ERROR CASE_WITHOUT_TEST_CODE", failed)
        self.assertIn("保持 create_status: in_progress", failed)
        self.assertNotIn("问题明细见 --json", "\n".join(passed))

    def test_verifier_never_writes_into_the_target(self):
        for target in list(GOLDEN.values()) + [NEGATIVE / "orphan-case"]:
            before = snapshot(target)
            for scope in SCOPES:
                run_verify(target, "--scope", scope)
                run_verify(target, "--scope", scope, "--json", "--receipt")
            self.assertEqual(snapshot(target), before, "ta-verify modified %s" % target.name)


class TestRuleProvenance(unittest.TestCase):
    """Every diagnostic code names the references/ clause it is based on, and that clause still exists."""

    def test_every_code_traces_to_a_live_clause(self):
        checks = load_verifier_module().CHECKS
        self.assertGreaterEqual(len(checks), 40)
        for code, (severity, _, hint, reference, section) in sorted(checks.items()):
            with self.subTest(code=code):
                self.assertIn(severity, SEVERITIES)
                self.assertTrue(hint, "%s has no fix hint" % code)
                path = ROOT / reference
                self.assertTrue(path.is_file(), "%s cites a missing reference %s" % (code, reference))
                self.assertTrue(heading_exists(read(path), section),
                                "%s relies on a clause that was renamed or removed: %s#%s"
                                % (code, reference, section))

    def test_provenance_check_notices_a_renamed_clause(self):
        _, _, _, reference, section = load_verifier_module().CHECKS["MANIFEST_FIELD_MISSING"]
        text = read(ROOT / reference)
        self.assertTrue(heading_exists(text, section))
        self.assertFalse(heading_exists(text.replace(section, section + " (renamed)"), section))
        self.assertFalse(heading_exists("", section))

    def test_unregistered_codes_cannot_be_emitted(self):
        module = load_verifier_module()
        ctx = module.Ctx(module.Target(str(GOLDEN["python-sample"])), "all")
        with self.assertRaises(KeyError):
            ctx.add("NOT_A_REGISTERED_CODE", "tests", "must never be emitted")


class TestGoldenSamples(unittest.TestCase):
    """The committed create / run artifacts of both sample projects pass every scope."""

    def test_golden_samples_pass_every_scope(self):
        for name, target in sorted(GOLDEN.items()):
            for scope in SCOPES:
                with self.subTest(sample=name, scope=scope):
                    proc = run_verify(target, "--scope", scope, "--json")
                    self.assertEqual(proc.returncode, 0, proc.stdout)
                    summary = json.loads(proc.stdout)["summary"]
                    self.assertEqual((summary["errors"], summary["warnings"]), (0, 0))

    def test_run_scope_does_not_depend_on_create_checks(self):
        # Regression: run-only scope once reported every report case as unknown, because the
        # case index was only built while the create checks were running.
        for name, target in sorted(GOLDEN.items()):
            self.assertEqual(codes_by_severity(run_verify(target, "--scope", "run", "--json"))["ERROR"],
                             set(), name)

    def test_golden_reports_share_the_recorded_run_id(self):
        for name, target in sorted(GOLDEN.items()):
            last_run = json.loads(read(target / "tests/.state/last_run.json"))
            self.assertEqual((last_run["scope"], last_run["unit"]["status"],
                              last_run["benchmark"]["status"]), ("all", "passed", "completed"))
            for report in ("u_report_latest.md", "b_report_latest.md", "all_report_latest.md"):
                self.assertIn("**run_id**: %s" % last_run["run_id"],
                              read(target / "tests/docs/reports" / report), "%s/%s" % (name, report))


class TestNegativeSamples(unittest.TestCase):
    """Each committed negative sample yields exactly the outcome recorded in expected.json."""

    @staticmethod
    def sample_dirs():
        return sorted(p for p in NEGATIVE.iterdir() if (p / "expected.json").is_file())

    def test_card_required_violations_are_covered(self):
        found = {p.name: tuple(json.loads(read(p / "expected.json"))["codes"])
                 for p in self.sample_dirs()}
        for name, code in REQUIRED_NEGATIVES.items():
            self.assertIn(name, found, "missing negative sample %s" % name)
            self.assertEqual(found[name], (code,), name)

    def test_samples_hit_their_expected_exit_code_and_codes(self):
        samples = self.sample_dirs()
        self.assertGreaterEqual(len(samples), len(REQUIRED_NEGATIVES))
        for sample in samples:
            expected = json.loads(read(sample / "expected.json"))
            with self.subTest(sample=sample.name):
                self.assertTrue(expected["description"])
                proc = run_verify(sample, "--scope", expected["scope"], "--json")
                self.assertEqual(proc.returncode, expected["exit_code"], proc.stdout)
                codes = codes_by_severity(proc)
                if expected["exit_code"] == 4:
                    self.assertEqual(codes["ERROR"], set(expected["codes"]))
                else:
                    self.assertEqual(codes["ERROR"], set(), "a warning sample must not be blocked")
                    self.assertEqual(codes["WARNING"], set(expected["codes"]))

    def test_readme_table_matches_the_samples(self):
        table = {}
        for line in read(NEGATIVE / "README.md").splitlines():
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) == 4 and cells[0].startswith("[`"):
                table[cells[0].split("`")[1].rstrip("/")] = (int(cells[2].strip("`")),
                                                             cells[3].split("`")[1])
        self.assertEqual(sorted(table), [p.name for p in self.sample_dirs()])
        for sample in self.sample_dirs():
            expected = json.loads(read(sample / "expected.json"))
            self.assertEqual(table[sample.name], (expected["exit_code"], expected["codes"][0]),
                             sample.name)


# ---- injected violations on scratch copies ----
T = "tests"
UNIT = T + "/unit/u_wordcount_test.py"
MANIFEST = T + "/.state/manifest.json"
LAST_RUN = T + "/.state/last_run.json"
PLAN = T + "/docs/plans/wordcount_plan.md"
CASES = T + "/docs/cases/u_wordcount_cases.md"
REPORTS = T + "/docs/reports"
DRAFT = T + "/docs/drafts/wordcount_draft.md"
BENCH_CASES = T + "/docs/cases/b_wordcount_cases.md"
UNIT_REPORT = REPORTS + "/u_report_latest.md"
BENCH_REPORT = REPORTS + "/b_report_latest.md"


def edit_json(root, rel, mutate):
    data = json.loads(read(root / rel))
    mutate(data)
    write(root / rel, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def set_last_run(root, **changes):
    """Update last_run.json: a dict value updates that track summary, any other value that top-level key."""
    def mutate(data):
        for key, value in changes.items():
            if isinstance(value, dict):
                data[key].update(value)
            else:
                data[key] = value
    edit_json(root, LAST_RUN, mutate)


def drop_last_run_field(root, track, field):
    edit_json(root, LAST_RUN, lambda data: data[track].pop(field))


def stale_benchmark_report(root):
    """Give the benchmark report a run_id other than the one recorded in last_run.json."""
    recorded = json.loads(read(root / LAST_RUN))["run_id"]
    replace_once(root / REPORTS / "b_report_latest.md", "**run_id**: %s" % recorded,
                 "**run_id**: 20200101_000000")


def without_optional_dirs(root):
    def no_fixtures(manifest):
        for module in manifest["modules"].values():
            module["fixtures"] = None
    edit_json(root, MANIFEST, no_fixtures)
    shutil.rmtree(root / T / "fixtures")
    shutil.rmtree(root / T / "tmp", ignore_errors=True)


# (name, scope, exit code, severity, expected code, mutation applied to a copy of python-sample)
MUTATIONS = [
    ("empty-assertions", "create", 4, "ERROR", "CASE_SPEC_INVALID",
     lambda r: drop_line_containing(r / CASES, "返回值等于 `9`")),
    ("placeholder-assertion", "create", 4, "ERROR", "CASE_SPEC_INVALID",
     lambda r: replace_once(r / CASES, "返回值等于 `9`", "`<assertion_1>`")),
    ("missing-workload", "create", 4, "ERROR", "CASE_SPEC_INVALID",
     lambda r: drop_line_containing(r / BENCH_CASES, "- **负载规模（Workload）**")),
    ("duplicate-assertions", "create", 4, "ERROR", "CASE_SPEC_INVALID",
     lambda r: replace_once(r / CASES, "  1. 返回值等于 `9`", "  1. 9\n- **预期结果与断言（Then）**：0")),
    ("duplicate-card", "create", 4, "ERROR", "CASE_TABLE_CARD_MISMATCH",
     lambda r: write(r / CASES, read(r / CASES) + "\n### UT-wordcount-001: 重复\n")),
    ("card-scenario-conflict", "create", 4, "ERROR", "CASE_SPEC_INVALID",
     lambda r: replace_once(r / CASES, "**场景类型**：`normal`", "**场景类型**：`exception`")),
    ("card-feature-conflict", "create", 4, "ERROR", "CASE_SPEC_INVALID",
     lambda r: replace_once(r / CASES, "FP-wordcount-01`（单词计数", "FP-wordcount-02`（单词计数")),
    ("matrix-status-conflict", "create", 4, "ERROR", "CASE_PLAN_ROW_MISMATCH",
     lambda r: replace_once(r / PLAN, "`active`", "`todo`")),
    ("matrix-duplicate", "create", 4, "ERROR", "CASE_ID_DUPLICATE",
     lambda r: replace_once(r / PLAN, "UT-wordcount-002", "UT-wordcount-001")),
    ("matrix-invalid-id", "create", 4, "ERROR", "PLAN_CASE_WITHOUT_SPEC",
     lambda r: replace_once(r / PLAN, "UT-wordcount-002", "—")),
    ("matrix-extra-feature", "create", 4, "ERROR", "CASE_PLAN_ROW_MISMATCH",
     lambda r: replace_once(r / PLAN, "`FP-wordcount-01`", "`FP-wordcount-01`, `FP-wordcount-02`")),
    ("draft-empty", "create", 4, "ERROR", "MANIFEST_MODULE_INVALID",
     lambda r: write(r / DRAFT, "# 空草稿\n")),
    ("draft-declaration-lost", "create", 4, "ERROR", "CASE_FEATURE_UNKNOWN",
     lambda r: drop_line_containing(r / DRAFT, "| `FP-wordcount-01` | 单词计数")),
    ("wrong-known-feature", "create", 4, "ERROR", "CODE_FEATURE_CASE_MISMATCH",
     lambda r: replace_once(r / UNIT, "@feature: FP-wordcount-01", "@feature: FP-wordcount-02")),
    ("manifest-duplicate-id", "create", 4, "ERROR", "MANIFEST_CASE_IDS_MISMATCH",
     lambda r: edit_json(r, MANIFEST, lambda m: m["modules"]["wordcount"]["unit_code"]["case_ids"].append(
         "UT-wordcount-001"))),
    ("count-mismatch", "run", 4, "ERROR", "LAST_RUN_STATUS_EVIDENCE_CONFLICT",
     lambda r: set_last_run(r, unit={"total": 99})),
    ("report-summary-mismatch", "run", 4, "ERROR", "REPORT_EVIDENCE_MISMATCH",
     lambda r: replace_once(r / UNIT_REPORT, "| 6 | 6 | 0 | 0 |", "| 9 | 9 | 0 | 0 |")),
    ("report-missing-detail", "run", 4, "ERROR", "REPORT_EVIDENCE_MISMATCH",
     lambda r: drop_line_containing(r / UNIT_REPORT, "| `UT-wordcount-001`")),
    ("report-wrong-result", "run", 4, "ERROR", "REPORT_EVIDENCE_MISMATCH",
     lambda r: replace_once(r / UNIT_REPORT, " PASS ", " FAIL ")),
    ("report-pending-result", "run", 4, "ERROR", "REPORT_EVIDENCE_MISMATCH",
     lambda r: replace_once(r / UNIT_REPORT, "UT-slugify-001", "UT-slugify-004")),
    ("report-wrong-track", "run", 4, "ERROR", "REPORT_EVIDENCE_MISMATCH",
     lambda r: replace_once(r / UNIT_REPORT, "UT-wordcount-001", "BM-wordcount-001")),
    ("report-missing-metric", "run", 4, "ERROR", "REPORT_EVIDENCE_MISMATCH",
     lambda r: drop_line_containing(r / BENCH_REPORT, "| `BM-wordcount-001`")),
    ("blank-measurements", "run", 4, "ERROR", "REPORT_EVIDENCE_MISMATCH",
     lambda r: replace_once(r / BENCH_REPORT, "7.33 ms/轮 | n/a | 1,364,755 条/s", "n/a | n/a | n/a")),
    ("all-counts-disagree", "run", 4, "ERROR", "REPORT_EVIDENCE_MISMATCH",
     lambda r: replace_once(r / REPORTS / "all_report_latest.md", "| 6 | 6 |", "| 9 | 9 |")),
    ("all-path-missing", "run", 4, "ERROR", "RUN_REPORT_PATH_INVALID",
     lambda r: set_last_run(r, summary_report=None)),
    ("report-wrong-scenario", "run", 4, "ERROR", "REPORT_EVIDENCE_MISMATCH",
     lambda r: replace_once(r / UNIT_REPORT, "`normal`", "`boundary`")),
    ("bench-no-measurements", "run", 4, "ERROR", "LAST_RUN_STATUS_EVIDENCE_CONFLICT",
     lambda r: set_last_run(r, benchmark={"metrics_summary": {}})),
    ("bench-malformed", "run", 4, "ERROR", "LAST_RUN_FIELD_INVALID",
     lambda r: set_last_run(r, benchmark={"metrics_summary": []})),
    ("invalid-scope-object", "run", 4, "ERROR", "LAST_RUN_FIELD_INVALID",
     lambda r: set_last_run(r, scope=[])),
    ("anchor-removed", "create", 4, "ERROR", "CODE_FUNCTION_WITHOUT_ANCHOR",
     lambda r: replace_once(r / UNIT, "# @case: UT-wordcount-001\n", "")),
    ("orphan-case", "create", 4, "ERROR", "CASE_WITHOUT_TEST_CODE",
     lambda r: drop_anchored_function(r / UNIT, "UT-wordcount-001")),
    ("anchor-unknown", "create", 4, "ERROR", "CODE_CASE_ANCHOR_UNKNOWN",
     lambda r: replace_once(r / UNIT, "@case: UT-wordcount-001", "@case: UT-wordcount-999")),
    ("anchor-misplaced", "create", 4, "ERROR", "CODE_CASE_ANCHOR_MISPLACED",
     lambda r: replace_once(r / UNIT, "@case: UT-wordcount-001", "@case: UT-slugify-001")),
    ("anchor-duplicate", "create", 4, "ERROR", "CODE_CASE_ANCHOR_DUPLICATE",
     lambda r: replace_once(r / UNIT, "@case: UT-wordcount-002", "@case: UT-wordcount-001")),
    ("feature-unknown", "create", 4, "ERROR", "CODE_FEATURE_ANCHOR_UNKNOWN",
     lambda r: replace_once(r / UNIT, "@feature: FP-wordcount-01", "@feature: FP-wordcount-99")),
    ("doc-not-snake-case", "create", 4, "ERROR", "DOC_FILENAME_NOT_SNAKE_CASE",
     lambda r: (r / T / "docs/drafts/slugify_draft.md").rename(r / T / "docs/drafts/Slugify Draft.md")),
    ("doc-misplaced", "create", 4, "ERROR", "DOC_FILE_MISPLACED",
     lambda r: (r / T / "docs/cases/b_slugify_cases.md").rename(r / T / "docs/plans/b_slugify_cases.md")),
    ("docs-nested-dir", "create", 4, "ERROR", "DOCS_NESTED_DIR",
     lambda r: (r / T / "docs/cases/unit").mkdir()),
    ("unit-file-name", "create", 4, "ERROR", "UNIT_FILE_NAME_INVALID",
     lambda r: write(r / T / "unit/helpers.py", "def helper():\n    return 1\n")),
    ("bench-file-name", "create", 4, "ERROR", "BENCH_FILE_NAME_INVALID",
     lambda r: write(r / T / "benchmark/slugify_bench.py", "# stray file\n")),
    ("subdir-missing", "create", 4, "ERROR", "TESTS_SUBDIR_MISSING",
     lambda r: shutil.rmtree(r / T / "benchmark")),
    ("tests-dir-missing", "all", 4, "ERROR", "TESTS_DIR_MISSING",
     lambda r: shutil.rmtree(r / T)),
    ("manifest-field-missing", "create", 4, "ERROR", "MANIFEST_FIELD_MISSING",
     lambda r: edit_json(r, MANIFEST, lambda m: m.pop("stack"))),
    ("manifest-bad-type", "create", 4, "ERROR", "MANIFEST_FIELD_INVALID",
     lambda r: edit_json(r, MANIFEST, lambda m: m.update(modules=[]))),
    ("manifest-invalid-json", "create", 4, "ERROR", "MANIFEST_INVALID_JSON",
     lambda r: write(r / MANIFEST, "{ not json")),
    ("manifest-absent", "create", 4, "ERROR", "MANIFEST_MISSING",
     lambda r: (r / MANIFEST).unlink()),
    ("manifest-module-unregistered", "create", 4, "ERROR", "MANIFEST_MODULE_UNREGISTERED",
     lambda r: edit_json(r, MANIFEST, lambda m: m["modules"].pop("slugify"))),
    ("manifest-case-ids", "create", 4, "ERROR", "MANIFEST_CASE_IDS_MISMATCH",
     lambda r: edit_json(r, MANIFEST, lambda m: m["modules"]["wordcount"]["unit_code"].update(
         case_ids=["UT-wordcount-001"]))),
    ("manifest-file-missing", "create", 4, "ERROR", "MANIFEST_FILE_MISSING",
     lambda r: (r / T / "benchmark/b_wordcount_bench.py").unlink()),
    ("plan-missing", "create", 4, "ERROR", "MODULE_PLAN_MISSING",
     lambda r: (r / PLAN).unlink()),
    ("not-in-matrix", "create", 4, "ERROR", "CASE_NOT_IN_PLAN_MATRIX",
     lambda r: drop_line_containing(r / PLAN, "`UT-wordcount-002`")),
    ("matrix-row-mismatch", "create", 4, "ERROR", "CASE_PLAN_ROW_MISMATCH",
     lambda r: replace_in_line(r / PLAN, "| `FP-wordcount-01` | `UT-wordcount-002`",
                               "`FP-wordcount-01`", "`FP-wordcount-02`")),
    ("matrix-without-spec", "create", 4, "ERROR", "PLAN_CASE_WITHOUT_SPEC",
     lambda r: replace_once(r / T / "docs/plans/slugify_plan.md", "`UT-slugify-004`",
                            "`UT-slugify-009`")),
    ("card-missing", "create", 4, "ERROR", "CASE_TABLE_CARD_MISMATCH",
     lambda r: drop_card(r / CASES, "UT-wordcount-002")),
    ("feature-missing", "create", 4, "ERROR", "CASE_FEATURE_MISSING",
     lambda r: replace_in_line(r / CASES, "| `UT-wordcount-001` |", "`FP-wordcount-01`", "—")),
    ("feature-unknown", "create", 4, "ERROR", "CASE_FEATURE_UNKNOWN",
     lambda r: replace_in_line(r / CASES, "| `UT-wordcount-001` |", "`FP-wordcount-01`",
                               "`FP-wordcount-77`")),
    ("case-id-duplicate", "create", 4, "ERROR", "CASE_ID_DUPLICATE",
     lambda r: replace_in_line(r / CASES, "| `UT-wordcount-002` |", "`UT-wordcount-002`",
                               "`UT-wordcount-001`")),
    ("case-module-mismatch", "create", 4, "ERROR", "CASE_MODULE_MISMATCH",
     lambda r: replace_in_line(r / CASES, "| `UT-wordcount-002` |", "`UT-wordcount-002`",
                               "`UT-slugify-002`")),
    ("case-id-invalid", "create", 4, "ERROR", "CASE_ID_INVALID",
     lambda r: replace_in_line(r / CASES, "| `UT-wordcount-002` |", "`UT-wordcount-002`",
                               "`UT-wordcount-02`")),
    # Malformed data must yield a diagnostic, never a crash of the verifier itself.
    ("lone-pipe-row-in-table", "create", 4, "ERROR", "CASE_ID_INVALID",
     lambda r: replace_once(r / CASES, "| `UT-wordcount-001` |", "|\n| `UT-wordcount-001` |")),
    ("optional-dirs-absent", "create", 0, "ADVISORY", "TESTS_OPTIONAL_DIR_MISSING", without_optional_dirs),
    ("report-status-mismatch", "run", 4, "ERROR", "REPORT_STATUS_MISMATCH",
     lambda r: set_last_run(r, unit={"status": "failed"})),
    ("passed-with-nonzero-exit", "run", 4, "ERROR", "LAST_RUN_STATUS_EVIDENCE_CONFLICT",
     lambda r: set_last_run(r, unit={"exit_code": 1})),
    ("passed-with-zero-cases", "run", 4, "ERROR", "LAST_RUN_STATUS_EVIDENCE_CONFLICT",
     lambda r: set_last_run(r, unit={"total": 0, "passed": 0})),
    ("scope-report-mismatch", "run", 4, "ERROR", "RUN_SCOPE_REPORT_MISMATCH",
     lambda r: set_last_run(r, scope="unittest")),
    ("stale-report-run-id", "run", 4, "ERROR", "RUN_SCOPE_REPORT_MISMATCH", stale_benchmark_report),
    ("report-header-broken", "run", 4, "ERROR", "REPORT_HEADER_INVALID",
     lambda r: replace_once(r / REPORTS / "all_report_latest.md", "｜ **status**: passed",
                            "｜ **status**: ok")),
    ("report-unknown-case", "run", 4, "ERROR", "REPORT_CASE_UNKNOWN",
     lambda r: replace_once(r / REPORTS / "u_report_latest.md", "| `UT-wordcount-003` |",
                            "| `UT-wordcount-099` |")),
    ("last-run-field-missing", "run", 4, "ERROR", "LAST_RUN_FIELD_MISSING",
     lambda r: drop_last_run_field(r, "benchmark", "metrics_summary")),
    ("last-run-invalid-json", "run", 4, "ERROR", "LAST_RUN_INVALID_JSON",
     lambda r: write(r / LAST_RUN, "[1, 2]")),
    ("last-run-missing", "run", 4, "ERROR", "LAST_RUN_MISSING",
     lambda r: (r / LAST_RUN).unlink()),
    ("report-path-invalid", "run", 4, "ERROR", "RUN_REPORT_PATH_INVALID",
     lambda r: set_last_run(r, unit={"report": "tests/docs/reports/u_report.md"})),
    ("counts-are-not-integers", "run", 4, "ERROR", "LAST_RUN_FIELD_INVALID",
     lambda r: set_last_run(r, unit={"passed": "3"}, benchmark={"total": None})),
    ("unexpected-report-entry", "all", 4, "ERROR", "REPORT_UNEXPECTED_ENTRY",
     lambda r: write(r / REPORTS / "notes.txt", "stray file\n")),
    ("legacy-report-residue", "all", 0, "ADVISORY", "REPORT_LEGACY_BATCH_RESIDUE",
     lambda r: write(r / REPORTS / "u_report_20261101_120000.md", "# old\n")),
]


class TestDiagnosticCoverage(unittest.TestCase):
    """Injected violations on scratch copies prove that each check group actually fires."""

    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(shutil.rmtree, SCRATCH, True)
        shutil.rmtree(SCRATCH, ignore_errors=True)
        cls.base = SCRATCH / "base"
        shutil.copytree(GOLDEN["python-sample"], cls.base, ignore=shutil.ignore_patterns("tmp"))

    def scratch(self):
        root = SCRATCH / self._testMethodName
        shutil.copytree(self.base, root)
        return root

    def assert_scope(self, root, scope, expected=0, code=None):
        before = snapshot(root)
        proc = run_verify(root, "--scope", scope, "--json")
        self.assertEqual(proc.returncode, expected, proc.stdout + proc.stderr)
        self.assertEqual(snapshot(root), before)
        if code:
            level = "ERROR" if expected == 4 else "ADVISORY"
            self.assertIn(code, codes_by_severity(proc)[level], proc.stdout)

    def test_empty_skeleton_is_not_ready_for_stage_four(self):
        root = SCRATCH / self._testMethodName
        for folder in ("unit", "benchmark", ".state", "docs/drafts", "docs/plans", "docs/cases"):
            (root / "tests" / folder).mkdir(parents=True)
        state = json.loads(read(self.base / MANIFEST))
        state.update(modules={}, sources={}, create_status="in_progress", completed_stage=3)
        write(root / MANIFEST, json.dumps(state))
        self.assert_scope(root, "create", 4, "MANIFEST_FIELD_INVALID")

    def test_readme_examples_reconcile_without_running_example_code(self):
        """Exercise the documented examples against the same traceability and run checks."""
        root = SCRATCH / self._testMethodName
        readme = read(ROOT / "README.md")
        paths = {"draft": "drafts/auth_draft.md", "module_plan": "plans/auth_plan.md",
                 "unit_cases": "cases/u_auth_cases.md", "benchmark_cases": "cases/b_auth_cases.md",
                 "unit_report": "reports/u_report_latest.md", "benchmark_report": "reports/b_report_latest.md",
                 "all_report": "reports/all_report_latest.md"}
        for block in re.findall(r"^```markdown\n(.*?)^```", readme, re.M | re.S):
            kind = re.search(r"\*\*type\*\*: (\w+)", block)
            if kind and kind[1] in paths:
                write(root / "tests/docs" / paths.pop(kind[1]), block)
        self.assertFalse(paths, "missing examples: %s" % sorted(paths))
        for block in re.findall(r"^```json\n(.*?)^```", readme, re.M | re.S):
            if "run_id" in json.loads(block):
                write(root / LAST_RUN, block)
        verifier = load_verifier_module()
        ctx = verifier.Ctx(verifier.Target(str(root)), "create")
        art = verifier.Artifacts()
        verifier.scan_docs(ctx, art)
        verifier.check_traceability(ctx, art)
        self.assertEqual(ctx.findings, [])
        self.assert_scope(root, "run")

    def test_unplanned_feature_needs_an_explicit_gap(self):
        root = self.scratch()
        draft = root / DRAFT
        replace_once(draft, "## 3. 候选测试点分流",
                     "| `FP-wordcount-03` | 导出 | 词表 | 格式待定 | 未知 | README |\n\n## 3. 候选测试点分流")
        self.assert_scope(root, "create", 4, "FEATURE_WITHOUT_UNIT_OR_GAP")
        write(draft, read(draft) + "| GAP-wordcount-01 | FP-wordcount-03 | conflict | 导出格式待确认 |\n")
        self.assert_scope(root, "create")

    def test_split_drafts_and_module_prefixes_remain_distinct(self):
        root = self.scratch()
        # 同时保留一个分轨草稿与本名以 u_ 开头的其他模块。
        shutil.copyfile(root / DRAFT, root / "tests/docs/drafts/b_wordcount_draft.md")
        for path in list((root / "tests/docs").rglob("*slugify*.md")):
            write(path, read(path).replace("slugify", "u_slugify"))
            path.rename(path.with_name(path.name.replace("slugify", "u_slugify")))
        for path in (root / "tests").rglob("*slugify*.py"):
            write(path, read(path).replace("slugify", "u_slugify"))
            path.rename(path.with_name(path.name.replace("slugify", "u_slugify")))
        write(root / MANIFEST, read(root / MANIFEST).replace("slugify", "u_slugify"))
        (root / "tests/fixtures/slugify_fixtures.json").rename(root / "tests/fixtures/u_slugify_fixtures.json")
        self.assert_scope(root, "create")

    def test_pending_aliases_are_equivalent_but_pending_code_is_rejected(self):
        root = self.scratch()
        replace_once(root / "tests/docs/cases/u_slugify_cases.md", "| `todo` |", "| `unimplemented/todo` |")
        self.assert_scope(root, "create")
        for path in (root / PLAN, root / CASES):
            replace_once(path, "| `active` |", "| `todo` |")
        edit_json(root, MANIFEST, lambda m: m["modules"]["wordcount"]["unit_code"]["case_ids"].remove(
            "UT-wordcount-001"))
        self.assert_scope(root, "create", 4, "CASE_TODO_WITH_CODE")

    def test_parameterized_instances_and_real_skips_count_separately(self):
        root = self.scratch()
        report = root / UNIT_REPORT
        row = next(line for line in read(report).splitlines() if line.startswith("| `UT-wordcount-001`"))
        replace_once(report, row, row.replace("sentence`", "sentence[a]`") + "\n" +
                     row.replace("sentence`", "sentence[b]`").replace("PASS", "SKIP"))
        replace_once(report, "| 6 | 6 | 0 | 0 | 100.0%", "| 7 | 6 | 0 | 1 | 85.7%")
        replace_once(report, "本次运行全部通过，无失败用例。", "通过 6 个实例，另 1 个参数因缺少夹具跳过。")
        replace_once(root / REPORTS / "all_report_latest.md", "| 6 | 6 |", "| 7 | 6 |")
        set_last_run(root, unit={"total": 7, "skipped": 1})
        self.assert_scope(root, "run")
        replace_once(report, "sentence[b]", "sentence[a]")
        self.assert_scope(root, "run", 4, "REPORT_EVIDENCE_MISMATCH")

    def test_partial_discovery_is_visible_without_rejudging_a_filtered_run(self):
        root = self.scratch()
        report = root / UNIT_REPORT
        drop_line_containing(report, "| `UT-wordcount-001`")
        replace_once(report, "| 6 | 6 | 0 | 0 |", "| 5 | 5 | 0 | 0 |")
        replace_once(report, "本次运行全部通过，无失败用例。", "通过 5 条，过滤了 UT-wordcount-001。")
        replace_once(root / REPORTS / "all_report_latest.md", "| 6 | 6 |", "| 5 | 5 |")
        set_last_run(root, unit={"total": 5, "passed": 5})
        self.assert_scope(root, "run", 0, "REPORT_CASE_NOT_OBSERVED")

    def test_zero_exit_with_failed_cases_contradicts_failed_verdict(self):
        root = self.scratch()
        report = root / UNIT_REPORT
        replace_once(report, "| 6 | 6 | 0 | 0 | 100.0%", "| 6 | 5 | 1 | 0 | 83.3%")
        replace_once(report, " PASS ", " FAIL ")
        replace_once(report, "本次运行全部通过，无失败用例。", "### UT-slugify-001: 结果不符")
        replace_once(report, "Code）**：`0`", "Code）**：`1`")
        combined = root / REPORTS / "all_report_latest.md"
        for path in (report, combined):
            replace_once(path, "**status**: passed", "**status**: failed")
        replace_once(combined, "`passed` | `0` | 6 | 6 | 0", "`failed` | `1` | 6 | 5 | 1")
        set_last_run(root, unit={"status": "failed", "passed": 5, "failed": 1, "exit_code": 1})
        self.assert_scope(root, "run")
        set_last_run(root, unit={"exit_code": 0})
        self.assert_scope(root, "run", 4, "LAST_RUN_STATUS_EVIDENCE_CONFLICT")

    def test_unittest_only_preserves_stale_benchmark_report_and_allows_runner_error(self):
        root = self.scratch()
        stale_benchmark_report(root)
        replace_once(root / REPORTS / "all_report_latest.md", "**run_id**: 20261124_102731",
                     "**run_id**: 20200101_000000")
        drop_line_containing(root / BENCH_REPORT, "| `BM-slugify-001`")
        set_last_run(root, scope="unittest", summary_report=None,
                     benchmark={"status": "not_run", "command": "", "exit_code": None,
                                "total": 0, "duration_ms": 0, "metrics_summary": {}})
        self.assert_scope(root, "run")
        report = root / UNIT_REPORT
        replace_once(report, "**status**: passed", "**status**: error")
        replace_once(report, "Code）**：`0`", "Code）**：`2`")
        replace_once(report, "本次运行全部通过，无失败用例。", "### 运行器异常 (error)\n进程提前退出。")
        drop_line_containing(report, "| `UT-wordcount-001`")
        set_last_run(root, unit={"status": "error", "exit_code": 2})
        self.assert_scope(root, "run")

    def test_benchmark_only_accepts_real_zero_and_ignores_old_unit_counts(self):
        root = self.scratch()
        for name in ("all_report_latest.md", "u_report_latest.md"):
            replace_once(root / REPORTS / name, "**run_id**: 20261124_102731", "**run_id**: 20200101_000000")
        drop_line_containing(root / UNIT_REPORT, "| `UT-wordcount-001`")
        unit = json.loads(read(ROOT / "templates/state/last_run.json.tpl"))["unit"]
        unit["coverage"]["reason"] = "仅运行基准"
        set_last_run(root, scope="benchmark", summary_report=None, unit=unit)
        edit_json(root, LAST_RUN, lambda data: data["benchmark"]["metrics_summary"]["BM-slugify-001"].update(
            bytes_per_op=0))
        self.assert_scope(root, "run")
        edit_json(root, LAST_RUN, lambda data: data["benchmark"]["metrics_summary"].update(
            {"BM-slugify-001": {"iterations": 20, "ns_per_op": True}}))
        self.assert_scope(root, "run", 4, "LAST_RUN_STATUS_EVIDENCE_CONFLICT")

    def test_injected_violations_are_detected(self):
        for name, scope, exit_code, severity, code, mutate in MUTATIONS:
            with self.subTest(mutation=name):
                target = SCRATCH / name
                shutil.rmtree(target, ignore_errors=True)
                shutil.copytree(self.base, target)
                mutate(target)
                proc = run_verify(target, "--scope", scope, "--json")
                self.assertEqual(proc.returncode, exit_code, proc.stdout)
                self.assertIn(code, codes_by_severity(proc)[severity])


if __name__ == "__main__":
    unittest.main()
