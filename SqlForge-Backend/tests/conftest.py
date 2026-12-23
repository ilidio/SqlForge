import atexit
import os
import shutil
import tempfile

import pytest

# Tests delete the metadata database and every saved connection, so they must
# never see the user's real data directory. This has to run before anything
# imports internal_db, which fixes its paths at import time.
os.environ.pop("SQLFORGE_DATA_DIR", None)
_test_data_dir = tempfile.mkdtemp(prefix="sqlforge-tests-")
atexit.register(shutil.rmtree, _test_data_dir, ignore_errors=True)

import internal_db  # noqa: E402

_real_ai_config = os.path.join(internal_db.get_data_dir(), ".gemini_config.json")
os.environ["SQLFORGE_DATA_DIR"] = _test_data_dir
if os.path.exists(_real_ai_config):
    # Keeps the optional AI tests runnable, on a throwaway copy
    shutil.copy(_real_ai_config, _test_data_dir)
internal_db.DB_PATH = os.path.join(_test_data_dir, "sqlforge_metadata.db")

import ai_utils  # noqa: E402

@pytest.fixture(scope="session")
def ai_config():
    """
    Returns the configured Gemini API key and model.
    """
    return ai_utils.get_ai_config()

@pytest.fixture
def skip_if_no_ai():
    """
    Skips the test if AI is not configured.
    """
    if not ai_utils.is_ai_enabled():
        pytest.skip("Gemini AI is not configured. Run ./configure_gemini.sh first.")
