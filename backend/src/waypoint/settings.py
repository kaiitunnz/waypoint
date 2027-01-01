import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from waypoint.backends.plugin_config import PluginConfig, account_profiles_of
from waypoint.backends.registry import get_registry
from waypoint.launch_targets import SshLaunchTargetConfig
from waypoint.schemas import BackendId, SessionTransportId
from waypoint.workspace_preview import DEFAULT_WORKSPACE_DENYLIST

if TYPE_CHECKING:
    from waypoint.notifications.contracts import IntentKind

BACKEND_ROOT = Path(__file__).resolve().parents[2]

DEFAULT_CONFIG_PATH = BACKEND_ROOT / "waypoint.yaml"

DEFAULT_CORS_ORIGINS: tuple[str, ...] = ()
DNS_LABEL_PATTERN = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
TAILSCALE_DNS_NAME_PATTERN = rf"(?:{DNS_LABEL_PATTERN}\.)+(?:ts\.net|tailscale\.net)"

DEFAULT_CORS_ORIGIN_REGEX = (
    r"^https?://(localhost|127\.0\.0\.1|"
    r"100\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
    r"\[fd7a:115c:a1e0(:[0-9a-fA-F]{0,4}){0,7}\]|"
    rf"{DNS_LABEL_PATTERN}|{TAILSCALE_DNS_NAME_PATTERN})(:\d+)?$"
)


def default_data_dir() -> Path:
    return Path.home() / ".waypoint" / "backend-data"


def parse_cors_origins(raw: str | None) -> list[str]:
    if raw is None:
        return list(DEFAULT_CORS_ORIGINS)
    return [item.strip() for item in raw.split(",") if item.strip()]


def parse_cors_origin_regex(raw: str | None) -> str | None:
    if raw is None:
        return DEFAULT_CORS_ORIGIN_REGEX
    return raw or None


def parse_config_path(raw: str | None) -> Path | None:
    if not raw:
        return None
    return Path(os.path.expandvars(raw)).expanduser()


def _default_backend_id() -> str:
    """Pick a default backend at validation time.

    Prefers ``codex`` when registered (the historical default),
    falling back to the first registered non-fallback plugin so a
    custom registry without Codex still validates without an explicit
    ``default_backend`` override. The fallback wrapper plugin (today:
    tmux) is the last resort — it should never be a user's default.
    """
    registry = get_registry()
    if registry.has_backend("codex"):
        return "codex"
    for plugin in registry.all():
        if not plugin.capabilities.is_fallback_for_managed_launch:
            return plugin.id
    plugins = registry.all()
    return plugins[0].id if plugins else "tmux"


class AssistantConfig(BaseModel):
    """Configuration for the personal-assistant singleton session.

    The assistant is a long-lived session of an ordinary coding backend
    (chosen by ``backend``, falling back to ``default_backend``) that the
    runtime creates and keeps alive on its own. ``model`` / ``effort`` /
    ``permission_mode`` / ``transport`` seed the initial thread; the user can
    override them live from the assistant UI, so these are defaults, not a
    lockdown.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    # ``None`` resolves to the top-level ``default_backend`` at bootstrap.
    backend: BackendId | None = None
    # Named account/config profile for the first assistant thread. A live
    # assistant remains the source of truth across redeploys.
    account_profile_id: str | None = None
    model: str | None = None
    effort: str | None = None
    # Transport the agent is driven over. ``None`` lets the agent pick its
    # default (Emulated for Claude Code); must be one of the agent's supported
    # transports, validated when the thread launches.
    transport: SessionTransportId | None = None
    # Permission mode passed through to the backend. ``None`` lets the
    # backend pick its default (which usually prompts for approvals — set an
    # autonomous mode here for an unattended assistant).
    permission_mode: str | None = None


class TelemetryNLConfig(BaseModel):
    """Opt-in NL-insight summarizer config (CONTRACT-NL.md §1).

    Off by default: enabling it sends telemetry aggregates + redacted
    drill-down samples (never raw prompts/outputs/args/paths) to the
    configured coding agent so it can generate a prose digest. ``managed``
    mode drives the agent through ``runtime.run_oneshot`` — a throwaway
    managed session launched the normal way, which is why ``claude_tty`` is
    the default transport (it threads config-dir/account-profile correctly,
    unlike a raw ``claude -p`` subprocess). ``headless`` allows that raw
    one-shot subprocess mode for setups where a full session is overkill; it
    is never the default.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    backend: BackendId = "claude_code"
    transport: SessionTransportId = "claude_tty"
    model: str | None = None
    account_profile: str | None = None
    mode: Literal["managed", "headless"] = "managed"
    # Weekly by default; how long a stored digest must age before the
    # maintenance loop generates a fresh one.
    interval_hours: int = 168
    # Optional session preset (id or name) resolved via ``PresetManager`` at
    # launch time, exactly like ``sessions start --preset``. When set, the
    # preset's backend/transport/model/permission_mode/account_profile
    # override the individual fields above wherever the preset defines them;
    # the fields above remain the fallback for whatever the preset leaves
    # unset (or when no preset is configured at all).
    preset: str | None = None


_ENV_VAR_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class TelegramChannelConfig(BaseModel):
    """A Telegram delivery target. The bot token is never a YAML literal — it
    is named by ``bot_token_env`` and read from the environment at startup."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: Literal["telegram"] = "telegram"
    enabled: bool = True
    bot_token_env: str
    # Strings so private and negative group/channel ids keep their exact form.
    chat_ids: list[str] = Field(default_factory=list)

    @field_validator("bot_token_env")
    @classmethod
    def _validate_bot_token_env(cls, value: str) -> str:
        if not _ENV_VAR_NAME_PATTERN.match(value):
            raise ValueError("bot_token_env must be a valid environment variable name")
        return value


# Channel-config dispatch registry. Adding WhatsApp/Slack later registers a
# ``WhatsAppChannelConfig`` here and widens the ``channels`` annotation — the
# notification producers do not change.
_CHANNEL_CONFIG_TYPES: dict[str, type[BaseModel]] = {
    "telegram": TelegramChannelConfig,
}


class NotificationSignalSettings(BaseModel):
    """Per-signal delivery switches. All default true, so an ``enabled``
    configuration that omits the block keeps delivering every signal kind."""

    model_config = ConfigDict(extra="forbid")

    inbox: bool = True
    plan: bool = True
    permission: bool = True
    question: bool = True


class NotificationSettings(BaseModel):
    """Opt-in notification center. Disabled by default: with ``enabled`` false
    no outbox rows are written and no external content is transmitted."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    # Operator-controlled origin the deep links are built from. Required when
    # enabled; carries no token — opening a link uses the normal Waypoint auth.
    public_base_url: str | None = None
    preview_chars: int = Field(default=900, ge=1)
    title_chars: int = Field(default=160, ge=1)
    worker_concurrency: int = Field(default=4, ge=1)
    max_attempts: int = Field(default=8, ge=1)
    http_timeout_seconds: float = Field(default=10.0, gt=0)
    # Sent/failed delivery rows older than this are purged by the worker.
    retention_days: int = Field(default=30, ge=1)
    # Per-signal delivery switches; omitting the block keeps all signals on.
    signals: NotificationSignalSettings = Field(
        default_factory=NotificationSignalSettings
    )
    channels: list[TelegramChannelConfig] = Field(default_factory=list)

    @field_validator("channels", mode="before")
    @classmethod
    def _dispatch_channels(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        dispatched: list[Any] = []
        for raw in value:
            if isinstance(raw, BaseModel):
                dispatched.append(raw)
                continue
            if not isinstance(raw, dict):
                raise ValueError("each notification channel must be a mapping")
            channel_type = raw.get("type", "telegram")
            schema = _CHANNEL_CONFIG_TYPES.get(channel_type)
            if schema is None:
                raise ValueError(f"unknown notification channel type: {channel_type!r}")
            dispatched.append(schema.model_validate(raw))
        return dispatched

    @model_validator(mode="after")
    def _validate_enabled(self) -> "NotificationSettings":
        if self.enabled:
            if not self.public_base_url:
                raise ValueError(
                    "notifications.public_base_url is required when notifications "
                    "are enabled"
                )
            self.public_base_url = _normalize_public_base_url(self.public_base_url)
        enabled_ids = [c.id for c in self.channels if c.enabled]
        if len(enabled_ids) != len(set(enabled_ids)):
            raise ValueError("notification channel ids must be unique")
        return self

    def enabled_channels(self) -> list[TelegramChannelConfig]:
        return [c for c in self.channels if c.enabled]

    def allows_intent(self, intent_kind: "IntentKind") -> bool:
        """Whether the per-signal switch for this intent kind permits delivery."""
        signals = self.signals
        by_kind: dict[str, bool] = {
            "inbox": signals.inbox,
            "plan_approval": signals.plan,
            "approval": signals.permission,
            "question": signals.question,
        }
        return by_kind[intent_kind]


def _normalize_public_base_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"}:
        raise ValueError("notifications.public_base_url must be an http(s) URL")
    if not parts.netloc:
        raise ValueError("notifications.public_base_url must include a host")
    if parts.query or parts.fragment or "@" in parts.netloc:
        raise ValueError(
            "notifications.public_base_url must not contain query, fragment, or "
            "userinfo"
        )
    return f"{parts.scheme}://{parts.netloc}{parts.path.rstrip('/')}"


class _UsageProviderConfigBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    enabled: bool = True
    token_env: str
    refresh_interval_seconds: int = Field(default=300, ge=60, le=3600)

    @field_validator("id")
    @classmethod
    def _validate_id(cls, value: str) -> str:
        if not value or value.strip() != value or " " in value:
            raise ValueError(
                "usage provider id must be non-empty and contain no spaces"
            )
        return value

    @field_validator("token_env")
    @classmethod
    def _validate_token_env(cls, value: str) -> str:
        if not _ENV_VAR_NAME_PATTERN.match(value):
            raise ValueError(
                "usage provider token_env must be a valid environment variable name"
            )
        return value


class LumidUsageProviderConfig(_UsageProviderConfigBase):
    """A configured Lumid usage provider. The PAT(s) are never a YAML literal —
    the environment variable named by ``token_env`` holds a comma-separated list
    read from the captured environment at refresh time."""

    type: Literal["lumid"] = "lumid"
    label: str = "Lumid"


class OpenCodeGoUsageProviderConfig(_UsageProviderConfigBase):
    """A configured OpenCode Go subscription. The API key is never a YAML literal
    — the environment variable named by ``token_env`` holds one key."""

    type: Literal["opencode_go"] = "opencode_go"
    label: str = "OpenCode Go"


UsageProviderConfig = LumidUsageProviderConfig | OpenCodeGoUsageProviderConfig

# Usage-provider config dispatch registry. A provider type registers its config
# model here; the runtime, dashboard, and telemetry paths do not change.
_USAGE_PROVIDER_CONFIG_TYPES: dict[str, type[BaseModel]] = {
    "lumid": LumidUsageProviderConfig,
    "opencode_go": OpenCodeGoUsageProviderConfig,
}


class Settings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8787
    password: str = "change-me"
    config_path: Path | None = None
    default_backend: BackendId = Field(default_factory=_default_backend_id)
    default_cwd: str = "~/"
    data_dir: Path = Field(default_factory=default_data_dir)
    # The folder a session's git worktree is made in, as
    # ``<folder>/<repo>-<branch with dashes>``; unset makes it beside the repository.
    # Override with ``WAYPOINT_WORKTREE_DIR``.
    worktree_dir: Path | None = None
    sessions_dir_name: str = "sessions"
    attachments_dir_name: str = "attachments"
    # Hard ceiling on a single uploaded attachment. Defaults to 25 MiB;
    # override with ``WAYPOINT_MAX_UPLOAD_BYTES``.
    max_upload_bytes: int = 25 * 1024 * 1024
    # Most text an attachment-preview response carries when the request names no
    # ``max_bytes`` (a request may name up to 200 KB). Bounded absolutely, not only
    # by ``max_upload_bytes``, so a transcript card cannot become a multi-megabyte
    # JSON transfer. Override with ``WAYPOINT_ATTACHMENT_PREVIEW_MAX_BYTES``.
    attachment_preview_max_bytes: int = Field(default=64 * 1024, ge=1, le=1024 * 1024)
    # Largest captured text kept in the event itself, which every client
    # receives whether or not the card is expanded. Larger output becomes an
    # attachment read back on demand. Override with
    # ``WAYPOINT_INLINE_CAPTURE_MAX_BYTES``.
    inline_capture_max_bytes: int = Field(default=4 * 1024, ge=1)
    # Capture task-notification output as pinned session attachments: the
    # agent's ``output-file`` report and any notification body too large to
    # keep inline. Off means such reports are not retained. Override with
    # ``WAYPOINT_TASK_OUTPUT_CAPTURE_ENABLED``.
    task_output_capture_enabled: bool = True
    # Eager uploads that are never sent (e.g. attached then the page closed
    # before send) are reaped once their blob is older than this, unless a sent
    # message references them. Defaults to 24h; override with
    # ``WAYPOINT_ATTACHMENT_ORPHAN_TTL_SECONDS``.
    attachment_orphan_ttl_seconds: int = 60 * 60 * 24
    workspace_preview_enabled: bool = True
    workspace_max_file_bytes: int = 200_000
    workspace_denylist: list[str] = Field(
        default_factory=lambda: list(DEFAULT_WORKSPACE_DENYLIST)
    )
    workspace_follow_symlinks: bool = False
    workspace_git_enabled: bool = True
    database_name: str = "waypoint.db"
    token_ttl_seconds: int = 60 * 60 * 24 * 30
    stream_poll_interval: float = 1.0
    # Bound on restoring a session without a terminal pane, on launching such an
    # assistant, and on waiting for the assistant to stop.
    # Env: ``WAYPOINT_SESSION_RESTORE_TIMEOUT_SECONDS``.
    session_restore_timeout_seconds: float = Field(default=90.0, gt=0)
    # tmux pane liveness/pid refresh runs on this slower cadence than the
    # raw-output ingest above: describe_target spawns a tmux subprocess per
    # poll per session, so refreshing every ingest tick is wasteful. The
    # cost is up to this much latency detecting a pane that died on its own
    # (explicit terminate/delete are unaffected).
    state_poll_interval: float = 3.0
    tail_snapshot_lines: int = 200
    cors_origins: list[str] = Field(default_factory=lambda: list(DEFAULT_CORS_ORIGINS))
    cors_allow_origin_regex: str | None = DEFAULT_CORS_ORIGIN_REGEX
    ssh_targets: list[SshLaunchTargetConfig] = Field(default_factory=list)
    # Per-plugin configuration blocks keyed by plugin id. Each raw YAML
    # block is dispatched at validation time to the plugin's
    # ``config_schema`` so subclass fields (e.g. claude's curated model
    # catalogue) survive ``extra="forbid"``. Missing entries fall back
    # to the schema's defaults so plugin-specific YAML stays optional.
    plugin_configs: dict[BackendId, PluginConfig] = Field(default_factory=dict)
    # Default page size for `/api/sessions/{id}/events` measured in *logical
    # chat messages* (agent_output deltas with the same item_id collapse
    # into one, tool_call+tool_result pairs share an item_id, everything
    # else counts individually). Sized so that an initial chat-view paint
    # stays cheap on large transcripts and each "Load older" click reliably
    # surfaces N visible bubbles regardless of how many raw events the
    # backend emitted per message.
    chat_page_messages: int = Field(default=20, ge=1, le=200)
    # When True, each session gets a per-session events.jsonl written
    # alongside the SQLite events table. Disabled by default because the
    # JSONL is a write-only audit/debug artifact (~290 MB in production) and
    # SQLite is the source of truth. Override with WAYPOINT_WRITE_STRUCTURED_LOG.
    write_structured_log: bool = False
    # Personal-assistant singleton. ``None`` (the default) means no
    # assistant is created. A present block is enabled unless it sets
    # ``enabled: false``.
    assistant: AssistantConfig | None = None
    # Usage telemetry (session lifecycle/turn/tool/context/limit facts +
    # daily rollups) backing the Telemetry dashboard. Opt-in: off unless the
    # operator sets it (master switch for collection and dashboard access).
    telemetry_enabled: bool = False
    # One-time historical import of pre-enable session/ledger history. Separate
    # opt-in so enabling live collection does not retroactively derive facts
    # from activity that predates the decision. Only runs when the master
    # switch is also on; the ``backfill_done`` marker keeps it one-shot.
    telemetry_backfill: bool = False
    telemetry_retention_days: int = 90
    telemetry_rollup_retention_months: int = 13
    # Context-window occupancy percent thresholds (low, elevated, critical)
    # that drive the dashboard's context-pressure alerts/insight gates.
    telemetry_context_thresholds: tuple[int, int, int] = (70, 90, 100)
    # FR-9: limit-snapshot facts always persist a pseudonymous ``account_key``;
    # the human-readable ``account_label`` is only ever returned by the API
    # when this is explicitly turned on (an opt-in local-labels carve-out).
    telemetry_local_labels: bool = False
    # Opt-in host filesystem free-space signal for the volume holding the data
    # directory (instance-health snapshot). Off by default; when on, reports
    # free/total space for that volume only (never host-wide or per-mount).
    telemetry_instance_fs_signals: bool = False
    # Opt-in NL-insight summarizer (CONTRACT-NL.md §1). Off by default.
    telemetry_nl: TelemetryNLConfig = Field(default_factory=TelemetryNLConfig)
    # Opt-in notification center (inbox + session-interaction push to Telegram
    # and future channels). Off by default; see docs/telegram-notifications.md.
    notifications: NotificationSettings = Field(default_factory=NotificationSettings)
    # Session-independent usage providers (Lumid, OpenCode Go). Empty by default:
    # with no enabled provider nothing is fetched and no provider cards appear.
    # See docs/usage-providers.md.
    usage_providers: list[UsageProviderConfig] = Field(default_factory=list)

    @field_validator("usage_providers", mode="before")
    @classmethod
    def _dispatch_usage_providers(cls, value: Any) -> Any:
        if not isinstance(value, list):
            return value
        dispatched: list[Any] = []
        for raw in value:
            if isinstance(raw, BaseModel):
                dispatched.append(raw)
                continue
            if not isinstance(raw, dict):
                raise ValueError("each usage provider must be a mapping")
            provider_type = raw.get("type", "lumid")
            schema = _USAGE_PROVIDER_CONFIG_TYPES.get(provider_type)
            if schema is None:
                raise ValueError(f"unknown usage provider type: {provider_type!r}")
            dispatched.append(schema.model_validate(raw))
        return dispatched

    @model_validator(mode="after")
    def _validate_usage_provider_ids(self) -> "Settings":
        enabled_ids = [p.id for p in self.usage_providers if p.enabled]
        if len(enabled_ids) != len(set(enabled_ids)):
            raise ValueError("usage provider ids must be unique")
        return self

    @model_validator(mode="after")
    def _validate_profile_usage_providers(self) -> "Settings":
        known = {provider.id for provider in self.usage_providers}
        scopes = [("", self.plugin_configs.items())] + [
            (f" on launch target {target.id!r}", target.plugin_configs.items())
            for target in self.ssh_targets
        ]
        for where, configs in scopes:
            for backend, config in configs:
                for profile_id, profile in account_profiles_of(config).items():
                    if (
                        provider_id := profile.usage_provider
                    ) is not None and provider_id not in known:
                        raise ValueError(
                            f"{backend} account profile {profile_id!r}{where} names "
                            f"usage provider {provider_id!r}, which is not "
                            "configured under usage_providers"
                        )
        return self

    @field_validator("worktree_dir", mode="before")
    @classmethod
    def _expand_worktree_dir(cls, value: Any) -> Any:
        if not value:
            return None
        folder = Path(value).expanduser()
        # git and the server would resolve a relative path against different
        # folders.
        if not folder.is_absolute():
            raise ValueError("worktree_dir must be an absolute path")
        return folder

    @field_validator("plugin_configs", mode="before")
    @classmethod
    def _dispatch_plugin_configs(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        registry = get_registry()
        dispatched: dict[str, PluginConfig] = {}
        for plugin_id, raw in value.items():
            if not isinstance(plugin_id, str) or not registry.has_backend(plugin_id):
                raise ValueError(f"unknown backend: {plugin_id!r}")
            schema = registry.get(plugin_id).config_schema
            dispatched[plugin_id] = (
                raw if isinstance(raw, schema) else schema.model_validate(raw or {})
            )
        return dispatched

    @model_validator(mode="after")
    def _validate_attachment_preview_limit(self) -> "Settings":
        if self.attachment_preview_max_bytes <= self.max_upload_bytes:
            return self
        if "attachment_preview_max_bytes" in self.model_fields_set:
            raise ValueError(
                "attachment_preview_max_bytes must not exceed max_upload_bytes"
            )
        # Only ``max_upload_bytes`` was lowered, past a preview ceiling the
        # operator never set. Clamp rather than refuse to start on a default.
        self.attachment_preview_max_bytes = self.max_upload_bytes
        return self

    @model_validator(mode="after")
    def _validate_inline_capture_limit(self) -> "Settings":
        if self.inline_capture_max_bytes <= self.attachment_preview_max_bytes:
            return self
        if "inline_capture_max_bytes" in self.model_fields_set:
            raise ValueError(
                "inline_capture_max_bytes must not exceed attachment_preview_max_bytes"
            )
        self.inline_capture_max_bytes = self.attachment_preview_max_bytes
        return self

    @model_validator(mode="after")
    def _require_master_switch_for_nl(self) -> "Settings":
        if self.telemetry_nl.enabled and not self.telemetry_enabled:
            raise ValueError("telemetry_nl.enabled requires telemetry_enabled: true")
        return self

    @property
    def database_path(self) -> Path:
        return self.data_dir / self.database_name

    @property
    def scheduler_hold_request_path(self) -> Path:
        """The request file: present at start, it holds the scheduler and is deleted."""
        return self.data_dir / "hold-scheduler-on-next-start"

    @property
    def sessions_dir(self) -> Path:
        return self.data_dir / self.sessions_dir_name

    @property
    def attachments_dir(self) -> Path:
        return self.data_dir / self.attachments_dir_name

    def plugin_config(self, plugin_id: str) -> PluginConfig:
        """Return the validated config for ``plugin_id``.

        Falls back to a default-constructed instance of the plugin's
        ``config_schema`` when the user hasn't supplied a block in
        ``waypoint.yaml``.
        """
        cfg = self.plugin_configs.get(plugin_id)
        if cfg is not None:
            return cfg
        return get_registry().get(plugin_id).config_schema()

    def enabled_usage_providers(self) -> list[UsageProviderConfig]:
        return [p for p in self.usage_providers if p.enabled]

    def notification_token_envs(self) -> list[str]:
        """Every configured channel's ``bot_token_env``, disabled ones included."""
        return list(dict.fromkeys(c.bot_token_env for c in self.notifications.channels))

    def usage_provider_token_envs(self) -> list[str]:
        """Every configured entry's ``token_env`` name, disabled entries included."""
        return list(dict.fromkeys(entry.token_env for entry in self.usage_providers))

    def assistant_backend(self) -> str | None:
        """Effective backend id for the assistant, or ``None`` when disabled.

        Falls back to ``default_backend`` when the assistant block omits an
        explicit ``backend``.
        """
        if self.assistant is None or not self.assistant.enabled:
            return None
        return self.assistant.backend or self.default_backend

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.attachments_dir.mkdir(parents=True, exist_ok=True)


def load_settings(config_path_override: Path | None = None) -> Settings:
    explicit = config_path_override or parse_config_path(
        os.environ.get("WAYPOINT_CONFIG_PATH")
    )
    if explicit is not None:
        config_path: Path | None = explicit
        require_exists = True
    else:
        config_path = DEFAULT_CONFIG_PATH
        require_exists = False
    payload = _load_config_payload(config_path, require_exists=require_exists)
    expanded = config_path.expanduser() if config_path is not None else None
    payload["config_path"] = (
        expanded if expanded is not None and expanded.exists() else None
    )
    payload.update(_env_overrides(payload))
    payload = _normalize_payload(payload)
    return Settings.model_validate(payload)


def _load_config_payload(
    config_path: Path | None, require_exists: bool = True
) -> dict[str, Any]:
    if config_path is None:
        return {}
    expanded = config_path.expanduser()
    if not expanded.exists():
        if require_exists:
            raise FileNotFoundError(f"waypoint config file not found: {expanded}")
        return {}
    data = yaml.safe_load(expanded.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError("waypoint config file must contain a top-level mapping")
    return dict(data)


def _env_overrides(payload: dict[str, Any]) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    if "WAYPOINT_HOST" in os.environ:
        overrides["host"] = os.environ["WAYPOINT_HOST"]
    if "WAYPOINT_PORT" in os.environ:
        overrides["port"] = int(os.environ["WAYPOINT_PORT"])
    if "WAYPOINT_PASSWORD" in os.environ:
        overrides["password"] = os.environ["WAYPOINT_PASSWORD"]
    if "WAYPOINT_DATA_DIR" in os.environ:
        overrides["data_dir"] = Path(
            os.path.expandvars(os.environ["WAYPOINT_DATA_DIR"])
        ).expanduser()
    if "WAYPOINT_WORKTREE_DIR" in os.environ:
        overrides["worktree_dir"] = os.path.expandvars(
            os.environ["WAYPOINT_WORKTREE_DIR"]
        )
    if "WAYPOINT_MAX_UPLOAD_BYTES" in os.environ:
        overrides["max_upload_bytes"] = int(os.environ["WAYPOINT_MAX_UPLOAD_BYTES"])
    if "WAYPOINT_ATTACHMENT_PREVIEW_MAX_BYTES" in os.environ:
        overrides["attachment_preview_max_bytes"] = int(
            os.environ["WAYPOINT_ATTACHMENT_PREVIEW_MAX_BYTES"]
        )
    if "WAYPOINT_INLINE_CAPTURE_MAX_BYTES" in os.environ:
        overrides["inline_capture_max_bytes"] = int(
            os.environ["WAYPOINT_INLINE_CAPTURE_MAX_BYTES"]
        )
    if "WAYPOINT_TASK_OUTPUT_CAPTURE_ENABLED" in os.environ:
        overrides["task_output_capture_enabled"] = os.environ[
            "WAYPOINT_TASK_OUTPUT_CAPTURE_ENABLED"
        ].lower() not in {"0", "false", "no", ""}
    if "WAYPOINT_ATTACHMENT_ORPHAN_TTL_SECONDS" in os.environ:
        overrides["attachment_orphan_ttl_seconds"] = int(
            os.environ["WAYPOINT_ATTACHMENT_ORPHAN_TTL_SECONDS"]
        )
    if "WAYPOINT_SESSION_RESTORE_TIMEOUT_SECONDS" in os.environ:
        overrides["session_restore_timeout_seconds"] = float(
            os.environ["WAYPOINT_SESSION_RESTORE_TIMEOUT_SECONDS"]
        )
    if "WAYPOINT_WORKSPACE_PREVIEW_ENABLED" in os.environ:
        overrides["workspace_preview_enabled"] = os.environ[
            "WAYPOINT_WORKSPACE_PREVIEW_ENABLED"
        ].lower() not in {"0", "false", "no", ""}
    if "WAYPOINT_WORKSPACE_MAX_FILE_BYTES" in os.environ:
        overrides["workspace_max_file_bytes"] = int(
            os.environ["WAYPOINT_WORKSPACE_MAX_FILE_BYTES"]
        )
    if "WAYPOINT_WORKSPACE_DENYLIST" in os.environ:
        overrides["workspace_denylist"] = [
            item.strip()
            for item in os.environ["WAYPOINT_WORKSPACE_DENYLIST"].split(",")
            if item.strip()
        ]
    if "WAYPOINT_WORKSPACE_FOLLOW_SYMLINKS" in os.environ:
        overrides["workspace_follow_symlinks"] = os.environ[
            "WAYPOINT_WORKSPACE_FOLLOW_SYMLINKS"
        ].lower() not in {"0", "false", "no", ""}
    if "WAYPOINT_WORKSPACE_GIT_ENABLED" in os.environ:
        overrides["workspace_git_enabled"] = os.environ[
            "WAYPOINT_WORKSPACE_GIT_ENABLED"
        ].lower() not in {"0", "false", "no", ""}
    if "WAYPOINT_CORS_ORIGINS" in os.environ:
        overrides["cors_origins"] = parse_cors_origins(
            os.environ["WAYPOINT_CORS_ORIGINS"]
        )
    if "WAYPOINT_CORS_ORIGIN_REGEX" in os.environ:
        overrides["cors_allow_origin_regex"] = parse_cors_origin_regex(
            os.environ["WAYPOINT_CORS_ORIGIN_REGEX"]
        )
    if "WAYPOINT_WRITE_STRUCTURED_LOG" in os.environ:
        overrides["write_structured_log"] = os.environ[
            "WAYPOINT_WRITE_STRUCTURED_LOG"
        ].lower() not in {"0", "false", "no", ""}
    if "WAYPOINT_TELEMETRY_ENABLED" in os.environ:
        overrides["telemetry_enabled"] = os.environ[
            "WAYPOINT_TELEMETRY_ENABLED"
        ].lower() not in {"0", "false", "no", ""}
    if "WAYPOINT_TELEMETRY_BACKFILL" in os.environ:
        overrides["telemetry_backfill"] = os.environ[
            "WAYPOINT_TELEMETRY_BACKFILL"
        ].lower() not in {"0", "false", "no", ""}
    if "WAYPOINT_TELEMETRY_RETENTION_DAYS" in os.environ:
        overrides["telemetry_retention_days"] = int(
            os.environ["WAYPOINT_TELEMETRY_RETENTION_DAYS"]
        )
    if "WAYPOINT_TELEMETRY_ROLLUP_RETENTION_MONTHS" in os.environ:
        overrides["telemetry_rollup_retention_months"] = int(
            os.environ["WAYPOINT_TELEMETRY_ROLLUP_RETENTION_MONTHS"]
        )
    if "WAYPOINT_TELEMETRY_CONTEXT_THRESHOLDS" in os.environ:
        parts = os.environ["WAYPOINT_TELEMETRY_CONTEXT_THRESHOLDS"].split(",")
        if len(parts) != 3:
            raise ValueError(
                "WAYPOINT_TELEMETRY_CONTEXT_THRESHOLDS must have 3 comma-separated values"
            )
        overrides["telemetry_context_thresholds"] = tuple(
            int(part.strip()) for part in parts
        )
    if "WAYPOINT_TELEMETRY_LOCAL_LABELS" in os.environ:
        overrides["telemetry_local_labels"] = os.environ[
            "WAYPOINT_TELEMETRY_LOCAL_LABELS"
        ].lower() not in {"0", "false", "no", ""}
    if "WAYPOINT_TELEMETRY_INSTANCE_FS_SIGNALS" in os.environ:
        overrides["telemetry_instance_fs_signals"] = os.environ[
            "WAYPOINT_TELEMETRY_INSTANCE_FS_SIGNALS"
        ].lower() not in {"0", "false", "no", ""}
    telemetry_nl_overrides = _telemetry_nl_env_overrides(payload.get("telemetry_nl"))
    if telemetry_nl_overrides is not None:
        overrides["telemetry_nl"] = telemetry_nl_overrides
    return overrides


def _telemetry_nl_env_overrides(existing: Any) -> dict[str, Any] | None:
    """Env overrides for the ``telemetry_nl`` block, deep-merged over any
    YAML-configured values (a flat ``payload.update`` would otherwise drop
    every YAML field the env doesn't happen to override)."""
    nl: dict[str, Any] = dict(existing) if isinstance(existing, dict) else {}
    changed = False
    if "WAYPOINT_TELEMETRY_NL_ENABLED" in os.environ:
        nl["enabled"] = os.environ["WAYPOINT_TELEMETRY_NL_ENABLED"].lower() not in {
            "0",
            "false",
            "no",
            "",
        }
        changed = True
    if "WAYPOINT_TELEMETRY_NL_BACKEND" in os.environ:
        nl["backend"] = os.environ["WAYPOINT_TELEMETRY_NL_BACKEND"]
        changed = True
    if "WAYPOINT_TELEMETRY_NL_TRANSPORT" in os.environ:
        nl["transport"] = os.environ["WAYPOINT_TELEMETRY_NL_TRANSPORT"]
        changed = True
    if "WAYPOINT_TELEMETRY_NL_MODEL" in os.environ:
        nl["model"] = os.environ["WAYPOINT_TELEMETRY_NL_MODEL"]
        changed = True
    if "WAYPOINT_TELEMETRY_NL_ACCOUNT_PROFILE" in os.environ:
        nl["account_profile"] = os.environ["WAYPOINT_TELEMETRY_NL_ACCOUNT_PROFILE"]
        changed = True
    if "WAYPOINT_TELEMETRY_NL_MODE" in os.environ:
        nl["mode"] = os.environ["WAYPOINT_TELEMETRY_NL_MODE"]
        changed = True
    if "WAYPOINT_TELEMETRY_NL_INTERVAL_HOURS" in os.environ:
        nl["interval_hours"] = int(os.environ["WAYPOINT_TELEMETRY_NL_INTERVAL_HOURS"])
        changed = True
    if "WAYPOINT_TELEMETRY_NL_PRESET" in os.environ:
        nl["preset"] = os.environ["WAYPOINT_TELEMETRY_NL_PRESET"]
        changed = True
    return nl if changed else None


def _normalize_payload(payload: dict[str, Any]) -> dict[str, Any]:
    normalized = dict(payload)
    if "config_path" in normalized and normalized["config_path"] is not None:
        normalized["config_path"] = Path(normalized["config_path"]).expanduser()
    if "data_dir" in normalized and normalized["data_dir"] is not None:
        normalized["data_dir"] = Path(normalized["data_dir"]).expanduser()
    if "cors_origins" in normalized and normalized["cors_origins"] is None:
        normalized["cors_origins"] = list(DEFAULT_CORS_ORIGINS)
    if (
        "cors_allow_origin_regex" in normalized
        and normalized["cors_allow_origin_regex"] is None
    ):
        normalized["cors_allow_origin_regex"] = None
    return normalized
