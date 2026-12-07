"""Tests of the comparison in check.py. They do not run lizard or complexipy."""
import importlib.util
import pathlib

# tools/quality is not a package, so load check.py by its path.
spec = importlib.util.spec_from_file_location("quality_check", pathlib.Path(__file__).resolve().parents[2] / "tools/quality/check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def test_equal_violations_and_baseline_pass():
    violations = [("a.py", "build", "cyclomatic", 14)]

    new, stale = check.compare(violations, ["a.py::build cyclomatic"])

    assert new == []
    assert stale == []


def test_violation_not_in_baseline_is_new():
    violations = [("a.py", "build", "cyclomatic", 14), ("a.py", "build", "length", 80)]

    new, stale = check.compare(violations, ["a.py::build cyclomatic"])

    assert new == [("a.py", "build", "length", 80)]
    assert stale == []


def test_baseline_line_without_violation_is_stale():
    new, stale = check.compare([], ["a.py::build cyclomatic"])

    assert new == []
    assert stale == ["a.py::build cyclomatic"]


def test_two_functions_with_one_name_are_counted():
    violations = [("a.py", "run", "cognitive", 20), ("a.py", "run", "cognitive", 30)]

    new, stale = check.compare(violations, ["a.py::run cognitive"])

    assert new == [("a.py", "run", "cognitive", 30)]
    assert stale == []
