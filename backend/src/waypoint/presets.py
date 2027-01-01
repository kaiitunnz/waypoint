"""Session presets: reusable launch defaults resolved at request boundaries.

Presets are Waypoint-level launch defaults, not backend-native templates. They
are resolved into the existing launch-request shape before the runtime's own
validation, so backend plugins, transports, the runtime, and the scheduler's
``_fire`` path stay entirely preset-agnostic.

Two concerns live here:

* :class:`PresetManager` — CRUD orchestration over storage, id generation, and
  the single-default invariant.
* :func:`resolve_session_create_request` / :func:`resolve_schedule_create_request`
  — the boundary merge: overlay a preset, and the variables inherited from a
  session, under the explicit request fields and re-validate into a strict
  request.
"""

import secrets
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime

from fastapi import HTTPException, status
from pydantic import ValidationError

from waypoint.schemas import (
    USAGE_SELECTION_FIELDS,
    ScheduleCreateRequest,
    ScheduleLaunchRequest,
    SessionCreateRequest,
    SessionLaunchRequest,
    SessionPresetCreateRequest,
    SessionPresetRecord,
    SessionPresetSpec,
    SessionPresetSpecSummary,
    SessionPresetSummary,
    SessionPresetUpdateRequest,
)
from waypoint.storage import Storage

# Spec fields grouped by merge rule. A field is overlaid from the preset only
# when the request omitted it (not in ``model_fields_set``) and the preset value
# is *meaningful*: non-``None`` for scalars, non-empty for lists/maps. Gating on
# emptiness (not mere presence) is load-bearing: a persisted preset always
# deserializes with empty containers present, and blindly overlaying an empty
# ``launch_env`` would mark it as explicitly set and suppress the backend's
# default launch env.
_SCALAR_FIELDS = (
    "backend",
    "launch_mode",
    "transport",
    "permission_mode",
    "model",
    "effort",
    "account_profile_id",
)
_LIST_FIELDS = ("args", "config_overrides")
_MAP_FIELDS = ("launch_env", "tags")

# Request-only control fields that must never flow into the resolved launch.
_CONTROL_FIELDS = ("preset_id", "use_default_preset", "inherit_launch_env")


def redact_preset(record: SessionPresetRecord) -> SessionPresetSummary:
    """Public, secret-free view of a preset: env values dropped, keys kept."""
    spec = record.spec
    summary_spec = SessionPresetSpecSummary(
        backend=spec.backend,
        launch_mode=spec.launch_mode,
        transport=spec.transport,
        args=list(spec.args),
        config_overrides=list(spec.config_overrides),
        launch_env_keys=sorted(spec.launch_env.keys()),
        permission_mode=spec.permission_mode,
        model=spec.model,
        effort=spec.effort,
        tags=dict(spec.tags),
        account_profile_id=spec.account_profile_id,
        usage_limit_source=spec.usage_limit_source,
        usage_provider_id=spec.usage_provider_id,
        usage_provider_account_key=spec.usage_provider_account_key,
    )
    return SessionPresetSummary(
        id=record.id,
        name=record.name,
        description=record.description,
        spec=summary_spec,
        is_default=record.is_default,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


class PresetManager:
    """CRUD orchestration for session presets, owning the default invariant."""

    def __init__(self, storage: Storage) -> None:
        self._storage = storage

    @staticmethod
    def _new_id() -> str:
        return f"preset-{secrets.token_hex(4)}"

    @staticmethod
    def _reject_reserved_name(name: str | None) -> None:
        # "default" is a route segment on /api/session-presets/{id}; a preset by
        # that name would be unreachable by name for GET/PATCH/DELETE.
        if name is not None and name.strip().lower() == "default":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="'default' is a reserved preset name",
            )

    def resolve_ref(self, ref: str) -> SessionPresetRecord | None:
        """Look a preset up by id, falling back to its (unique) name."""
        return self._storage.get_session_preset(
            ref
        ) or self._storage.get_session_preset_by_name(ref)

    def require_ref(self, ref: str) -> SessionPresetRecord:
        record = self.resolve_ref(ref)
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"unknown preset: {ref!r}",
            )
        return record

    def list(self) -> list[SessionPresetRecord]:
        return self._storage.list_session_presets()

    def default(self) -> SessionPresetRecord | None:
        return self._storage.get_default_session_preset()

    def create(self, request: SessionPresetCreateRequest) -> SessionPresetRecord:
        self._reject_reserved_name(request.name)
        now = datetime.now(UTC)
        record = SessionPresetRecord(
            id=self._new_id(),
            name=request.name,
            description=request.description,
            spec=request.spec,
            is_default=False,
            created_at=now,
            updated_at=now,
        )
        try:
            self._storage.create_session_preset(record)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"a preset named {request.name!r} already exists",
            ) from exc
        if request.is_default:
            self._storage.set_default_session_preset(record.id)
            record = self.require_ref(record.id)
        return record

    def update(
        self, ref: str, request: SessionPresetUpdateRequest
    ) -> SessionPresetRecord:
        existing = self.require_ref(ref)
        fields: dict[str, object] = {}
        given = request.model_fields_set
        if "name" in given and request.name is not None:
            self._reject_reserved_name(request.name)
            fields["name"] = request.name
        if "description" in given:
            fields["description"] = request.description
        if "spec" in given and request.spec is not None:
            fields["spec"] = _merge_spec(existing.spec, request.spec)
        if fields:
            try:
                existing = self._storage.update_session_preset(existing.id, **fields)
            except sqlite3.IntegrityError as exc:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"a preset named {request.name!r} already exists",
                ) from exc
        if "is_default" in given and request.is_default is not None:
            if request.is_default:
                self._storage.set_default_session_preset(existing.id)
            elif existing.is_default:
                self._storage.set_default_session_preset(None)
            existing = self.require_ref(existing.id)
        return existing

    def delete(self, ref: str) -> bool:
        record = self.resolve_ref(ref)
        if record is None:
            return False
        # Removing the row also clears the default when it was the default; the
        # partial unique index simply has no ``is_default = 1`` row afterwards.
        return self._storage.delete_session_preset(record.id)

    def set_default(self, ref: str | None) -> SessionPresetRecord | None:
        if ref is None:
            self._storage.set_default_session_preset(None)
            return None
        record = self.require_ref(ref)
        self._storage.set_default_session_preset(record.id)
        return self.require_ref(record.id)


def _merge_spec(
    existing: SessionPresetSpec, incoming: SessionPresetSpec
) -> SessionPresetSpec:
    """Overlay only the fields the client explicitly sent, preserving the rest."""
    data = existing.model_dump()
    for name in incoming.model_fields_set:
        data[name] = getattr(incoming, name)
    return SessionPresetSpec.model_validate(data)


def _select_preset(
    storage: Storage, preset_id: str | None, use_default: bool
) -> SessionPresetRecord | None:
    if preset_id is not None:
        record = storage.get_session_preset(
            preset_id
        ) or storage.get_session_preset_by_name(preset_id)
        if record is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"unknown preset: {preset_id!r}",
            )
        return record
    if use_default:
        return storage.get_default_session_preset()
    return None


def _merge(
    request: object,
    preset: SessionPresetRecord | None,
    inherited_env: Mapping[str, str] | None,
) -> dict[str, object]:
    """Explicit request fields, then the preset's, then inherited launch variables."""
    req_fields = type(request).model_fields  # type: ignore[attr-defined]
    explicit = request.model_fields_set  # type: ignore[attr-defined]
    merged: dict[str, object] = {
        name: getattr(request, name)
        for name in req_fields
        if name in explicit and name not in _CONTROL_FIELDS
    }
    if preset is not None:
        _overlay_preset(merged, req_fields, explicit, preset.spec)
    if inherited_env:
        # An inheriting request has an explicit ``launch_env``: the agent's default environment
        # is not added.
        own = merged.get("launch_env")
        merged["launch_env"] = {
            **inherited_env,
            **(own if isinstance(own, dict) else {}),
        }
    return merged


def _overlay_preset(
    merged: dict[str, object],
    req_fields: Mapping[str, object],
    explicit: set[str],
    spec: SessionPresetSpec,
) -> None:
    for name in _SCALAR_FIELDS:
        if name in req_fields and name not in explicit:
            value = getattr(spec, name)
            if value is not None:
                merged[name] = value
    for name in _LIST_FIELDS:
        if name in req_fields and name not in explicit:
            value = getattr(spec, name)
            if value:
                merged[name] = list(value)
    for name in _MAP_FIELDS:
        if name in req_fields and name not in explicit:
            value = getattr(spec, name)
            if value:
                merged[name] = dict(value)
    # The usage selection is a coupled triple: overlaying the provider fields
    # alone could pair an explicit "plugin" source with a preset's provider.
    # A preset's "plugin" source is not carried: the launch forms also save it
    # where no source was chosen, so carrying it would block spawner inheritance
    # and the profile default.
    if (
        "usage_limit_source" in req_fields
        and "usage_limit_source" not in explicit
        and spec.usage_limit_source == "usage_provider"
    ):
        merged.update({name: getattr(spec, name) for name in USAGE_SELECTION_FIELDS})


def _validation_detail(exc: ValidationError, preset: SessionPresetRecord | None) -> str:
    prefix = (
        f"invalid launch after applying preset {preset.name!r}: "
        if preset is not None
        else "invalid launch: "
    )
    return prefix + "; ".join(
        f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors()
    )


def resolve_session_create_request(
    storage: Storage,
    request: SessionLaunchRequest,
    inherited_env: Mapping[str, str] | None = None,
) -> tuple[SessionCreateRequest, SessionPresetRecord | None]:
    """Apply the request's preset, keeping explicit fields, and validate the
    result. A request asking for a worktree takes its repository as its folder
    and names no ``cwd`` or ``worktree_path``."""
    preset = _select_preset(storage, request.preset_id, request.use_default_preset)
    merged = _merge(request, preset, inherited_env)
    if request.worktree is not None:
        # The worktree is where the session runs, so a request names no other folder.
        if request.cwd is not None or request.worktree_path is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="a request with a worktree takes no cwd or worktree_path",
            )
        merged["cwd"] = request.worktree.repo
    try:
        resolved = SessionCreateRequest.model_validate(merged)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_validation_detail(exc, preset),
        ) from exc
    return resolved, preset


def resolve_schedule_create_request(
    storage: Storage,
    request: ScheduleLaunchRequest,
    inherited_env: Mapping[str, str] | None = None,
) -> tuple[ScheduleCreateRequest, SessionPresetRecord | None]:
    preset = _select_preset(storage, request.preset_id, request.use_default_preset)
    merged = _merge(request, preset, inherited_env)
    try:
        resolved = ScheduleCreateRequest.model_validate(merged)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=_validation_detail(exc, preset),
        ) from exc
    return resolved, preset
