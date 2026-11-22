import sqlite3

from luma.search.database import initialize_database


def test_initialize_database_creates_file(tmp_path):
    db_path = tmp_path / "test.db"

    initialize_database(db_path)

    assert db_path.exists()


def test_initialize_database_creates_files_table(tmp_path):
    db_path = tmp_path / "test.db"
    initialize_database(db_path)

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    cursor.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type='table' AND name='files';"
    )

    table_exists = cursor.fetchone() is not None
    conn.close()

    assert table_exists
    
    
def test_files_table_has_expected_columns(tmp_path):
    db_path = tmp_path / "test.db"
    initialize_database(db_path)

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    cursor.execute("PRAGMA table_info(files);")
    columns = [row[1] for row in cursor.fetchall()]
    conn.close()

    expected_columns = ["id", "name", "path"]
    assert columns == expected_columns