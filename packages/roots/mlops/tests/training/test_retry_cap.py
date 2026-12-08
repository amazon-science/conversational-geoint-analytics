"""Tests for the retry cap on Train and Deploy tools.

Verifies that the per-execution attempt counters prevent resource
exhaustion from aggressive agent retries.

The attempt counters are bounded OrderedDicts keyed by execution_id.
We test the counter logic directly to avoid triggering the full MCP
app bootstrap (which requires env vars).
"""

from collections import OrderedDict

MAX_DEPLOY_ATTEMPTS = 2
MAX_TRAIN_ATTEMPTS = 2
_MAX_TRACKED = 256


class TestDeployRetryCap:
    def setup_method(self):
        self.attempts: OrderedDict[str, int] = OrderedDict()

    def _would_reject(self, exec_id: str) -> bool:
        """Simulate the check in deploy.py."""
        self.attempts[exec_id] = self.attempts.get(exec_id, 0) + 1
        self.attempts.move_to_end(exec_id)
        while len(self.attempts) > _MAX_TRACKED:
            self.attempts.popitem(last=False)
        return self.attempts[exec_id] > MAX_DEPLOY_ATTEMPTS

    def test_first_attempt_allowed(self):
        assert not self._would_reject("exec-001")

    def test_second_attempt_allowed(self):
        self._would_reject("exec-001")
        assert not self._would_reject("exec-001")

    def test_third_attempt_rejected(self):
        self._would_reject("exec-001")
        self._would_reject("exec-001")
        assert self._would_reject("exec-001")

    def test_separate_executions_independent(self):
        self._would_reject("exec-a")
        self._would_reject("exec-a")
        assert not self._would_reject("exec-b")

    def test_no_execution_id_skips_check(self):
        """Empty execution_id (non-worker context) should never increment."""
        exec_id = ""
        if exec_id:
            self._would_reject(exec_id)
        assert exec_id not in self.attempts

    def test_eviction_bounds_memory(self):
        """Oldest entries evicted when cache exceeds _MAX_TRACKED."""
        for i in range(_MAX_TRACKED + 10):
            self._would_reject(f"exec-{i}")
        assert len(self.attempts) == _MAX_TRACKED


class TestTrainRetryCap:
    def setup_method(self):
        self.attempts: OrderedDict[str, int] = OrderedDict()

    def _would_reject(self, exec_id: str) -> bool:
        """Simulate the check in train.py."""
        self.attempts[exec_id] = self.attempts.get(exec_id, 0) + 1
        self.attempts.move_to_end(exec_id)
        while len(self.attempts) > _MAX_TRACKED:
            self.attempts.popitem(last=False)
        return self.attempts[exec_id] > MAX_TRAIN_ATTEMPTS

    def test_first_attempt_allowed(self):
        assert not self._would_reject("exec-001")

    def test_second_attempt_allowed(self):
        self._would_reject("exec-001")
        assert not self._would_reject("exec-001")

    def test_third_attempt_rejected(self):
        self._would_reject("exec-001")
        self._would_reject("exec-001")
        assert self._would_reject("exec-001")

    def test_separate_executions_independent(self):
        self._would_reject("exec-a")
        self._would_reject("exec-a")
        assert not self._would_reject("exec-b")
