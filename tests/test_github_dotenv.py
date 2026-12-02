from __future__ import annotations

from shorts_intelligence.fe_v4 import local_runner


def test_dotenv_token_candidates_try_fine_grained_then_classic(monkeypatch):
    monkeypatch.setenv("SHORTSLM_GITHUB_FINE_GRAINED_TOKEN", "fine-token")
    monkeypatch.setenv("SHORTSLM_GITHUB_CLASSIC_TOKEN", "classic-token")
    monkeypatch.setenv("GH_TOKEN", "legacy-token")
    candidates = local_runner._resolve_github_token_candidates(None, "GH_TOKEN")
    assert candidates == [
        ("fine-grained .env token", "fine-token"),
        ("classic .env token", "classic-token"),
        ("GH_TOKEN environment token", "legacy-token"),
    ]


def test_dotenv_token_candidates_deduplicate_same_secret(monkeypatch):
    monkeypatch.setenv("SHORTSLM_GITHUB_FINE_GRAINED_TOKEN", "same-token")
    monkeypatch.setenv("SHORTSLM_GITHUB_CLASSIC_TOKEN", "same-token")
    candidates = local_runner._resolve_github_token_candidates(None, "GH_TOKEN")
    assert candidates == [("fine-grained .env token", "same-token")]


def test_explicit_prompt_does_not_fall_back_to_dotenv(monkeypatch):
    monkeypatch.setenv("SHORTSLM_GITHUB_FINE_GRAINED_TOKEN", "fine-token")
    monkeypatch.setattr(local_runner.getpass, "getpass", lambda _prompt: "manual-token")
    candidates = local_runner._resolve_github_token_candidates(
        None, "GH_TOKEN", prompt=True
    )
    assert candidates == [("explicit CLI credential", "manual-token")]


def test_accessible_token_selector_falls_back_to_classic(monkeypatch):
    attempts = []

    class FakePublisher:
        def __init__(self, repository, branch, prefix, token):
            attempts.append(token)
            if token == "fine-token":
                raise RuntimeError("private repository not visible")

        def get_branch_head(self):
            return "head-sha"

    monkeypatch.setattr(local_runner, "GitHubFeaturePublisher", FakePublisher)
    token, publisher, label = local_runner._select_accessible_github_token(
        [
            ("fine-grained .env token", "fine-token"),
            ("classic .env token", "classic-token"),
        ],
        "Arhanpg/ShortsLM-Personal-Features",
        "main",
        "personal_pilot/features",
    )
    assert attempts == ["fine-token", "classic-token"]
    assert token == "classic-token"
    assert label == "classic .env token"
    assert publisher.get_branch_head() == "head-sha"


def test_no_configured_tokens_has_actionable_error():
    try:
        local_runner._select_accessible_github_token(
            [], "Arhanpg/ShortsLM-Personal-Features", "main", "personal_pilot/features"
        )
    except RuntimeError as exc:
        assert "project-root .env" in str(exc)
    else:
        raise AssertionError("expected missing-token diagnostic")
