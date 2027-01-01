import subprocess

import testdb_sizes


def _fake_run(outputs, failing=()):
    def run(command, **_kwargs):
        container = command[2]
        if container in failing:
            return subprocess.CompletedProcess(command, 1, "", "No such container")
        return subprocess.CompletedProcess(command, 0, outputs[container], "")
    return run


_OUTPUTS = {
    testdb_sizes.DB_CONTAINER: "aiab|2000\ngsf|1000\n",
    testdb_sizes.ODOO_CONTAINER: f"500\t{testdb_sizes.FILESTORE_ROOT}/aiab\n"
                                 f"7\t{testdb_sizes.FILESTORE_ROOT}/tmp_rest\n",
}


def test_lists_databases_with_filestore(monkeypatch):
    monkeypatch.setattr(testdb_sizes.subprocess, "run", _fake_run(_OUTPUTS))
    result = testdb_sizes.list_test_databases()
    assert result == {"ok": True, "databases": [
        {"name": "aiab", "pg_bytes": 2000, "filestore_bytes": 500},
        {"name": "gsf", "pg_bytes": 1000, "filestore_bytes": 0},
    ]}


def test_stopped_test_environment_is_an_error(monkeypatch):
    run = _fake_run(_OUTPUTS, failing=(testdb_sizes.DB_CONTAINER,))
    monkeypatch.setattr(testdb_sizes.subprocess, "run", run)
    result = testdb_sizes.list_test_databases()
    assert result["ok"] is False
    assert "No such container" in result["error"]


def test_missing_filestore_still_lists_databases(monkeypatch):
    run = _fake_run(_OUTPUTS, failing=(testdb_sizes.ODOO_CONTAINER,))
    monkeypatch.setattr(testdb_sizes.subprocess, "run", run)
    result = testdb_sizes.list_test_databases()
    assert [row["filestore_bytes"] for row in result["databases"]] == [0, 0]
