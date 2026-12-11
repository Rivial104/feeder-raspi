"""Console fixtures."""

import pytest

from tests.support import CONFIG, ConsoleRig, FakeLink  # noqa: F401  (re-exported for tests)


@pytest.fixture
def rig(tmp_path):
    return ConsoleRig(tmp_path)
