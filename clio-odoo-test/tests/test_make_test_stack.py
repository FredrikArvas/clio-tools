"""Tester för make_test_stack.py. Ingen server eller Docker behövs."""

import configparser
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import make_test_stack as stack  # noqa: E402

PROD = {
    "services": {
        "odoo": {"volumes": ["odoo-data:/var/lib/odoo", "./config:/etc/odoo",
                             "/srv/prod/addons:/mnt/addons/arvas"],
                 "ports": ["8079:8069"], "env_file": "/opt/odoo19/.env"},
        "db": {"image": "postgres:15"},
        "neo4j-family": {"image": "neo4j:5", "environment": {"HEAP": "512m"}},
    }
}
PLANS = {"/srv/prod/addons": {"name": "addons", "subdir": "", "branch": "19.0"}}


def _compose() -> dict:
    return stack.build_compose(PROD, PLANS, "100.64.0.1", 8179)


def test_no_production_path_or_secret_in_test_compose():
    text = str(_compose())
    assert "/srv/prod" not in text
    assert "/opt/odoo19/.env" not in text
    assert "8079" not in text


def test_only_proxy_reaches_outside_and_publishes_a_port():
    compose = _compose()
    network = compose["networks"]["intern"]
    assert network["internal"] is True
    assert network["driver_opts"]["com.docker.network.bridge.gateway_mode_ipv4"] == "isolated"
    for name, service in compose["services"].items():
        if name != "proxy":
            assert service["networks"] == ["intern"]
            assert "ports" not in service
    assert compose["services"]["proxy"]["ports"] == ["100.64.0.1:8179:80"]


def test_odoo_config_replaces_passwords():
    prod = "[options]\ndb_password = hemligt\nadmin_passwd = hemligt2\nlist_db = False\ndbfilter = ^%d$\n"
    parser = configparser.ConfigParser(interpolation=None)
    parser.read_string(stack.build_odoo_config(prod, "ny-db", "ny-master"))
    assert parser["options"]["db_password"] == "ny-db"
    assert parser["options"]["admin_passwd"] == "ny-master"
    assert parser["options"]["list_db"] == "True"
    assert "hemligt" not in str(dict(parser["options"]))


def test_credentials_are_removed_from_url():
    assert stack.strip_credentials("https://x:tok@github.com/a/b.git") == "https://github.com/a/b.git"
    assert stack.strip_credentials("git@github.com:a/b.git") == "git@github.com:a/b.git"


def test_secrets_are_reused(tmp_path):
    first = stack.load_secrets(tmp_path / "secrets.json")
    assert stack.load_secrets(tmp_path / "secrets.json") == first


def test_override_is_used_for_folder_without_git():
    overrides = {"/srv/modul": {"repo": "git@host:org/samling.git", "branch": "19.0", "subdir": "modul"}}
    plan = stack.plan_source("/srv/modul", overrides)
    assert (plan["name"], plan["subdir"]) == ("samling", "modul")


def test_unknown_folder_without_git_is_refused(tmp_path):
    with pytest.raises(stack.StackError, match="sources.json"):
        stack.plan_source(str(tmp_path), {})


@pytest.mark.parametrize("address", ["0.0.0.0", "::"])
def test_refuses_to_bind_all_interfaces(address):
    assert stack.main(["--bind", address]) == 1


def test_only_our_own_repos_follow_origin():
    assert stack.is_own_repo("git@github-examensbyran:Examensbyran/x.git")
    assert stack.is_own_repo("https://github.com/FredrikArvas/x.git")
    assert not stack.is_own_repo("https://github.com/OCA/helpdesk.git")
