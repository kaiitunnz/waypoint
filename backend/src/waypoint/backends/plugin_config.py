"""Per-plugin configuration parsed from ``waypoint.yaml``.

Two layers, both keyed on plugin id:

- :class:`PluginConfig` — global per-plugin config from
  ``Settings.plugin_configs`` (default model, default effort, plus
  plugin-specific fields like Claude's curated model catalogue).
- :class:`PluginLaunchTargetConfig` — per-target per-plugin config
  from ``SshLaunchTargetConfig.plugin_configs`` (remote binary path,
  plus plugin-specific fields like Codex's ``--config`` overrides).

Each plugin declares its own subclass for both layers via
``BackendPlugin.config_schema`` and ``BackendPlugin.launch_target_schema``;
the registry-aware validators on ``Settings`` and
``SshLaunchTargetConfig`` populate the typed instances eagerly so YAML
errors surface at startup rather than first runtime access.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from waypoint.launch_env import LaunchEnv

TranscriptPolicy = Literal[
    "require_existing", "symlink_shared", "copy_thread_on_switch"
]


class AccountProfileConfig(BaseModel):
    """A named account/config-dir profile for a coding-agent backend.

    Resolves to the backend's config-dir env var (``CLAUDE_CONFIG_DIR`` /
    ``CODEX_HOME``) plus the transcript-availability policy used when a running
    session is switched onto this profile. Only backends that own a config-dir
    env var accept these (``claude_code``/``codex``); the base config models
    stay ``extra="forbid"`` so other backends reject an ``account_profiles``
    block at parse time. Path fields keep ``~`` verbatim and are expanded only
    where consumed, so parsing stays filesystem-free.
    """

    model_config = ConfigDict(extra="forbid")

    label: str
    config_dir: str
    transcript_policy: TranscriptPolicy = "require_existing"
    shared_transcript_dir: str | None = None
    expected_account_key: str | None = None
    # The ``usage_providers`` id new sessions on this profile start on as their
    # rate-limit source, while the provider reports exactly one account.
    usage_provider: str | None = None

    @model_validator(mode="after")
    def _require_shared_dir_for_symlink(self) -> "AccountProfileConfig":
        if (
            self.transcript_policy == "symlink_shared"
            and not self.shared_transcript_dir
        ):
            raise ValueError(
                "transcript_policy 'symlink_shared' requires 'shared_transcript_dir'"
            )
        return self


def account_profiles_of(config: BaseModel) -> dict[str, AccountProfileConfig]:
    """The account profiles of a global or launch-target plugin config."""
    # ``account_profiles`` lives only on the agent config subclasses; the
    # getattr default covers configs that don't host it.
    return dict(getattr(config, "account_profiles", {}))


class PluginConfig(BaseModel):
    """Base class for per-plugin global config blocks.

    Carries fields the runtime consumes uniformly across plugins
    (``default_model_id`` / ``default_effort``, ``local_bin``); plugin-specific
    fields (e.g. Claude's static model catalogue) live on the subclass.
    """

    model_config = ConfigDict(extra="forbid")

    default_model_id: str | None = None
    default_effort: str | None = None
    # Path or PATH-resolvable name of the plugin's CLI binary on the
    # local host. ``None`` means "fall back to the plugin's
    # ``capabilities.cli_binary``" so a default install Just Works.
    # The SSH-target counterpart is ``PluginLaunchTargetConfig.remote_bin``.
    local_bin: str | None = None
    # Additional CLI arguments to pass to the agent binary when launched locally.
    cli_args: list[str] = Field(default_factory=list)
    # Environment variables added to local agent launches. Per-launch values
    # from the UI/API override these defaults.
    env: LaunchEnv = Field(default_factory=dict)


class PluginLaunchTargetConfig(BaseModel):
    """Base class for per-target per-plugin config blocks.

    Carries fields every plugin's per-target config can use uniformly
    (``remote_bin`` — the binary path on this SSH target). Plugin
    subclasses extend this with their own fields; Codex adds
    ``config_overrides`` for the ``--config K=V`` flag, for example.
    """

    model_config = ConfigDict(extra="forbid")

    # Path or PATH-resolvable name of the plugin's CLI binary on the
    # remote host. ``None`` means "fall back to the plugin's
    # ``capabilities.cli_binary``" so a default install Just Works.
    remote_bin: str | None = None
    # Additional CLI arguments to pass to the agent binary on this specific target.
    cli_args: list[str] = Field(default_factory=list)
    # Environment variables added to agent launches on this SSH target. These
    # override global plugin env defaults; per-launch values override both.
    env: LaunchEnv = Field(default_factory=dict)
