"""Folder names from client/project names, and confinement to the data root."""

from __future__ import annotations

import pytest

from backend.app.storage import ProjectStorage, check_slug, project_containing, slugify


@pytest.mark.parametrize(("name", "slug"), [
    ("Globex", "Globex"),
    ("demo_project", "demo_project"),
    ("Demo / POC", "Demo_POC"),
    ("../../etc/passwd", "etc_passwd"),
    ("  .hidden  ", "hidden"),
    ("Café Électronique", "Cafe_Electronique"),
])
def test_slugify_keeps_capitalisation_and_stays_a_single_folder(name, slug):
    assert slugify(name) == slug
    assert "/" not in slug and ".." not in slug


def test_slugify_refuses_names_without_letters_or_digits():
    with pytest.raises(ValueError):
        slugify("../..")


@pytest.mark.parametrize("bad", ["..", ".x", "a/b", "", "a" * 65, "x..y"])
def test_check_slug_refuses_unsafe_folder_names(bad):
    with pytest.raises(ValueError):
        check_slug(bad)


def test_reserved_client_folders():
    with pytest.raises(ValueError):
        check_slug("datasets", client=True)
    assert check_slug("datasets") == "datasets"  # fine for a project


def test_project_storage_cannot_escape_through_a_symlink(tmp_path):
    root = tmp_path / "data"
    (root / "Acme").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "Acme" / "evil").symlink_to(outside)
    with pytest.raises(ValueError):
        ProjectStorage.at(root, "Acme", "evil").root  # noqa: B018 - property raises


def test_project_containing_follows_legacy_links(tmp_path):
    root = tmp_path / "data"
    storage = ProjectStorage.at(root, "Globex", "demo_project").ensure()
    (root / "datasets").symlink_to("Globex/demo_project/datasets")
    (storage.datasets / "PARTS_A").mkdir()
    found = project_containing(root, root / "datasets" / "PARTS_A", "datasets")
    assert found == storage
    assert project_containing(root, root / "datasets" / "PARTS_A", "checkpoints") is None
    assert project_containing(root, tmp_path, "datasets") is None


def test_project_folders_take_the_data_roots_permissions(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    root.chmod(0o2775)
    storage = ProjectStorage.at(root, "Acme", "line").ensure()
    for folder in (root / "Acme", storage.root, storage.datasets, storage.checkpoints, storage.experiments):
        assert folder.stat().st_mode & 0o7777 == 0o2775, folder
