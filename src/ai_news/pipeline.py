from __future__ import annotations

import asyncio
import json
import logging
import os
from collections import Counter
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .ai import AIUnavailable, Budget, Enhancer
from .collector import Collector, article_metadata, plain
from .models import (
    AIResponse,
    Digest,
    HistoryEvent,
    IssueState,
    NewsEvent,
    Settings,
    Source,
    SourceItem,
    Story,
)
from .network import PublicHTTP
from .selection import select_events
from .store import Store

SHANGHAI = ZoneInfo("Asia/Shanghai")


def published_digests(store: Store) -> list[Digest]:
    """Pending validation revisions must not become 'already sent' news.

    An ambiguous SMTP outcome is conservatively treated as potentially sent,
    matching the explicit-resend policy; a never-deployed pending revision isn't.
    """
    result = []
    for digest in store.digests():
        state = store.state.issues.get(digest.key)
        if state and (state.deployment == "ready" or state.email in {"sent", "unknown", "sending"}):
            result.append(digest)
    return result


def cron_for(value: str) -> str:
    hour, minute = map(int, value.split(":"))
    return f"{minute} {hour} * * *"


def cutoff_for(issue: str, morning_time: str = "08:00", evening_time: str = "20:00") -> datetime:
    # Digest validation also constrains path input; reject impossible dates before any writes.
    if len(issue) != 13 or issue[-2:] not in {"am", "pm"} or issue[10] != "-":
        raise ValueError("Expected YYYY-MM-DD-am or YYYY-MM-DD-pm")
    day = datetime.strptime(issue[:10], "%Y-%m-%d")
    hour, minute = map(int, (morning_time if issue.endswith("am") else evening_time).split(":"))
    return day.replace(hour=hour, minute=minute, tzinfo=SHANGHAI).astimezone(UTC)


def scheduled_issue(
    cron: str, now: datetime, morning_time: str = "08:00", evening_time: str = "20:00"
) -> str | None:
    if cron == "17 * * * *":
        local = now.astimezone(SHANGHAI)
        candidates = [
            f"{(local.date() - timedelta(days=days)).isoformat()}-{slot}"
            for days in (0, 1)
            for slot in ("am", "pm")
        ]
        due = [i for i in candidates if cutoff_for(i, morning_time, evening_time) <= now]
        return max(due, key=lambda i: cutoff_for(i, morning_time, evening_time))
    slot = {cron_for(morning_time): "am", cron_for(evening_time): "pm"}.get(cron)
    if not slot:
        raise ValueError("Unknown schedule")
    local = now.astimezone(SHANGHAI)
    day = local.date()
    issue = f"{day.isoformat()}-{slot}"
    cutoff = cutoff_for(issue, morning_time, evening_time)
    if cutoff > now:
        day -= timedelta(days=1)
        issue = f"{day.isoformat()}-{slot}"
        cutoff = cutoff_for(issue, morning_time, evening_time)
    return issue if now - cutoff <= timedelta(hours=6) else None


def ai_stories(response, events, decisions=None) -> list[Story]:
    by_event = {event.id: event for event in events}
    stories = []
    for value in response.stories:
        if value.duplicate_of:
            continue
        event = by_event[value.event_id]
        decision = decisions.get(event.id) if decisions else None
        if event.evidence[0].trust == "research":
            caveat = (
                "预印本，尚未确认同行评审；论文声称的结果需独立验证。"
                if event.evidence[0].source_id.startswith("arxiv-")
                else "研究机构提供的信息；研究结论需独立验证。"
            )
        else:
            caveat = "来自官方声明，性能与效果尚需独立验证。" if event.evidence[0].trust == "official" else ""
        stories.append(
            Story(
                id=event.id,
                title=value.title,
                summary=value.summary,
                impact=value.impact,
                category=decision.category if decision else value.category,
                score=round(0.7 * event.rule_score + 0.3 * value.value_score, 2),
                sources=[e.public_ref() for e in event.evidence if e.id in value.evidence_ids],
                uncertainty=" ".join(
                    x
                    for x in [
                        caveat,
                        value.uncertainty,
                        "未经官方确认，仅供前瞻观察。" if decision and decision.observation else "",
                        "来源仅提供日期，时区及准确发布时间未知。"
                        if any(e.time_precision == "day" for e in event.evidence)
                        else "",
                    ]
                    if x
                ),
                section="observation" if decision and decision.observation else "news",
                selection_reason=decision.reason if decision else "",
                backfill=event.backfill,
                entities=event.entities,
                versions=event.versions,
                event_type=event.event_type,
                previous_issue=event.previous_issue,
                update_note=event.update_note,
            )
        )
    return stories


async def refresh_frozen_evidence(events, settings):
    from urllib.parse import quote, unquote, urlsplit

    http = PublicHTTP(settings.timeout_seconds)
    for event in events:
        for evidence in event.evidence:
            frozen_excerpt = evidence.excerpt
            parsed = urlsplit(evidence.url)
            parts = parsed.path.split("/")
            try:
                if parsed.hostname == "github.com" and len(parts) >= 6 and parts[3:5] == ["releases", "tag"]:
                    endpoint = f"https://api.github.com/repos/{parts[1]}/{parts[2]}/releases/tags/" + quote(
                        unquote("/".join(parts[5:])), safe=""
                    )
                    page = await http.get(endpoint)
                    excerpt = plain(json.loads(page.text).get("body", ""))
                else:
                    page = await http.get(evidence.url)
                    _, excerpt, *_ = article_metadata(page.text)
                    from bs4 import BeautifulSoup

                    soup = BeautifulSoup(page.text, "html.parser")
                    for node in soup(["script", "style", "nav", "footer", "header"]):
                        node.decompose()
                    article = soup.find("article") or soup.find("main")
                    body = plain(str(article), 1600) if article else ""
                    if len(body) > len(excerpt):
                        excerpt = body
                if not excerpt:
                    raise AIUnavailable("ai_frozen_evidence_empty")
                evidence.excerpt = excerpt
            except AIUnavailable:
                if frozen_excerpt and "来源未提供可用摘要" not in frozen_excerpt:
                    print(
                        json.dumps(
                            {
                                "status": "frozen_evidence_refresh",
                                "event_id": event.id,
                                "source": evidence.source_id,
                                "reason": "frozen_excerpt_retained",
                            }
                        )
                    )
                    continue
                raise
            except Exception:
                if frozen_excerpt and "来源未提供可用摘要" not in frozen_excerpt:
                    print(
                        json.dumps(
                            {
                                "status": "frozen_evidence_refresh",
                                "event_id": event.id,
                                "source": evidence.source_id,
                                "reason": "frozen_excerpt_retained",
                            }
                        )
                    )
                    continue
                raise AIUnavailable("ai_frozen_evidence_unavailable") from None
    return events


def enhance_frozen(
    settings: Settings,
    store: Store,
    issue: str,
    enhancer=None,
    now=None,
    test_extra_limit: int = 0,
    base_key: str | None = None,
    validate_only: bool = False,
) -> tuple[Digest, bool]:
    """Upgrade frozen source information without recollecting, moving coverage or clearing budgets."""
    if validate_only and not base_key:
        raise ValueError("Live validation requires an explicit frozen base")
    latest = store.latest(issue)
    existing = (
        next((d for d in store.digests() if d.issue == issue and d.key == base_key), None)
        if base_key
        else latest
    )
    if not existing or not existing.stories:
        raise ValueError("A nonempty frozen digest is required")
    if (
        base_key
        and not validate_only
        and latest
        and latest.mode == "ai"
        and latest.revision > existing.revision
        and latest.cutoff == existing.cutoff
        and {s.id for s in latest.stories} == {s.id for s in existing.stories}
    ):
        return latest, False
    if existing.mode == "ai" and not base_key:
        return existing, False
    if settings.paused:
        raise ValueError("publisher_paused")
    if enhancer is None and validate_only:
        remaining = (
            test_extra_limit - store.state.ai_test_attempts.get(issue, 0)
            if test_extra_limit
            else settings.ai_run_limit - store.state.ai_issue_attempts.get(issue, 0)
        )
        if remaining < 2:
            raise AIUnavailable("ai_validation_needs_summary_and_review_slots")
    now = now or datetime.now(UTC)
    events = [
        NewsEvent(
            id=s.id,
            rule_score=s.score,
            entities=s.entities,
            versions=s.versions,
            event_type=s.event_type,
            previous_issue=s.previous_issue,
            update_note=s.update_note,
            evidence=[
                SourceItem(**ref.model_dump(), collected_at=now, excerpt=s.summary if index == 0 else "")
                for index, ref in enumerate(s.sources)
            ],
        )
        for s in existing.stories
    ]
    if enhancer is None:
        # Frozen rules output contains at most 500 characters and can even be
        # a missing-excerpt placeholder. Re-read the SAME cited originals for
        # verification; keep the event set, IDs and publication metadata frozen.
        asyncio.run(refresh_frozen_evidence(events, settings))
    processor = enhancer or Enhancer(settings, store, issue=issue, test_extra_limit=test_extra_limit)
    if enhancer is None:
        processor.budget.validation_only = validate_only
    compact_recovery = False
    split_budget_recovery = False
    if enhancer is not None:
        response = processor.enhance(events)
    elif base_key and store.state.ai_issue_attempts.get(issue, 0) >= settings.ai_run_limit - 2:
        # Use the final two persisted requests for one complete alternate-model
        # summary batch and one independent review. Neither phase may retry.
        compact_recovery = True
        native_primary = settings.model in {
            model.strip() for model in os.environ.get("AI_NATIVE_SCHEMA_MODELS", "").split(",")
        }
        recovery_model = settings.model if validate_only or native_primary else settings.backup_model
        production_remaining = settings.ai_run_limit - store.state.ai_issue_attempts.get(issue, 0)
        test_remaining = test_extra_limit - store.state.ai_test_attempts.get(issue, 0)
        split_budget_recovery = bool(
            not validate_only and test_extra_limit and production_remaining == 1 and test_remaining == 1
        )
        if split_budget_recovery:
            # Pair the final production slot for summaries with the last
            # separately authorized review slot; each stage is reserved once.
            processor = Enhancer(settings, store, issue=issue)
            recovery_model = settings.model
        elif (
            not validate_only
            and not native_primary
            and test_extra_limit
            and store.state.ai_test_attempts.get(issue, 0) >= 2
            and settings.tertiary_model
        ):
            # A prior separately-authorized validation attempt already showed
            # numeric rejection on the first backup. Use the next free model.
            recovery_model = settings.tertiary_model
        response = processor.enhance(
            events,
            initial_model=recovery_model,
            max_repairs=0 if split_budget_recovery else (1 if test_extra_limit else 0),
            max_provider_retries=0 if split_budget_recovery else (1 if test_extra_limit else 0),
            allow_model_fallback=bool(test_extra_limit) and not split_budget_recovery,
        )
    else:
        remaining = settings.ai_run_limit - store.state.ai_issue_attempts.get(issue, 0)
        response = processor.enhance(
            events,
            allow_partial=True,
            individual=bool(base_key) and not validate_only and remaining >= len(events) * 2 + 1,
        )
    # A frozen baseline is the authority for membership. Duplicate suggestions
    # are advisory and cannot delete a separately verified original event.
    for story in response.stories:
        story.duplicate_of = None
    if {s.event_id for s in response.stories} != {e.id for e in events}:
        # A partial draft cannot be published. Preserve the remaining calls
        # for a complete recovery instead of reviewing only its valid siblings.
        raise AIUnavailable("ai_frozen_coverage_incomplete")
    if enhancer is None:
        from .editorial import EditorialEnhancer

        reviewer_budget = (
            Budget(settings, store, issue=issue, test_extra_limit=test_extra_limit)
            if split_budget_recovery
            else processor.budget
        )
        reviewer_budget.validation_only = validate_only
        reviewer = EditorialEnhancer(settings, store, client=processor.client, budget=reviewer_budget)
        if compact_recovery:
            reviewer.used_model = settings.model
        response = AIResponse(
            stories=reviewer.review_summaries(
                processor.client,
                response.stories,
                events,
                max_repairs=(0 if split_budget_recovery else (1 if test_extra_limit else 0))
                if compact_recovery
                else 1,
                max_provider_retries=0 if split_budget_recovery else (1 if test_extra_limit else 1),
                allow_model_fallback=not split_budget_recovery,
                recover_failed=not compact_recovery or (bool(test_extra_limit) and not split_budget_recovery),
            )
        )
    if len(response.stories) != len(events) or {
        s.event_id for s in response.stories if not s.duplicate_of
    } != {e.id for e in events}:
        raise AIUnavailable("ai_frozen_coverage_incomplete")
    stories = sorted(ai_stories(response, events), key=lambda story: (-story.score, story.id))
    digest = existing.model_copy(
        update={
            "revision": latest.revision + 1,
            "created_at": now,
            "mode": "ai",
            "stories": stories,
            "warnings": [
                w for w in existing.warnings if w not in {"ai_unavailable", "ai_coverage_incomplete"}
            ],
        }
    )
    if validate_only:
        # Reservations/audits remain durable; a live validation must never
        # create a pending revision that a later scheduled run could publish.
        return digest, False
    store.state.issues[digest.key] = IssueState()
    store.save_digest(digest)
    logging.getLogger(__name__).warning(
        "AI model accepted: %s", getattr(processor, "used_model", settings.model)
    )
    return digest, True


def generate(
    settings: Settings,
    sources: list[Source],
    store: Store,
    issue: str,
    regenerate: bool = False,
    now: datetime | None = None,
    collector=None,
    enhancer=None,
    validate_only: bool = False,
    recover_empty_rules: bool = False,
) -> tuple[Digest, bool]:
    now = now or datetime.now(UTC)
    cutoff = cutoff_for(issue, settings.morning_time, settings.evening_time)
    if cutoff > now:
        raise ValueError("Cannot generate an unfinished future period")
    existing = store.latest(issue)
    if recover_empty_rules and (
        existing is None
        or existing.mode != "rules"
        or existing.stories
        or "ai_unavailable" not in existing.warnings
    ):
        raise ValueError("An empty degraded rules digest is required")
    if existing and not regenerate and not validate_only and not recover_empty_rules:
        return existing, False
    if settings.paused:
        raise ValueError("publisher_paused")
    # Both editions revisit 24h plus the 24–48h important-backfill pool. History is
    # authoritative for already-published events; a coverage watermark is not rejection.
    start = cutoff - timedelta(hours=48)
    backfill = bool(store.state.last_covered_at and cutoff < store.state.last_covered_at)
    cache = {} if regenerate or backfill or validate_only or recover_empty_rules else store.state.source_cache
    items, caches = asyncio.run(
        (collector or Collector(settings, cutoff=cutoff)).collect(sources, cache, now)
    )
    if not caches or all(cache.status == "error" for cache in caches.values()):
        if recover_empty_rules:
            return existing, False
        raise RuntimeError("all_sources_unavailable")
    public = published_digests(store)
    known_issues = {d.issue for d in store.digests()}
    history = [h for h in store.state.history if h.issue not in known_issues and h.issue != issue]
    history.extend(
        HistoryEvent(
            id=s.id,
            issue=d.issue,
            cutoff=d.cutoff,
            title=s.sources[0].title,
            urls=[r.url for r in s.sources],
            entities=s.entities,
            versions=s.versions,
            event_type=s.event_type,
        )
        for d in public
        if d.issue != issue
        for s in d.stories
    )
    events = select_events(items, sources, start, cutoff, history, settings.dedup_hours)
    events = events[: settings.ai_candidates]
    warnings = ["source_errors"] if any(cache.status == "error" for cache in caches.values()) else []
    stories = []
    mode = "rules"
    frozen_selection = False
    editor = None
    if events and settings.ai_enabled:
        try:
            if settings.editorial_enabled and enhancer is None:
                from .editorial import EditorialEnhancer

                latest = {}
                for d in public:
                    if (
                        d.issue != issue
                        and d.cutoff >= cutoff - timedelta(days=30)
                        and d.editorial_version == 2
                    ):
                        if d.issue not in latest or d.revision > latest[d.issue].revision:
                            latest[d.issue] = d
                counts = Counter(s.category for d in latest.values() for s in d.news)
                editor = EditorialEnhancer(settings, store, issue=issue)
                editor.budget.validation_only = validate_only
                response, decisions, selected = editor.edit(events, cutoff, dict(counts))
                stories = ai_stories(response, selected, decisions)
            else:
                # With no editorial ranking, apply the configured selection
                # limit before drafting so a complete AI result is never sliced.
                events = events[: settings.max_items]
                processor = enhancer or Enhancer(settings, store, issue=issue)
                if enhancer is None:
                    processor.budget.validation_only = validate_only
                response = processor.enhance(events)
                if enhancer is None:
                    from .editorial import EditorialEnhancer

                    response = AIResponse(
                        stories=EditorialEnhancer(
                            settings, store, client=processor.client, budget=processor.budget
                        ).review_summaries(processor.client, response.stories, events)
                    )
                if len(response.stories) != len(events) or {
                    s.event_id for s in response.stories if not s.duplicate_of
                } != {e.id for e in events}:
                    raise AIUnavailable("ai_summary_coverage_incomplete")
                stories = ai_stories(response, events)
            mode = "ai"
        except AIUnavailable as exc:
            logging.getLogger(__name__).warning("AI degraded: %s", exc)
            warnings.append("ai_unavailable")
            if editor is not None and getattr(editor, "selected_events", None):
                events = editor.selected_events
                frozen_selection = True
                warnings.append("ai_coverage_incomplete")
    if recover_empty_rules and mode != "ai":
        return existing, False
    if mode == "rules":
        observers = 0
        for event in events:
            primary = event.evidence[0]
            if settings.editorial_enabled and not frozen_selection:
                if (
                    primary.trust == "research"
                    or event.rule_score < settings.importance_threshold
                    or event.backfill
                    and event.rule_score < 80
                ):
                    continue
                if event.observation and observers >= settings.max_observations:
                    continue
                observers += event.observation
            stories.append(
                Story(
                    id=event.id,
                    title=primary.title,
                    summary=primary.excerpt[:500] or "来源未提供可用摘要，请阅读原文。",
                    impact="",
                    category="来源原文",
                    score=round(event.rule_score, 2),
                    sources=[e.public_ref() for e in event.evidence],
                    uncertainty="AI 增强未完成；以下为来源信息，不代表已经完成事实复核。",
                    entities=event.entities,
                    versions=event.versions,
                    event_type=event.event_type,
                    previous_issue=event.previous_issue,
                    update_note=event.update_note,
                    section="observation" if event.observation else "news",
                    backfill=event.backfill,
                )
            )
    # Preserve AI's global importance order; observations never displace formal Top3.
    if mode == "rules" or not settings.editorial_enabled or enhancer is not None:
        stories.sort(key=lambda story: (-story.score, story.id))
    stories.sort(key=lambda story: story.section == "observation")
    stories = stories[: settings.max_items]
    if not stories:
        warnings.append("no_new_items")
    digest = Digest(
        issue=issue,
        revision=existing.revision + 1 if existing else 1,
        created_at=now,
        cutoff=cutoff,
        window_start=start,
        mode=mode,
        stories=stories,
        warnings=warnings,
        editorial_version=2 if settings.editorial_enabled else 1,
    )
    if validate_only:
        return digest, False
    store.state.issues[digest.key] = IssueState()
    # Backfills must not consume ETags or move coverage for later live periods.
    if store.state.last_covered_at is None or cutoff >= store.state.last_covered_at:
        for value in items:
            if value.published_at is not None and value.published_at > cutoff and value.source_id in caches:
                caches[value.source_id].etag = ""
                caches[value.source_id].modified = ""
        store.state.source_cache.update(caches)
        store.state.last_covered_at = cutoff
    store.state.history = [
        h
        for h in store.state.history
        if h.cutoff >= now - timedelta(days=settings.history_days) and h.issue != issue
    ]
    store.state.history.extend(
        HistoryEvent(
            id=s.id,
            issue=issue,
            cutoff=cutoff,
            title=s.sources[0].title,
            urls=[ref.url for ref in s.sources],
            entities=s.entities,
            versions=s.versions,
            event_type=s.event_type,
        )
        for s in stories
    )
    store.save_digest(digest)
    return digest, True
