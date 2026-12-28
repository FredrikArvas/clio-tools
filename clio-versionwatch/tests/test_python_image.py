"""Tester för extras.python_image."""

import extras


def _dockerfile(tmp_path, tag):
    (tmp_path / "Dockerfile.test").write_text(f"# test\nFROM python:{tag}-slim\n", encoding="utf-8")
    return tmp_path


def _check(tmp_path, server):
    return extras.python_image("venv", "python", "Dockerfile.test", run=lambda *a, **k: server, root=tmp_path)


def test_same_version_gives_no_finding(tmp_path):
    assert _check(_dockerfile(tmp_path, "3.12"), "3.12\n") == []


def test_server_upgrade_is_reported(tmp_path):
    [finding] = _check(_dockerfile(tmp_path, "3.12"), "3.14\n")
    assert finding.kind == "drift"
    assert "3.12" in finding.title and "3.14" in finding.title


def test_missing_dockerfile_is_probe_error(tmp_path):
    [finding] = _check(tmp_path, "3.12\n")
    assert finding.kind == "probe_error"
