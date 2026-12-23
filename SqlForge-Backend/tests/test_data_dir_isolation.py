import os
import tempfile

import internal_db


def test_tests_never_use_the_real_data_directory():
    temp_root = os.path.realpath(tempfile.gettempdir())

    for path in (internal_db.get_data_dir(), internal_db.DB_PATH):
        assert os.path.realpath(path).startswith(temp_root)
