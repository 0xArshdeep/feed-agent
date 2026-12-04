"""Connect-time DNS pinning: the socket goes only to an address that passed the check."""

from __future__ import annotations

import httpcore
import httpx
import pytest

from agent.fetch import (
    PINNED_DENY,
    FetchDenied,
    Fetcher,
    PinnedBackend,
    address_violation,
    make_client,
)
from tests.conftest import read_log

PUBLIC = "93.184.216.34"


class RecordingBackend(httpcore.NetworkBackend):
    """Stands in for the real socket layer: records where it was asked to connect."""

    def __init__(self) -> None:
        self.hosts: list[str] = []

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.hosts.append(host)
        raise httpcore.ConnectError("recorded, no real connection")

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise AssertionError("not used")

    def sleep(self, seconds):
        pass


def sequence_resolver(monkeypatch, answers):
    calls = iter(answers)
    monkeypatch.setattr("agent.fetch.resolve_host", lambda host: next(calls))


@pytest.mark.parametrize(
    "addrs",
    [
        ["127.0.0.1"],
        ["10.0.0.5"],
        ["169.254.169.254"],
        ["::1"],
        ["fe80::1"],
        ["::ffff:127.0.0.1"],
        ["::ffff:169.254.169.254"],
        [PUBLIC, "192.168.1.1"],
        [],
    ],
)
def test_address_violation_rejects_non_public(monkeypatch, addrs):
    monkeypatch.setattr("agent.fetch.resolve_host", lambda host: addrs)
    assert address_violation("example.org")[1] is not None


def test_address_violation_accepts_public(monkeypatch):
    monkeypatch.setattr("agent.fetch.resolve_host", lambda host: [PUBLIC, "2606:4700::1"])
    assert address_violation("example.org") == ([PUBLIC, "2606:4700::1"], None)


def test_backend_connects_to_vetted_ip_not_hostname():
    inner = RecordingBackend()
    with pytest.raises(httpcore.ConnectError):
        PinnedBackend(inner).connect_tcp("example.org", 443)
    assert inner.hosts == [PUBLIC]  # the conftest resolver's answer, not the name


def test_backend_refuses_private_answer_without_connecting(monkeypatch):
    monkeypatch.setattr("agent.fetch.resolve_host", lambda host: ["169.254.169.254"])
    inner = RecordingBackend()
    with pytest.raises(httpcore.ConnectError, match=PINNED_DENY):
        PinnedBackend(inner).connect_tcp("example.org", 80)
    assert inner.hosts == []


def test_client_transport_uses_pinned_backend(limits):
    inner = RecordingBackend()
    with make_client(limits, backend=inner) as client, pytest.raises(httpx.ConnectError):
        client.get("https://example.org/")
    assert inner.hosts == [PUBLIC]


def test_client_ignores_proxy_environment(monkeypatch, limits):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    inner = RecordingBackend()
    with make_client(limits, backend=inner) as client, pytest.raises(httpx.ConnectError):
        client.get("https://example.org/")
    assert inner.hosts == [PUBLIC]


def test_rebinding_between_check_and_connect_is_denied(monkeypatch, limits, logger):
    """First lookup (policy check) is public, second (connect) is the metadata address."""
    sequence_resolver(monkeypatch, [[PUBLIC], ["169.254.169.254"]])
    inner = RecordingBackend()
    fetcher = Fetcher(["example.org"], limits, logger, client=make_client(limits, backend=inner))
    with pytest.raises(FetchDenied, match="non-public address"):
        fetcher.get("https://example.org/feed")
    assert inner.hosts == []
    denied = [r for r in read_log(logger) if r["kind"] == "fetch_denied"]
    assert denied and PINNED_DENY in denied[-1]["reason"]
