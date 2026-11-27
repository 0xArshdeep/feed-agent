from __future__ import annotations

import httpx
import pytest

from agent.fetch import FetchCapReached, FetchDenied, Fetcher
from tests.conftest import read_log

ALLOWED = ["feeds.example.org", "blog.example.org"]


def make_fetcher(limits, logger, routes: dict[str, httpx.Response]) -> tuple[Fetcher, list[str]]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append(url)
        return routes.get(url, httpx.Response(404))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return Fetcher(ALLOWED, limits, logger, client=client), seen


def test_allowlisted_host_fetched_and_logged(limits, logger):
    f, seen = make_fetcher(
        limits, logger, {"https://feeds.example.org/rss": httpx.Response(200, text="ok")}
    )
    res = f.get("https://feeds.example.org/rss")
    assert res.status == 200 and res.text == "ok" and res.depth == 0
    assert seen == ["https://feeds.example.org/rss"]
    last = read_log(logger)[-1]
    assert last["kind"] == "fetch" and last["url"] == "https://feeds.example.org/rss"


def test_host_match_is_case_insensitive(limits, logger):
    f, _ = make_fetcher(limits, logger, {"https://feeds.example.org/rss": httpx.Response(200)})
    assert f.get("https://FEEDS.example.org/rss").status == 200


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.net/x",
        "https://example.org/x",  # parent domain of an allowlisted host is not allowlisted
        "https://feeds.example.org.evil.net/x",
    ],
)
def test_non_allowlisted_host_denied_without_request(limits, logger, url):
    f, seen = make_fetcher(limits, logger, {})
    with pytest.raises(FetchDenied):
        f.get(url)
    assert seen == []
    assert read_log(logger)[-1]["kind"] == "fetch_denied"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://feeds.example.org/x",
        "https://user:pw@feeds.example.org/x",
        "http://127.0.0.1/x",
        "http://[::1]/x",
        "http://localhost/x",
    ],
)
def test_unsafe_urls_denied(limits, logger, url):
    f, seen = make_fetcher(limits, logger, {})
    with pytest.raises(FetchDenied):
        f.get(url)
    assert seen == []


def test_one_hop_link_allowed_from_depth0_parent(limits, logger):
    routes = {
        "https://blog.example.org/post": httpx.Response(200, text="article"),
        "https://docs.vendor.test/advisory": httpx.Response(200, text="primary"),
    }
    f, _ = make_fetcher(limits, logger, routes)
    parent = f.get("https://blog.example.org/post")
    assert f.allow_links_from(parent, ["https://docs.vendor.test/advisory#section"]) == 1
    res = f.get("https://docs.vendor.test/advisory")
    assert res.depth == 1 and res.text == "primary"


def test_relative_links_resolve_against_parent(limits, logger):
    routes = {
        "https://blog.example.org/a/post": httpx.Response(200),
        "https://blog.example.org/a/other": httpx.Response(200),
    }
    f, _ = make_fetcher(limits, logger, routes)
    parent = f.get("https://blog.example.org/a/post")
    f.allow_links_from(parent, ["other"])
    assert f.get("https://blog.example.org/a/other").status == 200


def test_second_hop_denied(limits, logger):
    routes = {
        "https://blog.example.org/post": httpx.Response(200),
        "https://docs.vendor.test/a": httpx.Response(200),
        "https://third.party.test/b": httpx.Response(200),
    }
    f, seen = make_fetcher(limits, logger, routes)
    parent = f.get("https://blog.example.org/post")
    f.allow_links_from(parent, ["https://docs.vendor.test/a"])
    hop1 = f.get("https://docs.vendor.test/a")
    assert f.allow_links_from(hop1, ["https://third.party.test/b"]) == 0
    with pytest.raises(FetchDenied):
        f.get("https://third.party.test/b")
    assert "https://third.party.test/b" not in seen


def test_redirect_to_off_list_host_denied(limits, logger):
    routes = {
        "https://feeds.example.org/rss": httpx.Response(
            302, headers={"location": "https://evil.example.net/rss"}
        ),
    }
    f, seen = make_fetcher(limits, logger, routes)
    with pytest.raises(FetchDenied):
        f.get("https://feeds.example.org/rss")
    assert seen == ["https://feeds.example.org/rss"]


def test_redirect_between_allowlisted_hosts_followed(limits, logger):
    routes = {
        "https://feeds.example.org/old": httpx.Response(
            301, headers={"location": "https://blog.example.org/new"}
        ),
        "https://blog.example.org/new": httpx.Response(200, text="moved"),
    }
    f, _ = make_fetcher(limits, logger, routes)
    res = f.get("https://feeds.example.org/old")
    assert res.final_url == "https://blog.example.org/new" and res.text == "moved"


def test_one_hop_redirect_same_host_allowed_other_host_denied(limits, logger):
    routes = {
        "https://blog.example.org/post": httpx.Response(200),
        "https://docs.vendor.test/a": httpx.Response(301, headers={"location": "/b"}),
        "https://docs.vendor.test/b": httpx.Response(200, text="ok"),
        "https://docs.vendor.test/c": httpx.Response(
            302, headers={"location": "https://elsewhere.test/"}
        ),
    }
    f, _ = make_fetcher(limits, logger, routes)
    parent = f.get("https://blog.example.org/post")
    f.allow_links_from(parent, ["https://docs.vendor.test/a", "https://docs.vendor.test/c"])
    assert f.get("https://docs.vendor.test/a").text == "ok"
    with pytest.raises(FetchDenied):
        f.get("https://docs.vendor.test/c")


def test_redirect_loop_capped(limits, logger):
    routes = {
        "https://feeds.example.org/a": httpx.Response(302, headers={"location": "/b"}),
        "https://feeds.example.org/b": httpx.Response(302, headers={"location": "/a"}),
    }
    f, seen = make_fetcher(limits, logger, routes)
    with pytest.raises(FetchDenied, match="max_redirects"):
        f.get("https://feeds.example.org/a")
    assert len(seen) == limits.max_redirects + 1


def test_max_fetches_cap(limits, logger):
    f, seen = make_fetcher(limits, logger, {"https://feeds.example.org/rss": httpx.Response(200)})
    for _ in range(limits.max_fetches):
        f.get("https://feeds.example.org/rss")
    with pytest.raises(FetchCapReached):
        f.get("https://feeds.example.org/rss")
    assert len(seen) == limits.max_fetches


def test_max_primary_fetches_cap(limits, logger):
    routes = {"https://blog.example.org/post": httpx.Response(200)}
    links = [f"https://docs.vendor.test/{i}" for i in range(5)]
    routes |= {u: httpx.Response(200) for u in links}
    f, _ = make_fetcher(limits, logger, routes)
    f.allow_links_from(f.get("https://blog.example.org/post"), links)
    for u in links[: limits.max_primary_fetches]:
        f.get(u)
    with pytest.raises(FetchCapReached):
        f.get(links[limits.max_primary_fetches])


def test_response_size_cap(limits, logger):
    small = limits.model_copy(update={"max_response_bytes": 10})
    f, _ = make_fetcher(
        small, logger, {"https://feeds.example.org/big": httpx.Response(200, content=b"x" * 11)}
    )
    with pytest.raises(FetchDenied, match="larger than"):
        f.get("https://feeds.example.org/big")


def test_transport_error_logged(limits, logger):
    def handler(request):
        raise httpx.ConnectTimeout("timeout", request=request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    f = Fetcher(ALLOWED, limits, logger, client=client)
    with pytest.raises(httpx.ConnectTimeout):
        f.get("https://feeds.example.org/rss")
    assert read_log(logger)[-1]["kind"] == "fetch_error"


def _primary_fetcher(limits, logger, routes):
    seen: list[str] = []

    def handler(request):
        seen.append(str(request.url))
        return routes.get(str(request.url), httpx.Response(200, text="ok"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    f = Fetcher(ALLOWED, limits, logger, client=client, primary_hosts=["docs.vendor.example"])
    return f, seen


def test_primary_host_link_reachable_from_depth1_page(limits, logger):
    f, _ = _primary_fetcher(limits, logger, {})
    parent = f.get("https://blog.example.org/post")
    f.allow_links_from(parent, ["https://news.other.test/article"])
    article = f.get("https://news.other.test/article")
    assert article.depth == 1
    f.allow_links_from(article, ["https://docs.vendor.example/advisory", "https://random.test/x"])
    assert f.get("https://docs.vendor.example/advisory").depth == 2
    with pytest.raises(FetchDenied):
        f.get("https://random.test/x")  # non-primary link from a depth-1 page


def test_primary_host_url_not_fetchable_unless_linked(limits, logger):
    f, seen = _primary_fetcher(limits, logger, {})
    with pytest.raises(FetchDenied):
        f.get("https://docs.vendor.example/anything")
    assert seen == []


def test_primary_host_page_unlocks_nothing(limits, logger):
    f, _ = _primary_fetcher(limits, logger, {})
    parent = f.get("https://blog.example.org/post")
    f.allow_links_from(parent, ["https://docs.vendor.example/a"])
    primary = f.get("https://docs.vendor.example/a")
    assert primary.depth == 2
    assert f.allow_links_from(primary, ["https://docs.vendor.example/b", "https://x.test/"]) == 0
    with pytest.raises(FetchDenied):
        f.get("https://docs.vendor.example/b")


def test_primary_host_redirect_must_stay_on_host(limits, logger):
    routes = {
        "https://docs.vendor.example/old": httpx.Response(
            301, headers={"location": "https://elsewhere.test/new"}
        )
    }
    f, _ = _primary_fetcher(limits, logger, routes)
    parent = f.get("https://blog.example.org/post")
    f.allow_links_from(parent, ["https://docs.vendor.example/old"])
    with pytest.raises(FetchDenied, match="redirect"):
        f.get("https://docs.vendor.example/old")


def test_primary_fetches_count_against_cap(limits, logger):
    f, _ = _primary_fetcher(limits, logger, {})
    parent = f.get("https://blog.example.org/post")
    links = [f"https://docs.vendor.example/{i}" for i in range(5)]
    f.allow_links_from(parent, links)
    for u in links[: limits.max_primary_fetches]:
        f.get(u)
    with pytest.raises(FetchCapReached):
        f.get(links[limits.max_primary_fetches])


@pytest.mark.parametrize(
    "url",
    [
        "http://2130706433/",
        "http://0x7f000001/",
        "http://127.1/",
        "http://[oops/",
        "https://example.org:99999/",
    ],
)
def test_numeric_and_malformed_hosts_denied_not_raised(limits, logger, url):
    f, seen = make_fetcher(limits, logger, {})
    with pytest.raises(FetchDenied):
        f.get(url)
    assert seen == []


@pytest.mark.parametrize("addr", ["127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"])
def test_host_resolving_to_non_public_address_denied(limits, logger, monkeypatch, addr):
    monkeypatch.setattr("agent.fetch.resolve_host", lambda host: [addr])
    f, seen = make_fetcher(limits, logger, {"https://feeds.example.org/rss": httpx.Response(200)})
    with pytest.raises(FetchDenied, match="non-public"):
        f.get("https://feeds.example.org/rss")
    assert seen == []


def test_redirect_target_resolution_is_checked(limits, logger, monkeypatch):
    def resolve(host):
        return ["10.0.0.1"] if host == "blog.example.org" else ["93.184.216.34"]

    monkeypatch.setattr("agent.fetch.resolve_host", resolve)
    routes = {
        "https://feeds.example.org/a": httpx.Response(
            302, headers={"location": "https://blog.example.org/b"}
        )
    }
    f, seen = make_fetcher(limits, logger, routes)
    with pytest.raises(FetchDenied, match="non-public"):
        f.get("https://feeds.example.org/a")
    assert seen == ["https://feeds.example.org/a"]


def test_unresolvable_host_denied(limits, logger, monkeypatch):
    def fail(host):
        raise OSError("no such host")

    monkeypatch.setattr("agent.fetch.resolve_host", fail)
    f, _ = make_fetcher(limits, logger, {})
    with pytest.raises(FetchDenied, match="did not resolve"):
        f.get("https://feeds.example.org/rss")


def test_malformed_links_skipped_when_registering(limits, logger):
    f, _ = make_fetcher(limits, logger, {"https://blog.example.org/post": httpx.Response(200)})
    parent = f.get("https://blog.example.org/post")
    assert f.allow_links_from(parent, ["http://[oops/", "https://docs.vendor.test/ok"]) == 1


def test_article_fetches_do_not_use_primary_budget(limits, logger):
    links = [f"https://news.other.test/{i}" for i in range(5)]
    f, _ = make_fetcher(limits, logger, {"https://blog.example.org/post": httpx.Response(200)})
    f.allow_links_from(f.get("https://blog.example.org/post"), links)
    for u in links:
        f.get(u, purpose="article")
    assert f.primary_fetch_count == 0 and f.article_fetch_count == 5
