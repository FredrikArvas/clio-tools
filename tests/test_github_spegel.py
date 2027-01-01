import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "clio-git-spegel"))
import github_spegel  # noqa: E402


def git(path, *arguments):
    command = ["git", "-C", str(path), "-c", "user.name=Test", "-c", "user.email=test@example.test",
               "-c", "commit.gpgsign=false", *arguments]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source"
    path.mkdir()
    git(path, "init", "--quiet", "-b", "main")
    git(path, "commit", "--quiet", "--allow-empty", "-m", "ett")
    return path


def mirror(source, tmp_path, stamp):
    return github_spegel.mirror_repo(str(source), tmp_path / "mirror.git", stamp)


def test_normal_push_preserves_nothing(source, tmp_path):
    mirror(source, tmp_path, "a")
    git(source, "commit", "--quiet", "--allow-empty", "-m", "två")
    assert mirror(source, tmp_path, "b") == []


def test_rewritten_branch_keeps_old_commit(source, tmp_path):
    mirror(source, tmp_path, "a")
    old = git(source, "rev-parse", "HEAD")
    git(source, "commit", "--quiet", "--amend", "--allow-empty", "-m", "omskriven")
    assert mirror(source, tmp_path, "b") == ["refs/heads/main"]
    assert git(tmp_path / "mirror.git", "rev-parse", "refs/bevarat/b/heads/main") == old


def test_deleted_branch_stays_in_mirror(source, tmp_path):
    git(source, "branch", "extra")
    mirror(source, tmp_path, "a")
    git(source, "branch", "-D", "extra")
    mirror(source, tmp_path, "b")
    assert git(tmp_path / "mirror.git", "rev-parse", "refs/heads/extra")


def test_unreachable_source_raises(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        mirror(tmp_path / "saknas", tmp_path, "a")
