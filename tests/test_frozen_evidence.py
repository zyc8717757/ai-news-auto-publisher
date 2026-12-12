import asyncio
import json

import pytest

from ai_news.ai import AIUnavailable
from ai_news.models import NewsEvent
from ai_news.network import Page
from ai_news.pipeline import refresh_frozen_evidence


def test_incomplete_frozen_draft_never_spends_review_slot(settings, tmp_path, digest, monkeypatch):
    from ai_news.ai import Enhancer
    from ai_news.editorial import EditorialEnhancer
    from ai_news.models import AIResponse
    from ai_news.pipeline import enhance_frozen
    from ai_news.store import Store

    store = Store(tmp_path)
    base = digest.model_copy(update={"mode": "rules"})
    store.save_digest(base)

    async def refresh(events, settings):
        return events

    monkeypatch.setattr("ai_news.pipeline.refresh_frozen_evidence", refresh)
    monkeypatch.setattr(Enhancer, "enhance", lambda *args, **kwargs: AIResponse(stories=[]))
    monkeypatch.setattr(
        EditorialEnhancer, "review_summaries", lambda *a, **kw: pytest.fail("Incomplete draft sent to review")
    )
    with pytest.raises(AIUnavailable, match="ai_frozen_coverage_incomplete"):
        enhance_frozen(settings, store, base.issue, base_key=base.key, validate_only=True)
    assert store.digests() == [base]


def test_empty_frozen_excerpt_is_replaced_from_the_same_cited_original(settings, source_item, monkeypatch):
    event = NewsEvent(
        id="frozen", evidence=[source_item.model_copy(update={"excerpt": "来源未提供可用摘要，请阅读原文。"})]
    )
    ref = event.evidence[0].model_dump()
    urls = []

    async def get(self, url):
        urls.append(url)
        return Page(
            200,
            "<html><main><h1>Original article</h1><p>Memory is 128GB. The announced product uses local AI.</p></main></html>",
            {},
            url,
        )

    monkeypatch.setattr("ai_news.pipeline.PublicHTTP.get", get)
    asyncio.run(refresh_frozen_evidence([event], settings))
    assert urls == [ref["url"]]
    assert "128GB" in event.evidence[0].excerpt
    assert {k: v for k, v in event.evidence[0].model_dump().items() if k != "excerpt"} == {
        k: v for k, v in ref.items() if k != "excerpt"
    }


def test_frozen_github_release_uses_its_exact_tag_not_latest(settings, source_item, monkeypatch):
    event = NewsEvent(
        id="frozen",
        evidence=[
            source_item.model_copy(
                update={"url": "https://github.com/lab/project/releases/tag/checkpoint%3D%3D4.3.0"}
            )
        ],
    )
    urls = []

    async def get(self, url):
        urls.append(url)
        return Page(200, json.dumps({"body": "Fixed version 4.3.0."}), {}, url)

    monkeypatch.setattr("ai_news.pipeline.PublicHTTP.get", get)
    asyncio.run(refresh_frozen_evidence([event], settings))
    assert urls == ["https://api.github.com/repos/lab/project/releases/tags/checkpoint%3D%3D4.3.0"]
    assert event.evidence[0].excerpt == "Fixed version 4.3.0."


def test_unavailable_original_stops_before_any_ai_request(settings, source_item, monkeypatch):
    event = NewsEvent(
        id="frozen", evidence=[source_item.model_copy(update={"excerpt": "来源未提供可用摘要，请阅读原文。"})]
    )

    async def get(self, url):
        raise RuntimeError("network offline")

    monkeypatch.setattr("ai_news.pipeline.PublicHTTP.get", get)
    with pytest.raises(AIUnavailable, match="evidence_unavailable"):
        asyncio.run(refresh_frozen_evidence([event], settings))


def test_unavailable_original_retains_verified_nonempty_snapshot_without_inventing_evidence(
    settings, source_item, monkeypatch
):
    event = NewsEvent(id="frozen", evidence=[source_item])
    before = event.evidence[0].model_dump()

    async def get(self, url):
        raise RuntimeError("offline")

    monkeypatch.setattr("ai_news.pipeline.PublicHTTP.get", get)
    asyncio.run(refresh_frozen_evidence([event], settings))
    assert event.evidence[0].model_dump() == before
