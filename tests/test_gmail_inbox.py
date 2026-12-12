import httpx

from careerhunter import gmail_inbox


def test_classification_conservative():
    assert gmail_inbox.classify("Interview invitation", "") == "interview"
    assert gmail_inbox.classify("Interview invitation", "Thank you for applying") == "needs_review"


def test_disabled_does_not_contact_google(monkeypatch):
    monkeypatch.delenv("CAREERHUNTER_GMAIL_READONLY_ENABLED", raising=False)
    assert gmail_inbox.review_inbox() == {"status": "not_configured", "items": []}


def test_bounded_read_only(monkeypatch):
    monkeypatch.setenv("CAREERHUNTER_GMAIL_READONLY_ENABLED", "true")
    for key in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"):
        monkeypatch.setenv("GMAIL_READONLY_" + key, "fake-test")
    calls = []

    def handler(request):
        calls.append((request.method, str(request.url)))
        if str(request.url) == gmail_inbox.TOKEN:
            return httpx.Response(200, json={"access_token": "test",
                                             "scope": gmail_inbox.SCOPE})
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": "abc"}, {"id": "abc"},
                                                         {"id": "../invalid"}]})
        return httpx.Response(200, json={"snippet": "schedule an interview",
                                        "payload": {"headers": [{"name": "Subject",
                                                                "value": "Recruiting"}]}})

    original = httpx.Client
    monkeypatch.setattr(gmail_inbox.httpx, "Client",
                        lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    result = gmail_inbox.review_inbox()
    assert result["status"] == "ready"
    assert len(result["items"]) == 1
    assert result["items"][0]["category"] == "interview"
    assert len(calls) == 3
    assert all(method == "GET" for method, _ in calls[1:])
    assert all("/send" not in url for _, url in calls)
