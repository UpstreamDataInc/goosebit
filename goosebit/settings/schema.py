import json
import logging
import os
import re
from contextlib import suppress
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Literal
from urllib.parse import urlsplit

from joserfc.jwk import OctKey
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    SettingsError,
    YamlConfigSettingsSource,
)

from .const import CURRENT_DIR, GOOSEBIT_ROOT_DIR, LOGGING_DEFAULT


class DeviceAuthMode(StrEnum):
    SETUP = "setup"  # setup mode, any devices polling with an auth token that don't have one will save it
    STRICT = "strict"  # all devices must have keys, and all keys must be set up with the API
    EXTERNAL = "external"  # all devices must have keys, keys must be validated by external auth service
    LAX = "lax"  # devices may or may not use keys, but device with keys set must poll with them


class ExternalAuthMode(StrEnum):
    BEARER = "bearer"  # validate token with external service using Bearer token
    JSON = "json"  # validate token with external service using JSON payload


class DeviceAuthSettings(BaseModel):
    enable: bool = False
    mode: DeviceAuthMode = DeviceAuthMode.STRICT
    external_url: str | None = None
    external_mode: ExternalAuthMode = ExternalAuthMode.JSON
    external_json_key: str = "token"
    # Create devices on their first poll (lax and external mode). If disabled, devices have to be created via the
    # API first; polls with unknown device ids are rejected. Setup mode always registers devices.
    allow_unknown_devices: bool = True

    @model_validator(mode="after")
    def validate_external_mode_config(self) -> "DeviceAuthSettings":
        if self.mode == DeviceAuthMode.EXTERNAL:
            if self.external_url is None:
                raise ValueError("External URL is required when using external authentication mode")
            if self.external_mode == ExternalAuthMode.JSON and not self.external_json_key:
                raise ValueError("External JSON key is required when using JSON mode")
        return self


class PrometheusSettings(BaseModel):
    enable: bool = False
    # Also serve the metrics without authentication on this port, for a scraper on a private network.
    port: int | None = None


class MetricsSettings(BaseModel):
    prometheus: PrometheusSettings = PrometheusSettings()


class StorageType(StrEnum):
    FILESYSTEM = "filesystem"
    S3 = "s3"


class S3StorageSettings(BaseModel):
    bucket: str
    region: str = "us-east-1"
    endpoint_url: str | None = None
    access_key_id: str | None = None
    secret_access_key: str | None = None


class StorageSettings(BaseModel):
    backend: StorageType = StorageType.FILESYSTEM
    s3: S3StorageSettings | None = None


class RemoteSoftwareSettings(BaseModel):
    # Allow creating software from http(s) URLs. Disable if software is only uploaded as files.
    enabled: bool = True
    # Allow URLs resolving to loopback, private or other non-global addresses. Link-local addresses,
    # which include cloud metadata endpoints, are always rejected.
    allow_private_networks: bool = True
    # If not empty, only URLs with one of these host names are accepted
    allowed_hosts: list[str] = Field(default_factory=list)


class SSLSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    certfile: Path
    keyfile: Path


def https_url(value: str) -> str:
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username is not None or "#" in value:
        raise ValueError("Expected an absolute HTTPS URL without credentials or a fragment")
    return value


GOOGLE_OIDC_ISSUER = "https://accounts.google.com"


class GoogleSSOSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_domain: str | None = None

    @field_validator("workspace_domain")
    @classmethod
    def validate_workspace_domain(cls, value: str | None) -> str | None:
        if value is None:
            return None
        label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
        domain = value.strip().lower()
        if len(domain) > 253 or not re.fullmatch(rf"{label}(?:\.{label})+", domain):
            raise ValueError("Expected a Google Workspace domain such as example.com")
        return domain


class SSOSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issuer: str
    client_id: str = Field(min_length=1)
    client_secret: SecretStr | None = None
    client_auth_method: Literal["client_secret_basic", "client_secret_post", "none"] = "client_secret_basic"
    redirect_uri: str
    google: GoogleSSOSettings = Field(default_factory=GoogleSSOSettings)
    signing_algorithm: Literal["RS256", "RS384", "RS512", "PS256", "ES256", "ES384", "ES512"] = "RS256"
    scopes: list[str] = Field(default_factory=lambda: ["openid", "profile", "email"])
    default_permissions: list[str] = Field(default_factory=list)
    # ID token claim listing the user's roles. A dotted path such as realm_access.roles reads a nested claim.
    roles_claim: str = Field(default="roles", min_length=1)
    # If set, every sign-in replaces the user's permissions with those of their roles.
    role_permissions: dict[str, list[str]] = Field(default_factory=dict)
    link_accounts_by_email: bool = False
    # Explicit mapping from OIDC subjects to existing gooseBit usernames.
    account_links: dict[str, str] = Field(default_factory=dict)
    bootstrap_admin_subject: str | None = Field(default=None, min_length=1)

    @property
    def provider_id(self) -> str:
        return sha256(json.dumps([self.issuer, self.client_id]).encode()).hexdigest()

    def identity_for_subject(self, subject: str) -> str:
        return sha256(f"{self.provider_id}:{subject}".encode()).hexdigest()

    @field_validator("issuer", "redirect_uri")
    @classmethod
    def validate_url(cls, value: str) -> str:
        if "?" in value:
            raise ValueError("Expected a URL without a query")
        return https_url(value)

    @model_validator(mode="after")
    def validate_client(self) -> "SSOSettings":
        if self.google.workspace_domain is not None and self.issuer != GOOGLE_OIDC_ISSUER:
            raise ValueError(f"google.workspace_domain requires the Google issuer {GOOGLE_OIDC_ISSUER}")
        if self.client_auth_method != "none" and not (self.client_secret and self.client_secret.get_secret_value()):
            raise ValueError("A client secret is required for the selected SSO client authentication method")
        if "openid" not in self.scopes:
            raise ValueError("SSO scopes must include openid")
        if len(set(self.account_links.values())) != len(self.account_links):
            raise ValueError("Each existing account can be linked to one SSO subject")
        if self.role_permissions and self.default_permissions:
            raise ValueError("default_permissions cannot be combined with role_permissions")
        return self


class GooseBitSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GOOSEBIT_", extra="ignore", env_nested_delimiter="__")

    config_file: Path | None = None

    port: int = 60053  # GOOSE
    ssl: SSLSettings | None = None
    tenant: str | list[str] = "DEFAULT"

    poll_time: str = "00:01:00"

    max_concurrent_updates: int = 1000

    default_update_timeout: int = 600

    # Maximum length of the stored log per device in characters, older output is dropped. None: unlimited
    device_log_max_size: int | None = Field(default=1024 * 1024, gt=0)
    # Maximum size of uploaded or remotely fetched software files in bytes. None: unlimited
    max_software_size: int | None = Field(default=None, gt=0)

    remote_software: RemoteSoftwareSettings = RemoteSoftwareSettings()

    device_auth: DeviceAuthSettings = DeviceAuthSettings()

    standard_login_enabled: bool = True
    sso: SSOSettings | None = None

    secret_key: OctKey = Field(default_factory=OctKey.generate_key)

    # Lifetime of user sessions / API tokens in seconds
    session_lifetime: int = Field(default=12 * 60 * 60, gt=0)
    # Set the "Secure" flag on the session cookie. None derives it from the request scheme, which is "http"
    # behind a TLS-terminating proxy unless forwarded headers are trusted, so set it explicitly there.
    session_cookie_secure: bool | None = None

    plugins: list[str] = Field(default_factory=list)

    db_uri: str = f"sqlite:///{GOOSEBIT_ROOT_DIR.joinpath('db.sqlite3')}"
    db_ssl_crt: Path | None = None

    artifacts_dir: Path = GOOSEBIT_ROOT_DIR.joinpath("artifacts")

    storage: StorageSettings = StorageSettings()

    metrics: MetricsSettings = MetricsSettings()

    logging: dict[str, Any] = LOGGING_DEFAULT

    track_device_ip: bool = True

    rauc_compatible_pattern: str | None = None

    @model_validator(mode="after")
    def validate_login_settings(self) -> "GooseBitSettings":
        if not self.standard_login_enabled and self.sso is None:
            raise ValueError("SSO is required when standard login is disabled")
        return self

    @field_validator("secret_key", mode="before")
    @classmethod
    def import_secret_key(cls, v: Any) -> OctKey:
        if isinstance(v, OctKey):
            return v
        return OctKey.import_key(v)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        for setting in ("ACCOUNT_LINKS", "ROLE_PERMISSIONS"):
            if any(name.upper().startswith(f"GOOSEBIT_SSO__{setting}__") for name in os.environ):
                raise SettingsError(f"Use a JSON object in GOOSEBIT_SSO__{setting} to preserve key case")

        settings_sources = [env_settings]
        config_files = []

        if (path := os.getenv("GOOSEBIT_SETTINGS")) is not None:
            config_files.append(Path(path))

        config_files.extend(
            [
                CURRENT_DIR.joinpath("goosebit.yaml"),
                GOOSEBIT_ROOT_DIR.joinpath("goosebit.yaml"),
                Path("/etc/goosebit.yaml"),
            ]
        )

        config_file = next((file for file in config_files if file.exists()), None)
        if config_file is None:
            example = GOOSEBIT_ROOT_DIR / "goosebit.example.yaml"
            local_config = CURRENT_DIR / "goosebit.yaml"
            if example.is_file():
                try:
                    contents = example.read_bytes()
                    with NamedTemporaryFile(dir=CURRENT_DIR) as temporary:
                        temporary.write(contents)
                        temporary.flush()
                        # Publish the complete copy without replacing a file created by another process.
                        with suppress(FileExistsError):
                            os.link(temporary.name, local_config)
                except OSError as exc:
                    logging.getLogger(__name__).warning("Could not create %s: %s", local_config, exc)
                if local_config.exists():
                    config_file = local_config

        cls.config_file = config_file
        if config_file is not None:
            settings_sources.append(YamlConfigSettingsSource(settings_cls, config_file))
        return tuple(settings_sources)
