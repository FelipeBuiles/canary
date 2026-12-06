from __future__ import annotations
from novel_to_comic.server import pipeline_operations

import json
from pathlib import Path
from uuid import uuid4
from starlette.testclient import TestClient
from unittest.mock import MagicMock

from tests.queue_fixtures import create_app
from novel_to_comic.server.auth import get_current_user
from novel_to_comic.server.deps import get_project
from novel_to_comic.server.routers import pipeline
from novel_to_comic.server.routers import projects
from novel_to_comic.server.routers import styles
from novel_to_comic.state import save_state, PipelineState, StageState, StageStatus
from novel_to_comic.artifacts import read_story_bible, write_story_bible
from novel_to_comic.briefing import propose_brief
from novel_to_comic.models.story_bible import Character, Scene, StoryBible
from novel_to_comic.models.validation import InvariantFailure, StageValidation
from novel_to_comic.source_extraction import produce_source_document
from novel_to_comic.target_artifacts import TargetArtifacts
from novel_to_comic.config import Config


def _make_state() -> PipelineState:
    return PipelineState(
        project_name="Test Project",
        novel_path="input/test.txt",
        created_at="2026-01-01T00:00:00Z",
    )


def test_get_story_missing_artifact_returns_404(tmp_path: Path):
    project_dir = tmp_path / "test_project"
    project_dir.mkdir()
    state = _make_state()
    save_state(state, project_dir)

    app = create_app(tmp_path)
    app.dependency_overrides[get_project] = lambda: (project_dir, Config(), state)
    client = TestClient(app)

    # Calling /story when story_bible.json doesn't exist should return 404 Not Found
    res = client.get("/api/projects/test_project/parts/part_0001/story")
    assert res.status_code == 404
    assert "story_bible" in res.json()["detail"]

    # Calling /story-bible when story_bible.json doesn't exist should return 404 Not Found
    res_bible = client.get("/api/projects/test_project/story-bible")
    assert res_bible.status_code == 404
    assert "story_bible" in res_bible.json()["detail"]


def test_get_story_existing_artifact_returns_200(tmp_path: Path):
    project_dir = tmp_path / "test_project"
    project_dir.mkdir()
    state = _make_state()
    save_state(state, project_dir)
    bible = StoryBible(
        title="Test Title",
        author="Test Author",
        total_scenes=0,
        characters=[],
        locations=[],
        scenes=[],
        sequences=[],
    )
    write_story_bible(project_dir, bible)

    app = create_app(tmp_path)
    app.dependency_overrides[get_project] = lambda: (project_dir, Config(), state)
    client = TestClient(app)

    res = client.get("/api/projects/test_project/parts/part_0001/story")
    assert res.status_code == 200
    data = res.json()
    assert data["story_bible"]["title"] == "Test Title"
    assert data["story_bible"]["author"] == "Test Author"
    assert data["brief"] is None


def _anchor_scene(scene_id: str, title: str, quote: str) -> Scene:
    return Scene(
        id=scene_id,
        chapter=1,
        title=title,
        location_id="location_room",
        character_ids=[],
        summary="A scene.",
        scene_type="action",
        narrative_beat="initial",
        source_start_quote=quote,
    )


def _story_project(tmp_path: Path) -> tuple[Path, PipelineState, StoryBible]:
    project_dir = tmp_path / "test_project"
    project_dir.mkdir()
    state = _make_state()
    save_state(state, project_dir)
    bible = StoryBible(
        title="The Door",
        author="A. Writer",
        total_scenes=2,
        characters=[],
        locations=[],
        sequences=[],
        scenes=[
            _anchor_scene("scene_001", "The door", "The door opened."),
            _anchor_scene("scene_002", "Silence", "Nothing moved."),
        ],
    )
    write_story_bible(project_dir, bible)
    produce_source_document(
        TargetArtifacts(project_dir),
        "The door opened. A light burned. Nothing moved.",
        bible,
    )
    return project_dir, state, bible


def _client(
    tmp_path: Path,
    project_dir: Path,
    state: PipelineState,
    *,
    raise_server_exceptions: bool = True,
) -> TestClient:
    app = create_app(tmp_path)
    app.dependency_overrides[get_project] = lambda: (project_dir, Config(), state)
    app.dependency_overrides[get_current_user] = lambda: "test-user"
    client = TestClient(app, raise_server_exceptions=raise_server_exceptions)
    client.event_hooks["request"].append(
        lambda request: request.headers.setdefault("Idempotency-Key", str(uuid4()))
    )
    return client


def test_invalid_persisted_adaptation_is_a_concise_conflict(tmp_path: Path):
    project_dir, state, _bible = _story_project(tmp_path)
    adaptation_path = TargetArtifacts(project_dir).adaptation_path
    adaptation_path.parent.mkdir(parents=True)
    adaptation_path.write_text('{"revision": 1, "content_sha256": "' + "a" * 64 + '"}')
    client = _client(
        tmp_path,
        project_dir,
        state,
        raise_server_exceptions=False,
    )

    response = client.get("/api/projects/test_project/parts/part_0001/adaptation")

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "Stored book adaptation is incompatible with the current pipeline. "
        "Rerun Adapt to rebuild it."
    )


def test_invalid_persisted_story_bible_is_a_concise_conflict(tmp_path: Path):
    project_dir, state, bible = _story_project(tmp_path)
    stored = bible.model_dump(mode="json")
    stored["characters"] = [{**_blank_anchor_hero(), "id": "../hero"}]
    (project_dir / "story_bible.json").write_text(json.dumps(stored))
    client = _client(
        tmp_path,
        project_dir,
        state,
        raise_server_exceptions=False,
    )

    for route in ("story", "story-bible"):
        response = client.get(f"/api/projects/test_project/{route}")

        assert response.status_code == 409
        assert response.json()["detail"] == (
            "Stored story bible is incompatible with the current pipeline. "
            "Rerun Extract to rebuild it."
        )


def _write_draft_brief(project_dir: Path) -> None:
    TargetArtifacts(project_dir).write_brief(
        propose_brief(
            {
                "story_promises": ["The witness never recovers."],
                "themes": ["Knowledge has a cost."],
                "point_of_view": "First person.",
                "narrator_treatment": "Captions carry the testimony.",
                "tone": "Cosmic dread.",
                "essential_events": ["The door opens."],
                "character_turns": ["The witness stops looking."],
                "desired_emphasis": ["Hold the aftermath."],
                "transformation_level": "faithful",
                "target_page_min": 24,
                "target_page_max": 32,
            }
        )
    )


def test_stage_validation_is_readable_after_a_blocking_stage(tmp_path: Path):
    project_dir, state, _bible = _story_project(tmp_path)
    client = _client(tmp_path, project_dir, state)
    TargetArtifacts(project_dir).write_validation(
        StageValidation(
            owner_stage="plan",
            attempts=2,
            invariant_failures=[
                InvariantFailure(
                    id="plan_failure_target_page_range",
                    owner_stage="plan",
                    code="target_page_range_conflict",
                    message="Required content cannot fit safely.",
                    evidence=["Recommend a minimum of 44 pages."],
                )
            ],
            recommendations=["Recommend a minimum of 44 pages."],
        )
    )

    response = client.get("/api/projects/test_project/parts/part_0001/validation/plan")

    assert response.status_code == 200
    assert response.json()["recommendations"] == ["Recommend a minimum of 44 pages."]
    assert client.get("/api/projects/test_project/parts/part_0001/validation/draw").status_code == 404


def test_cast_approval_does_not_start_adapt_with_a_draft_brief(
    tmp_path: Path,
    monkeypatch,
):
    project_dir, state, _bible = _story_project(tmp_path)
    _write_draft_brief(project_dir)
    state.stages["cast"].status = StageStatus.AWAITING_REVIEW
    started: list[str] = []

    async def record_started_stage(stage, *_args, **_kwargs):
        started.append(stage)

    monkeypatch.setattr(pipeline_operations, "_run_stage_with_credits", record_started_stage)
    client = _client(tmp_path, project_dir, state)

    response = client.post("/api/projects/test_project/parts/part_0001/approve/cast")

    assert response.status_code == 409
    assert response.json()["detail"] == "Adapt requires an approved adaptation brief"
    assert state.stages["cast"].status == StageStatus.AWAITING_REVIEW
    assert started == []


def test_run_adapt_rejects_a_draft_brief_before_enqueuing(
    tmp_path: Path,
    monkeypatch,
):
    project_dir, state, _bible = _story_project(tmp_path)
    _write_draft_brief(project_dir)
    state.stages["cast"].status = StageStatus.COMPLETE
    started: list[str] = []

    async def record_started_stage(stage, *_args, **_kwargs):
        started.append(stage)

    monkeypatch.setattr(pipeline_operations, "_run_stage_with_credits", record_started_stage)
    monkeypatch.setattr(styles, "is_style_selected", lambda *_args: True)
    monkeypatch.setattr(
        pipeline,
        "estimate_stage_credit_reservation",
        lambda *_args: 0,
    )
    monkeypatch.setattr(pipeline, "get_db", lambda: object())
    monkeypatch.setattr(
        pipeline, "assert_sufficient_credits", lambda *_args, **_kwargs: None
    )
    client = _client(tmp_path, project_dir, state)

    response = client.post("/api/projects/test_project/parts/part_0001/run?stage=adapt")

    assert response.status_code == 409
    assert response.json()["detail"] == "Adapt requires an approved adaptation brief"
    assert state.stages["adapt"].status == StageStatus.PENDING
    assert started == []


def test_status_reopens_story_review_when_draft_brief_has_stale_adapt_failure(
    tmp_path: Path,
    monkeypatch,
):
    project_dir, state, _bible = _story_project(tmp_path)
    _write_draft_brief(project_dir)
    state.stages["brief"] = StageState(
        status=StageStatus.AWAITING_REVIEW,
    )
    state.stages["style"] = StageState(status=StageStatus.COMPLETE)
    state.stages["cast"] = StageState(status=StageStatus.COMPLETE)
    state.stages["adapt"] = StageState(
        status=StageStatus.FAILED,
        error="Adapt requires an approved adaptation brief",
    )
    save_state(state, project_dir)

    db = MagicMock()
    db.table.return_value.select.return_value.eq.return_value.eq.return_value.execute.return_value.data = []
    monkeypatch.setattr(projects, "get_db", lambda: db)
    client = _client(tmp_path, project_dir, state)

    response = client.get("/api/projects/test_project/status")

    assert response.status_code == 200
    assert response.json()["stages"]["brief"]["status"] == "awaiting_review"
    assert response.json()["stages"]["brief"]["approved"] is None
    assert response.json()["stages"]["style"]["status"] == "complete"
    assert response.json()["stages"]["cast"]["status"] == "complete"
    assert response.json()["stages"]["adapt"]["status"] == "pending"


def test_brief_reapproval_resumes_adapt_when_cast_is_already_complete(
    tmp_path: Path,
    monkeypatch,
):
    project_dir, state, _bible = _story_project(tmp_path)
    _write_draft_brief(project_dir)
    state.stages["brief"] = StageState(status=StageStatus.AWAITING_REVIEW)
    state.stages["style"] = StageState(status=StageStatus.COMPLETE)
    state.stages["cast"] = StageState(status=StageStatus.COMPLETE)
    started: list[str] = []

    async def record_started_stage(stage, *_args, **_kwargs):
        started.append(stage)

    monkeypatch.setattr(pipeline_operations, "_run_stage_with_credits", record_started_stage)
    client = _client(tmp_path, project_dir, state)

    response = client.post("/api/projects/test_project/parts/part_0001/approve/brief")

    assert response.status_code == 200
    assert response.json()["auto_started"] == "adapt"
    assert state.stages["brief"].status == StageStatus.COMPLETE
    assert TargetArtifacts(project_dir).read_brief().status == "approved"
    assert started == []  # The accepted command runs only after durable dispatch.
    queued = list(client.app.state.generation_jobs.values())
    assert len(queued) == 1
    assert queued[0].status == "queued" and queued[0].command.stage == "adapt"


def test_brief_stage_repairs_an_invalid_inference_with_one_retry(
    tmp_path: Path,
    caplog,
    monkeypatch,
):
    """Anything normalization cannot fix gets the errors fed back, once."""

    import asyncio

    from novel_to_comic.clients import structured_call
    from novel_to_comic.stages import s2_brief
    from novel_to_comic.stage_runtime import StageRuntime
    from novel_to_comic.usage import ApiResult, UsageRecord

    project_dir, state, bible = _story_project(tmp_path)
    monkeypatch.setenv("CANARY_ENV", "dev")
    monkeypatch.setenv("CANARY_LOCAL_DIAGNOSTICS", "1")
    complete = {
        "story_promises": ["The witness never recovers."],
        "themes": ["Knowledge has a cost."],
        "point_of_view": "First person.",
        "narrator_treatment": "Captions carry the testimony.",
        "tone": "Cosmic dread.",
        "essential_events": ["The door opens."],
        "character_turns": ["The witness stops looking."],
        "desired_emphasis": "Hold the aftermath.",
        "transformation_level": "Faithful, adapted to comics.",
        "target_page_min": 24,
        "target_page_max": 32,
    }
    # Structured model output sometimes expands each character turn into an
    # object even though the persisted contract requires plain strings.
    responses = [
        {
            **complete,
            "character_turns": [
                {"character": "Witness", "turn": "He stops looking."},
                {"character": "Friend", "turn": "She believes him."},
                {"character": "Inspector", "turn": "He closes the case."},
            ],
        },
        complete,
    ]
    prompts: list[str] = []

    async def fake_generate_json(**kwargs):
        assert kwargs['json_schema']['properties']['character_turns']['items']['type'] == 'string'
        assert {'revision', 'status', 'content_sha256'}.isdisjoint(kwargs['json_schema']['properties'])
        prompts.append(kwargs["user_content"])
        return ApiResult(
            value=responses[len(prompts) - 1],
            usage=UsageRecord(
                provider="test",
                model="gemini-3.8-flash",
                operation="text",
                input_tokens=100,
                output_tokens=50,
            ),
        )

    original = structured_call.generate_json
    structured_call.generate_json = fake_generate_json
    try:
        brief = asyncio.run(
            s2_brief.run(
                Config(),
                project_dir,
                StageRuntime("brief", state, project_dir),
            )
        )
    finally:
        structured_call.generate_json = original

    assert len(prompts) == 2
    assert "VALIDATION ERRORS" in prompts[1]
    assert "character_turns" in prompts[1]
    assert brief.status == "draft"
    assert brief.transformation_level == "faithful"
    assert brief.desired_emphasis == ("Hold the aftermath.",)
    assert TargetArtifacts(project_dir).read_brief() == brief
    assert len(state.stages["brief"].usage_log) == 2
    warning = next(
        record.message
        for record in caplog.records
        if record.levelname == "WARNING"
        and record.message.startswith("Adaptation brief inference")
    )
    assert warning == (
        "Adaptation brief inference attempt 1/3 rejected; retrying: "
        "character_turns[0, 1, 2]: Input should be a valid string"
    )
    assert "pydantic.dev" not in warning
    records = [json.loads(line) for line in
               (project_dir / ".canary" / "diagnostics.jsonl").read_text().splitlines()]
    rejection = next(r for r in records if r["event"] == "structured_response_rejected")
    assert rejection["stage"] == "brief"
    assert rejection["message"] == "character_turns[0, 1, 2]: Input should be a valid string"


def test_cast_reapproval_does_not_restart_completed_adapt_and_plan(tmp_path, monkeypatch):
    from novel_to_comic.briefing import approve_brief
    from unittest.mock import AsyncMock
    project_dir, state, _bible = _story_project(tmp_path)
    _write_draft_brief(project_dir)
    target = TargetArtifacts(project_dir)
    brief = target.read_brief()
    target.write_brief(approve_brief(brief, expected_revision=brief.revision))
    state.stages["cast"] = StageState(status=StageStatus.AWAITING_REVIEW)
    state.stages["adapt"] = StageState(status=StageStatus.COMPLETE)
    state.stages["plan"] = StageState(status=StageStatus.COMPLETE)
    start = AsyncMock()
    monkeypatch.setattr(pipeline_operations, "_run_stage_with_credits", start)
    response = _client(tmp_path, project_dir, state).post("/api/projects/test_project/parts/part_0001/approve/cast")
    assert response.status_code == 200
    assert "auto_started" not in response.json()
    start.assert_not_awaited()
    assert state.stages["adapt"].status == state.stages["plan"].status == StageStatus.COMPLETE


def _blank_anchor_hero() -> dict:
    return {
        "id": "hero", "name": "Hero", "visual_anchor": " ", "age_range": "adult",
        "gender": "unknown", "distinguishing_features": [], "default_outfit": "shirt",
        "first_appearance_scene": "scene_001",
    }


def test_cast_approval_rejects_a_blank_visual_anchor_before_adapt(tmp_path: Path):
    project_dir, state, bible = _story_project(tmp_path)
    write_story_bible(project_dir, bible.model_copy(update={"characters": [Character.model_validate(_blank_anchor_hero())]}))
    state.stages["cast"].status = StageStatus.AWAITING_REVIEW
    client = _client(tmp_path, project_dir, state)

    response = client.post("/api/projects/test_project/approve/cast")

    assert response.status_code == 409
    assert response.json()["detail"] == {
        "code": "cast_approval_rejected",
        "message": "These Story Bible entries have no visual anchor: Hero (hero). "
        "Add the missing descriptions in the Cast station or the Story Bible.",
    }
    assert state.stages["cast"].status == StageStatus.AWAITING_REVIEW


def test_a_missing_visual_anchor_is_filled_without_resetting_any_stage(tmp_path: Path):
    project_dir, state, bible = _story_project(tmp_path)
    write_story_bible(project_dir, bible.model_copy(update={"characters": [Character.model_validate(_blank_anchor_hero())]}))
    state.stages["cast"].status = StageStatus.COMPLETE
    state.stages["adapt"].status = StageStatus.COMPLETE
    save_state(state, project_dir)
    client = _client(tmp_path, project_dir, state)

    response = client.post("/api/projects/test_project/story-bible/visual-anchor", json={
        "entity_id": "hero", "visual_anchor": "  tall, grey coat, scar over left eye ",
    })

    assert response.status_code == 200
    assert response.json()["missing_visual_anchors"] == []
    # The revision advances so an open Story Bible editor reloads first.
    assert response.json()["revision"] == bible.revision + 1
    assert read_story_bible(project_dir).characters[0].visual_anchor == "tall, grey coat, scar over left eye"
    assert state.stages["cast"].status == state.stages["adapt"].status == StageStatus.COMPLETE


def test_an_existing_visual_anchor_is_never_overwritten(tmp_path: Path):
    project_dir, state, bible = _story_project(tmp_path)
    hero = Character.model_validate({**_blank_anchor_hero(), "visual_anchor": "tall, grey coat"})
    write_story_bible(project_dir, bible.model_copy(update={"characters": [hero]}))
    client = _client(tmp_path, project_dir, state)

    response = client.post("/api/projects/test_project/story-bible/visual-anchor", json={
        "entity_id": "hero", "visual_anchor": "short, red coat",
    })

    assert response.status_code == 409
    assert read_story_bible(project_dir).characters[0].visual_anchor == "tall, grey coat"


def _continued_cast_run(tmp_path, monkeypatch, blocker):
    """Run Cast as "Continue" does, with stage bodies replaced by status changes."""
    import asyncio

    from novel_to_comic.briefing import approve_brief
    from novel_to_comic.stages import s3_cast

    project_dir, state, _bible = _story_project(tmp_path)
    _write_draft_brief(project_dir)
    target = TargetArtifacts(project_dir)
    brief = target.read_brief()
    target.write_brief(approve_brief(brief, expected_revision=brief.revision))
    for name in ("brief", "style"):
        state.stages[name] = StageState(status=StageStatus.COMPLETE)
    state.stages["cast"] = StageState(status=StageStatus.AWAITING_REVIEW)
    save_state(state, project_dir)
    ran: list[str] = []

    async def fake_credited_stage(*, stage, state, project_dir, **_kwargs):
        ran.append(stage)
        state.stages[stage].status = StageStatus.AWAITING_REVIEW if stage == "cast" else StageStatus.COMPLETE
        save_state(state, project_dir)

    monkeypatch.setattr(pipeline_operations, "run_credited_stage", fake_credited_stage)
    monkeypatch.setattr(s3_cast, "cast_approval_blocker", lambda *_args: blocker)
    asyncio.run(pipeline_operations._run_stage_with_credits(
        "cast", Config(), project_dir, state, asyncio.Queue(), "user", "test_project",
        approve_part=str(project_dir)))
    return state, ran


def test_continue_after_a_clean_cast_recheck_approves_cast_and_starts_adapt(tmp_path, monkeypatch):
    """Regression: corrections left a "re-check" step the author had to finish by
    hand; Continue now carries a passing re-check through to Adapt and Plan."""
    state, ran = _continued_cast_run(tmp_path, monkeypatch, blocker=None)
    assert ran == ["cast", "adapt", "plan"]
    assert state.stages["cast"].status == StageStatus.COMPLETE


def test_continue_leaves_cast_for_review_when_the_recheck_finds_something(tmp_path, monkeypatch):
    state, ran = _continued_cast_run(tmp_path, monkeypatch, blocker="Two characters look alike.")
    assert ran == ["cast"]
    assert state.stages["cast"].status == StageStatus.AWAITING_REVIEW


def test_then_approve_is_only_for_cast(tmp_path, monkeypatch):
    project_dir, state, _bible = _story_project(tmp_path)
    monkeypatch.setattr(styles, "is_style_selected", lambda *_args: True)
    response = _client(tmp_path, project_dir, state).post(
        "/api/projects/test_project/parts/part_0001/run?stage=cast&rerun=true&then_approve=true")
    assert response.status_code == 400
    assert "Cast run only" in response.json()["detail"]


import pytest  # noqa: E402


@pytest.mark.parametrize("sponsored", [True, False])
def test_a_free_extract_carries_its_sponsor_to_the_brief_it_chains(tmp_path, monkeypatch, sponsored):
    """An account without credits must not fail at the Brief its free Extract starts."""
    import asyncio

    from novel_to_comic.server import cold_open_jobs

    project_dir, state, _bible = _story_project(tmp_path)
    for name in ("extract", "brief"):
        state.stages[name] = StageState(status=StageStatus.PENDING)
    save_state(state, project_dir)
    ran: list[tuple[str, str | None]] = []

    async def fake_credited_stage(*, stage, state, project_dir, sponsor, **_kwargs):
        ran.append((stage, sponsor))
        state.stages[stage].status = StageStatus.COMPLETE
        save_state(state, project_dir)

    monkeypatch.setattr(pipeline_operations, "run_credited_stage", fake_credited_stage)
    monkeypatch.setattr(pipeline_operations, "_reset_missing_auto_chain_artifact", lambda *a: None)
    # Only the Extract itself is ever judged; Brief inherits or pays.
    monkeypatch.setattr(cold_open_jobs, "free_opening_sponsor",
                        lambda part, state, project, stage, **kw: "cold_open" if sponsored and stage == "extract" else None)
    asyncio.run(pipeline_operations._run_stage_with_credits(
        "extract", Config(), project_dir, state, asyncio.Queue(), "user", "test_project"))
    assert ran == [("extract", "cold_open" if sponsored else None), ("brief", "cold_open" if sponsored else None)]
    # A Brief the author starts themselves is never sponsored by a stale hint.
    ran.clear()
    state.stages["brief"] = StageState(status=StageStatus.PENDING)
    asyncio.run(pipeline_operations._run_stage_with_credits(
        "brief", Config(), project_dir, state, asyncio.Queue(), "user", "test_project", rerun=True,
        chain_sponsor="cold_open"))
    assert ran[0] == ("brief", None)
