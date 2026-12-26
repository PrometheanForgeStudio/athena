"""Host-wide settings that only admins change (docs/design/security.md).
…
"""

import logging
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, model_validator

from athena.crypto import SecretBox

if TYPE_CHECKING:
    from athena.settings_file import SettingsFile

log = logging.getLogger(__name__)


_RETIRED = ("athena_path", "tunnel_proxy_port", "tunnel_paths", "caddyfile_custom")
"""Path routing's settings, up to 0.1.0-rc.12: it moved to the `caddy` section (#461)."""


class SystemSettings(BaseModel):
    terminal_enabled: bool = True
    """The web terminal (host shell and container shells). Admins can turn it off."""

    update_check: bool = True
    """Look for a newer Athena release once a day (a plain request to GitHub, nothing
    about this host is sent). The UI shows a notice when one is out."""

    tunnel_enabled: bool = False
    """Master toggle for tunnel feature."""

    tunnel_provider: str | None = None
    """Active tunnel provider: 'cloudflare' | 'tailscale' | 'ngrok'."""

    tunnel_config: dict = {}
    """Provider-specific configuration. Secret keys (see `is_secret`) are stored encrypted
    and never returned; on save, an empty or missing secret keeps the stored value and
    `null` clears it."""

    tunnel_auto_start: bool = True
    """Auto-start tunnel on boot when enabled."""

    tunnel_ports: dict[str, int] = {}
    """Public hostname -> local port to expose via the tunnel. An empty hostname
    means the provider's default/ephemeral address. Defaults to exposing Athena's
    own port (80) when empty and the tunnel is enabled."""

    tunnel_secrets_set: list[str] = []
    """Which secret keys of `tunnel_config` have a stored value. Read only: ignored on save."""

    @model_validator(mode="before")
    @classmethod
    def _drop_retired(cls, data: Any) -> Any:
        """A file that still has them must not stop Athena from starting."""
        if not isinstance(data, dict):
            return data
        if retired := [k for k in _RETIRED if data.get(k)]:
            log.warning("Ignoring settings Athena no longer has: %s", ", ".join(retired))
        return {k: v for k, v in data.items() if k not in _RETIRED}


def load(config: "SettingsFile") -> SystemSettings:
    """A copy of the system settings this run uses (athena.json, read at startup)."""
    return config.section("system")


def save(config: "SettingsFile", settings: SystemSettings) -> None:
    """Store the system settings, keeping the file's other sections as they are on disk."""
    config.save("system", settings)


ENCRYPTED = "enc:"
"""Prefix of an encrypted secret in `tunnel_config`. Values without it are plain text
written by an older server."""

_SECRET_SUFFIXES = ("token", "secret", "password", "key")
PUBLISH_KEYS = ("publish_domain", "publish_base", "access_emails", "tunnel_ids")
PUBLISH_KEYS += ("publish_all", "publish_all_open", "publish_excluded", "publish_emails_pending")
"""Written by `/api/publish` only, so saving the tunnel form can't undo them."""


def is_secret(key: str) -> bool:
    """Whether a `tunnel_config` key holds a secret (`api_token`, `auth_token`, ...)."""
    return key.lower().endswith(_SECRET_SUFFIXES)


def public(settings: SystemSettings) -> SystemSettings:
    """The settings as the API returns them: secrets dropped, the stored ones listed."""
    config = settings.tunnel_config
    return settings.model_copy(
        update={
            "tunnel_config": {k: v for k, v in config.items() if not is_secret(k)},
            "tunnel_secrets_set": sorted(k for k, v in config.items() if is_secret(k) and v),
        }
    )


def merge_tunnel_config(
    stored: dict[str, Any], incoming: dict[str, Any], box: SecretBox
) -> dict[str, Any]:
    """The config to store: plain keys from `incoming`, secrets encrypted.

    A secret that's missing or empty in `incoming` keeps its stored value (the UI never
    gets it back to send), `null` clears it. Stored plain-text secrets get encrypted.
    """
    merged = {k: v for k, v in incoming.items() if not is_secret(k) and k not in PUBLISH_KEYS}
    merged.update({k: stored[k] for k in PUBLISH_KEYS if k in stored})
    for key in {k for k in (*stored, *incoming) if is_secret(k)}:
        if key in incoming and incoming[key] is None:
            continue
        new = incoming.get(key)
        if isinstance(new, str) and new:
            merged[key] = ENCRYPTED + box.encrypt(new)
            continue
        old = stored.get(key)
        if isinstance(old, str) and old:
            merged[key] = old if old.startswith(ENCRYPTED) else ENCRYPTED + box.encrypt(old)
    return merged


def provider_config(settings: SystemSettings, box: SecretBox) -> dict[str, Any]:
    """The tunnel config with secrets decrypted, for the tunnel provider only.

    Raises `athena.crypto.SecretError` if a secret can't be decrypted.
    """
    config = dict(settings.tunnel_config)
    for key, value in config.items():
        if is_secret(key) and isinstance(value, str) and value.startswith(ENCRYPTED):
            config[key] = box.decrypt(value.removeprefix(ENCRYPTED))
    return config
