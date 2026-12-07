#!/usr/bin/env python3
"""Complexity limits for the production Python code, with a baseline that only gets shorter.

    python tools/quality/check.py                    compare the code with the baseline
    python tools/quality/check.py --write-baseline   write the baseline from the code as it is now

A violation is a function that is above a limit. The baseline (baseline.txt) lists the old violations.
The check fails on a violation that the baseline does not list, and on a baseline line that no
violation matches. A baseline line holds no measured value and no line number, so an edit that
does not repair the function does not change the file.

Test files are not measured in this first version: the limits come first for production code.
"""
import collections
import csv
import json
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
BASELINE = ROOT / "tools" / "quality" / "baseline.txt"
SOURCE_FOLDERS = ["main-gemba", "tools", "client"]
SKIPPED_FOLDERS = {"node_modules", "ui", ".venv"}

# The largest value that is allowed for each rule.
LIMITS = {
    "cyclomatic": 10,  # lizard: cyclomatic complexity of a function
    "length": 60,      # lizard NLOC: lines of a function that are not blank and not only a comment
    "cognitive": 15,   # complexipy: cognitive complexity of a function
}

BASELINE_HEADER = """\
# Old violations of the complexity limits. tools/quality/check.py reads and writes this file.
# One line is one function and one rule. A line that is there twice means two functions with that name.
# This list only gets shorter: repair a function, then remove its line. Do not add a line.
"""


def production_files():
    """The Python files to measure, as sorted paths from the repository root."""
    files = []
    for folder in SOURCE_FOLDERS:
        for path in (ROOT / folder).rglob("*.py"):
            relative = path.relative_to(ROOT)
            is_test = path.name.startswith("test_") or path.name == "conftest.py"
            if not is_test and not SKIPPED_FOLDERS.intersection(relative.parts):
                files.append(relative.as_posix())
    return sorted(files)


def lizard_measurements(files):
    """Run lizard. Return (file, function, rule, value) for the two lizard rules of each function.

    lizard names a nested function "outer.inner" and names a method without its class.
    """
    command = [sys.executable, "-m", "lizard", "--csv", "--languages", "python", *files]
    output = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, text=True, check=True).stdout
    measurements = []
    # The columns of lizard --csv: NLOC, CCN, tokens, parameters, length, location, file, function, ...
    for row in csv.reader(output.splitlines()):
        nloc, cyclomatic, file, function = int(row[0]), int(row[1]), row[6], row[7]
        measurements.append((file, function, "cyclomatic", cyclomatic))
        measurements.append((file, function, "length", nloc))
    return measurements


def complexipy_measurements(files):
    """Run complexipy. Return (file, function, "cognitive", value) for each function.

    complexipy names a method "Class::method" and counts a nested function as a part of its outer function.
    """
    with tempfile.TemporaryDirectory() as folder:
        report = pathlib.Path(folder) / "report.json"
        # --ignore-complexity: exit with 0 when a function is above complexipy's own limit; this script compares.
        # --isolated: do not read a configuration file. --cache-dir: keep the cache out of the repository.
        # complexipy has no "python -m" form, so run the program that pip puts next to the Python program.
        complexipy = pathlib.Path(sys.executable).with_name("complexipy")
        command = [complexipy, *files, "--output-format", "json", "--output", str(report),
                   "--cache-dir", folder, "--quiet", "--ignore-complexity", "--isolated"]
        subprocess.run(command, cwd=ROOT, stdout=subprocess.DEVNULL, check=True)
        functions = json.loads(report.read_text())
    return [(f["path"], f["function_name"], "cognitive", f["complexity"]) for f in functions]


def baseline_line(violation):
    file, function, rule, _value = violation
    return f"{file}::{function} {rule}"


def compare(violations, baseline_lines):
    """Return (new, stale): the violations that the baseline does not allow, and the baseline lines with no violation.

    Two functions with the same name in one file give the same baseline line. The baseline then holds
    the line twice, and this function compares the counts.
    """
    allowed = collections.Counter(baseline_lines)
    seen = collections.Counter()
    new = []
    for violation in sorted(violations):
        line = baseline_line(violation)
        seen[line] += 1
        if seen[line] > allowed[line]:
            new.append(violation)
    stale = sorted((allowed - seen).elements())
    return new, stale


def read_baseline():
    lines = BASELINE.read_text().splitlines() if BASELINE.exists() else []
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def report(new, stale):
    for violation in new:
        _file, _function, rule, value = violation
        print(f"NEW   {baseline_line(violation)}: {value}, limit {LIMITS[rule]}")
    if new:
        print("  Fix: make the function smaller or split it. Do not add a line to tools/quality/baseline.txt.")
    for line in stale:
        print(f"STALE {line}: no function is above the limit for this line")
    if stale:
        print("  Fix: remove each STALE line from tools/quality/baseline.txt (one copy of a line that is there twice).")


def main():
    files = production_files()
    measurements = lizard_measurements(files) + complexipy_measurements(files)
    violations = [m for m in measurements if m[3] > LIMITS[m[2]]]
    if sys.argv[1:] == ["--write-baseline"]:
        lines = sorted(baseline_line(violation) for violation in violations)
        BASELINE.write_text(BASELINE_HEADER + "".join(line + "\n" for line in lines))
        print(f"Wrote {len(lines)} lines to {BASELINE.relative_to(ROOT)}.")
        return 0
    new, stale = compare(violations, read_baseline())
    report(new, stale)
    if new or stale:
        return 1
    print(f"Complexity limits: {len(files)} files, no new violation, {len(violations)} old violations in the baseline.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
