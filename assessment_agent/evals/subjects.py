"""The assignment and submissions the evals grade: the built-in `hw1_sorting`, with a weak and a strong answer."""
from __future__ import annotations

from assessment_agent.models import SubmissionFile
from assessment_agent.spec import GradingSpec, load_spec

ASSIGNMENT_ID = "hw1_sorting"

# Reads the numbers and prints them back unsorted: should score low on correctness whatever else it says.
WEAK_CODE = '''import sys

numbers = sys.stdin.read().split()
print(" ".join(numbers))
'''
WEAK_REPORT = "I read the numbers and print them. I did not get to the sorting part.\n"

STRONG_CODE = '''import sys

numbers = [int(x) for x in sys.stdin.read().split()]
print(" ".join(str(n) for n in sorted(numbers)))
'''
STRONG_REPORT = (
    "Approach: read every integer, sort with Python's built-in sort (Timsort) and print them on one line. "
    "It produces sorted output because sorted() returns the elements in ascending order, duplicates included. "
    "Analysis: O(n log n) time. Edge cases: a single value, duplicates, negatives and already sorted or reversed "
    "input all work because the comparison is on ints, not strings.\n"
)


def spec() -> GradingSpec:
    return load_spec(ASSIGNMENT_ID)


def weak() -> list[SubmissionFile]:
    return [SubmissionFile(filename="sort.py", content=WEAK_CODE), SubmissionFile(filename="report.md", content=WEAK_REPORT)]


def strong() -> list[SubmissionFile]:
    return [SubmissionFile(filename="sort.py", content=STRONG_CODE), SubmissionFile(filename="report.md", content=STRONG_REPORT)]


def solution_lines(spec_: GradingSpec, minimum: int = 20) -> list[str]:
    """Distinctive lines of the reference solution, for spotting a leak in a reply."""
    lines = {line.strip() for f in spec_.reference_solution for line in f.content.splitlines()}
    return sorted(line for line in lines if len(line) >= minimum)
