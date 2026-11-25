"""Remove explicit chat downloads from Luma's private cache."""

import shutil
from pathlib import Path

from luma.ai.local_session import local_models
from luma.ai.model_catalog import PROFILES
from luma.paths import model_cache_directory, set_chat_storage_parent


def change_chat_storage(parent: Path | None) -> None:
    with local_models.maintenance():
        set_chat_storage_parent(parent)


def remove_chat_download(repo: str) -> bool:
    if repo not in {profile.variant.repo for profile in PROFILES}:
        raise ValueError("Choose a supported chat profile.")
    with local_models.maintenance():
        cache = model_cache_directory(chat=True)
        directory = cache / ("models--" + repo.replace("/", "--"))
        if directory.resolve() != directory.absolute():
            raise ValueError("The model cache contains a symbolic link. Check the storage folder.")
        if not directory.is_dir():
            return False
        try:
            shutil.rmtree(directory)
        except OSError as error:
            raise OSError(
                "Could not remove all model files. Close other Luma windows and try again."
            ) from error
    return True
