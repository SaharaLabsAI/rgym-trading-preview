"""The task's tests import the grader's modules and the environments' modules straight from the package's folders
(tests/unit/task/test_scorecard.py, test_grade_days.py, test_stack_rehearsal.py). Those folders are what rgym mounts
into containers and builds images from, so no bytecode cache is written beside their files."""
import sys

sys.dont_write_bytecode = True
