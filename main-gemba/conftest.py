import os

import pytest


@pytest.fixture(autouse=True)
def restore_umask():
    """Several command-line main() functions set umask 077 for the whole process.
    Tests call them in-process, so put the umask back after each test; otherwise
    file modes in later tests depend on which tests ran before them."""
    before = os.umask(0o022)
    os.umask(before)
    yield
    os.umask(before)
