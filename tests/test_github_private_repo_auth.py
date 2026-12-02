from __future__ import annotations

from shorts_intelligence.fe_v4.local_runner import GitHubFeaturePublisher


class _Response:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = {}
        self.text = ""

    def json(self):
        return self._payload


class _Session:
    def __init__(self, responses):
        self.headers = {}
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)


def test_private_repo_404_reports_authenticated_account_mismatch():
    session = _Session([
        _Response(404),
        _Response(200, {"login": "different-account"}),
    ])

    try:
        GitHubFeaturePublisher(
            "Arhanpg/ShortsLM-Personal-Features",
            "main",
            "personal_pilot/features",
            "test-token",
            session=session,
        )
    except RuntimeError as exc:
        message = str(exc)
    else:
        raise AssertionError("publisher must reject a token from a different owner account")

    assert "authenticated this token as @different-account" in message
    assert "owner is @Arhanpg" in message
    assert all("test-token" not in str(call) for call in session.calls)


def test_private_repo_404_reports_missing_repo_visibility_for_expected_account():
    session = _Session([
        _Response(404),
        _Response(200, {"login": "Arhanpg"}),
    ])

    try:
        GitHubFeaturePublisher(
            "Arhanpg/ShortsLM-Personal-Features",
            "main",
            "personal_pilot/features",
            "test-token",
            session=session,
        )
    except RuntimeError as exc:
        message = str(exc)
    else:
        raise AssertionError("publisher must reject inaccessible private repository")

    assert "authenticated this token as @Arhanpg" in message
    assert "cannot see Arhanpg/ShortsLM-Personal-Features" in message
    assert "Repository access" in message
