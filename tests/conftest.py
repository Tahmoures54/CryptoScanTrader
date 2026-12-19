"""Test isolation: keep application data out of the real user profile.

core.config resolves APPDATA_DIR once, at import time, from
CRYPTOSCANNER_APPDATA. Without an override the suite writes keys, status and
simulator state into the operator's real application-data folder. This hook runs
before any test module is imported and points that variable at a throwaway
directory that is removed when the session ends.
"""

import atexit
import os
import shutil
import tempfile

_TEST_APPDATA = tempfile.mkdtemp(prefix="cryptoscanner-tests-")
os.environ["CRYPTOSCANNER_APPDATA"] = _TEST_APPDATA
atexit.register(shutil.rmtree, _TEST_APPDATA, ignore_errors=True)
