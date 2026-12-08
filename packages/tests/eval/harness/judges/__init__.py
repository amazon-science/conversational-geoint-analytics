"""Pluggable judge framework for eval scoring."""

from packages.tests.eval.harness.judges.base import Judge
from packages.tests.eval.harness.judges.composite import CompositeJudge

__all__ = ["CompositeJudge", "Judge"]
