"""Outside Home Assistant there is no login: VISIONSTATE_ALLOWED_CLIENTS says who may use the app."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from visionstate.main import client_allowed, create_app
from visionstate.settings import Settings, load_settings

from .test_home_assistant_tab import settings_in


def status_from(settings: Settings, host: str) -> int:
    # Without `with` the lifespan (the runtime) does not start: the middleware answers or lets the
    # request through to a page that is not there.
    client = TestClient(create_app(settings), client=(host, 50000))
    return client.get("/api/v1/no-such-page").status_code


def test_only_the_listed_clients_and_the_machine_itself_come_in(tmp_path):
    settings = settings_in(tmp_path)
    settings.allowed_clients = "192.168.1.0/24, 10.0.0.5"
    assert status_from(settings, "192.168.1.77") == 404
    assert status_from(settings, "10.0.0.5") == 404
    assert status_from(settings, "127.0.0.1") == 404  # the healthcheck inside the container
    assert status_from(settings, "10.0.0.6") == 403
    assert status_from(settings, "192.168.2.1") == 403


def test_a_refused_address_is_logged_once(tmp_path, caplog):
    settings = settings_in(tmp_path)
    settings.allowed_clients = "192.168.1.0/24"
    client = TestClient(create_app(settings), client=("172.17.0.1", 50000))
    with caplog.at_level(logging.WARNING, logger="visionstate"):
        for _ in range(3):
            assert client.get("/").status_code == 403
    assert caplog.text.count("Refused a request from 172.17.0.1") == 1


def test_without_a_list_everyone_comes_in_and_the_log_says_so(tmp_path, caplog):
    with caplog.at_level(logging.WARNING, logger="visionstate"):
        assert status_from(settings_in(tmp_path), "203.0.113.9") == 404
    assert "no login outside Home Assistant" in caplog.text


def test_the_list_is_not_used_under_home_assistant(tmp_path):
    """Under the Supervisor only the Ingress proxy comes in, whatever the variable says."""
    settings = settings_in(tmp_path)
    settings.supervisor_token = "t"
    settings.allowed_clients = "192.168.1.0/24"
    assert status_from(settings, "192.168.1.77") == 403
    assert status_from(settings, "172.30.32.2") == 404


def test_addresses_as_the_socket_gives_them():
    networks = Settings(
        data_dir=None,
        media_dir=None,
        frontend_dir=None,
        bundled_models_dir=None,  # type: ignore[arg-type]
        allowed_clients="192.168.1.0/24,fd00::/8",
    ).allowed_networks
    assert client_allowed("::ffff:192.168.1.4", networks)  # IPv4 on a dual-stack socket
    assert client_allowed("fd00::12", networks)
    assert client_allowed("::1", networks)
    assert not client_allowed("::ffff:192.168.9.4", networks)
    assert not client_allowed("", networks)
    assert not client_allowed("testclient", networks)


def test_a_wrong_entry_stops_the_start_with_its_name(tmp_path, monkeypatch):
    monkeypatch.setenv("VISIONSTATE_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("VISIONSTATE_MEDIA", str(tmp_path / "media"))
    monkeypatch.setenv("VISIONSTATE_ALLOWED_CLIENTS", "192.168.1.0/24, my-laptop")
    settings = load_settings()
    assert settings.allowed_clients == "192.168.1.0/24, my-laptop"
    with pytest.raises(ValueError, match="'my-laptop'"):
        create_app(settings)
