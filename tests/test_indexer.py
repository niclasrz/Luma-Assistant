from luma.search.indexer import index_directory


def test_index_directory_inserts_files(tmp_path):
    directory = tmp_path / "files"
    directory.mkdir()

    (directory / "Laser.pdf").touch()
    (directory / "Notes.txt").touch()
    (directory / "subfolder").mkdir()

    db_path = tmp_path / "test.db"

    inserted = index_directory(directory, db_path)

    assert inserted == 2


def test_index_directory_does_not_duplicate_files(tmp_path):
    directory = tmp_path / "files"
    directory.mkdir()

    (directory / "Laser.pdf").touch()

    db_path = tmp_path / "test.db"

    first_inserted = index_directory(directory, db_path)
    second_inserted = index_directory(directory, db_path)

    assert first_inserted == 1
    assert second_inserted == 0


def test_index_directory_indexes_nested_files(tmp_path):
    files_dir = tmp_path / "files"
    nested_dir = files_dir / "school"

    nested_dir.mkdir(parents=True)

    top_file = files_dir / "Laser.pdf"
    nested_file = nested_dir / "VA.pdf"

    top_file.write_text("Laser")
    nested_file.write_text("VA")

    db_path = tmp_path / "luma.db"

    inserted = index_directory(files_dir, db_path)

    assert inserted == 2