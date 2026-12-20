import unittest

from cad_order.autocad import _wait_until_idle, _when_ready
from cad_order.drawing import DrawingError


class ComError(Exception):
    pass


class Busy:
    """指定回数だけ呼び出しを断ってから値を返す。"""

    def __init__(self, refusals, value, error):
        self.refusals, self.value, self.error, self.calls = refusals, value, error, 0

    def __call__(self):
        self.calls += 1
        if self.calls <= self.refusals:
            raise self.error
        return self.value


class WhenReadyTest(unittest.TestCase):
    def test_retries_rejected_property_lookup(self):
        call = Busy(2, 0, AttributeError("<unknown>.Count"))
        self.assertEqual(_when_ready(call, ComError, pause=0), 0)
        self.assertEqual(call.calls, 3)

    def test_retries_call_rejected_result(self):
        call = Busy(1, 5, ComError(-2147418111, "呼び出し先が呼び出しを拒否しました。", None, None))
        self.assertEqual(_when_ready(call, ComError, pause=0), 5)

    def test_other_com_errors_are_not_retried(self):
        call = Busy(1, 0, ComError(-2147352567, "例外が発生しました。", None, None))
        with self.assertRaises(ComError):
            _when_ready(call, ComError, pause=0)
        self.assertEqual(call.calls, 1)

    def test_gives_up_after_limit(self):
        call = Busy(10**6, 0, AttributeError("<unknown>.Count"))
        with self.assertRaises(AttributeError):
            _when_ready(call, ComError, limit=0.01, pause=0)


class WaitUntilIdleTest(unittest.TestCase):
    def test_waits_for_quiescent_state(self):
        states = iter([False, False, True])

        class State:
            @property
            def IsQuiescent(self):
                return next(states)

        class App:
            def GetAcadState(self):
                return State()

        _wait_until_idle(App(), ComError, pause=0)

    def test_reports_when_never_idle(self):
        class App:
            def GetAcadState(self):
                return type("State", (), {"IsQuiescent": False})()

        with self.assertRaises(DrawingError):
            _wait_until_idle(App(), ComError, limit=0.01, pause=0)


if __name__ == "__main__":
    unittest.main()
