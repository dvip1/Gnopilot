"""Typed user settings, stored in settings.ini. Secrets never live here: see credentials.py.

Each top-level model is one [section] of the file; per-agent and per-provider models are
[agent:<id>] and [provider:<id>] sections. Keys use dashes (reading-width), fields underscores.
Unknown keys are kept, and a bad value falls back to its default instead of failing the load.
"""
import ipaddress
import os
from pathlib import Path
import re
import tempfile
from typing import Literal, get_origin
from urllib.parse import urlsplit

from gi.repository import GLib
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, ValidationError, field_validator

from . import const

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,43}$")


def secure_url(value, *, allow_query=True):
    """Accept https, or http only to this computer. Credentials never ride in a URL."""
    value = value.strip()
    if not value or any(ord(c) <= 0x20 or ord(c) == 0x7f for c in value):
        raise ValueError("Use a valid URL without spaces or control characters")
    parts = urlsplit(value)
    if "@" in parts.netloc or parts.username is not None or parts.password is not None or not parts.hostname:
        raise ValueError("Use an address without a user name or password")
    try:
        port = parts.port
    except ValueError:
        raise ValueError("Use a valid port number") from None
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("Use a valid port number")
    if parts.fragment or (not allow_query and parts.query):
        raise ValueError("Use a base address without query parameters or fragments")
    if parts.scheme == "https":
        return value.rstrip("/")
    if parts.scheme == "http" and is_loopback(parts.hostname):
        return value.rstrip("/")
    raise ValueError("Use https, or http only for a service on this computer")


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Section(BaseModel):
    model_config = ConfigDict(validate_assignment=True, extra="ignore")


class General(Section):
    notify: bool = True
    dismiss: bool = True
    agent: str = "hermes"
    local_only: bool = False
    welcomed: bool = False
    launcher: bool = True  # The compact window and its global shortcut. Off leaves only the app window.
    project_folders: list[str] = Field(default_factory=list)

    @field_validator("project_folders")
    @classmethod
    def absolute_folders(cls, value):
        """Missing folders stay: their drive may not be connected."""
        paths = (os.path.expanduser(path.strip()) for path in value)
        return list(dict.fromkeys(os.path.normpath(path) for path in paths if os.path.isabs(path)))


class Appearance(Section):
    style: Literal["system", "light", "dark"] = "system"
    theme: str = const.DEFAULT_THEME
    animate: bool = True

    @field_validator("theme")
    @classmethod
    def known_theme(cls, value):
        if value not in const.THEMES:
            raise ValueError("Unknown theme")
        return value


class Layout(Section):
    width: int = Field(const.WINDOW_SIZE[0], ge=const.WINDOW_MIN_SIZE[0], le=16384)
    height: int = Field(const.WINDOW_SIZE[1], ge=const.WINDOW_MIN_SIZE[1], le=16384)
    maximized: bool = False
    reading_width: int = Field(const.READING_WIDTH, ge=const.READING_WIDTH_RANGE[0],
                               le=const.READING_WIDTH_RANGE[1])
    sidebar_topics: bool = True
    context_panel: bool | None = None


class Replies(Section):
    visuals: bool = True
    interactive: bool = True
    display_bridge: bool = False
    instructions: str = Field("", max_length=4000)
    tool_output_limit: int = Field(const.TOOL_OUTPUT_LIMIT, ge=const.TOOL_OUTPUT_RANGE[0],
                                   le=const.TOOL_OUTPUT_RANGE[1])


class Voice(Section):
    engine: Literal["local", "hosted"] = "local"
    model: str = Field(const.VOICE_LOCAL_MODEL, pattern=r"^[\w.-]{1,64}$")
    device: Literal["cpu", "cuda", "auto"] = "cpu"
    precision: Literal["int8", "int8_float16", "float16", "float32"] = "int8"
    beam_size: int = Field(1, ge=1, le=10)
    max_seconds: int = Field(const.VOICE_MAX_SECONDS, ge=5, le=600)
    language: str = Field("", pattern=r"^([a-z]{2,3})?$")
    endpoint: str = const.VOICE_HOSTED_ENDPOINT
    hosted_model: str = Field(const.VOICE_HOSTED_MODEL, pattern=r"^[\w.:/-]{1,100}$")

    @field_validator("endpoint")
    @classmethod
    def endpoint_url(cls, value):
        return secure_url(value)


class Agents(Section):
    timeout: int = Field(const.AGENT_TIMEOUT, ge=5, le=600)
    stop_grace: int = Field(const.AGENT_STOP_GRACE, ge=1, le=60)


class Capture(Section):
    protected_apps: list[str] = Field(default_factory=lambda: list(const.PROTECTED_APPS))
    files_root: str = ""

    @field_validator("protected_apps")
    @classmethod
    def tidy(cls, value):
        return [word.strip().casefold() for word in value if word.strip()]


class AgentPrefs(Section):
    """Chat choices remembered for one agent and applied to every new chat."""
    model: str = ""
    thought_level: str = ""
    mode: str = ""


class Provider(Section):
    """An API provider. Its key is in the keyring under the provider's id, never here."""
    name: str = Field(min_length=1, max_length=60)
    kind: Literal["anthropic", "openai"]
    base_url: str
    models: list[str] = Field(min_length=1, max_length=50)

    @field_validator("name", mode="before")
    @classmethod
    def tidy_name(cls, value):
        return value.strip() if isinstance(value, str) else value

    @field_validator("base_url")
    @classmethod
    def base_url_secure(cls, value):
        return secure_url(value, allow_query=False)

    @field_validator("models")
    @classmethod
    def model_names(cls, value):
        names = list(dict.fromkeys(name.strip() for name in value if name.strip()))
        if not names or not all(re.fullmatch(r"[\w.:/@-]{1,100}", name) for name in names):
            raise ValueError("List model names separated by commas")
        return names


SECTIONS = {"general": General, "appearance": Appearance, "layout": Layout, "replies": Replies,
            "voice": Voice, "agents": Agents, "capture": Capture}
COLLECTIONS = {"agent": AgentPrefs, "provider": Provider}

# Where earlier versions kept a value, by its new place.
LEGACY = {
    ("general", "notify"): ("settings", "notify"),
    ("general", "dismiss"): ("settings", "dismiss"),
    ("general", "agent"): ("settings", "agent"),
    ("general", "local_only"): ("settings", "local-only"),
    ("appearance", "animate"): ("settings", "animate"),
    ("layout", "width"): ("window", "width"),
    ("layout", "height"): ("window", "height"),
    ("layout", "maximized"): ("window", "maximized"),
    ("layout", "sidebar_topics"): ("settings", "sidebar-topics"),
    ("layout", "context_panel"): ("settings", "context-panel"),
    ("replies", "visuals"): ("settings", "visuals"),
    ("replies", "interactive"): ("settings", "interactive"),
    ("replies", "display_bridge"): ("settings", "display-bridge"),
}
LEGACY_DARK = ("settings", "dark")


def key(field):
    return field.replace("_", "-")


def is_list(model, field):
    return get_origin(model.model_fields[field].annotation) is list


def read(keyfile, group, model, field, name=None):
    """One raw value, or None when absent. Pydantic turns the text into the field's type."""
    name = name or key(field)
    try:
        if is_list(model, field):
            return keyfile.get_string_list(group, name)
        return keyfile.get_string(group, name)
    except GLib.Error:
        return None


def tolerant(model, data):
    """Validate, dropping each value that fails, so one bad key never resets a whole section."""
    data = dict(data)
    while True:
        try:
            return model.model_validate(data)
        except ValidationError as error:
            bad = {issue["loc"][0] for issue in error.errors() if issue["loc"]}
            if not bad & data.keys():
                return None
            for field in bad:
                data.pop(field, None)


def write_private(path, text):
    """Write a file only this user can read, atomically."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp = Path(temp_name)
    try:
        try:
            os.fchmod(fd, 0o600)
        except BaseException:
            os.close(fd)
            raise
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def settings_path():
    return Path(GLib.get_user_config_dir()) / const.CONFIG_DIR / const.SETTINGS_FILE


class Settings(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    general: General = Field(default_factory=General)
    appearance: Appearance = Field(default_factory=Appearance)
    layout: Layout = Field(default_factory=Layout)
    replies: Replies = Field(default_factory=Replies)
    voice: Voice = Field(default_factory=Voice)
    agents: Agents = Field(default_factory=Agents)
    capture: Capture = Field(default_factory=Capture)
    agent: dict[str, AgentPrefs] = Field(default_factory=dict)
    provider: dict[str, Provider] = Field(default_factory=dict)

    # The file as loaded, so keys this version doesn't know survive a save.
    _keyfile: GLib.KeyFile = PrivateAttr(default_factory=GLib.KeyFile)
    _loaded_groups: set[str] = PrivateAttr(default_factory=set)
    _corrupt_source: Path | None = PrivateAttr(default=None)

    @classmethod
    def load(cls, path=None):
        path = Path(path or settings_path())
        source = path
        if not source.exists():
            legacy = path.parent.parent / const.LEGACY_CONFIG_DIR / const.SETTINGS_FILE
            source = legacy if legacy.exists() else path
        keyfile = GLib.KeyFile()
        corrupt = None
        try:
            keyfile.load_from_file(str(source), GLib.KeyFileFlags.KEEP_COMMENTS)
        except GLib.Error as err:
            if not (err.matches(GLib.file_error_quark(), GLib.FileError.NOENT)):
                corrupt = source
        settings = cls.from_keyfile(keyfile)
        settings._corrupt_source = corrupt
        return settings

    @classmethod
    def from_keyfile(cls, keyfile):
        values = {}
        loaded_groups = set()
        for name, model in SECTIONS.items():
            data = {}
            for field in model.model_fields:
                value = read(keyfile, name, model, field)
                if value is None and (name, field) in LEGACY:
                    group, old = LEGACY[name, field]
                    value = read(keyfile, group, model, field, old)
                if value is not None:
                    data[field] = value
            if name == "appearance" and "style" not in data and read_bool(keyfile, *LEGACY_DARK):
                data["style"] = "dark"
            values[name] = tolerant(model, data) or model()
        for prefix, model in COLLECTIONS.items():
            entries = {}
            for group in keyfile.get_groups()[0]:
                ident = group.removeprefix(prefix + ":")
                if group.startswith(prefix + ":") and SLUG.match(ident):
                    data = {f: v for f in model.model_fields
                            if (v := read(keyfile, group, model, f)) is not None}
                    if entry := tolerant(model, data):
                        entries[ident] = entry
                        loaded_groups.add(group)
            values[prefix] = entries
        settings = cls(**values)
        settings._keyfile = keyfile
        settings._loaded_groups = loaded_groups
        return settings

    def to_keyfile(self):
        keyfile = self._keyfile
        for group, old in LEGACY.values():
            remove(keyfile, group, old)
        remove(keyfile, *LEGACY_DARK)
        for name in SECTIONS:
            store(keyfile, name, getattr(self, name))
        for prefix in COLLECTIONS:
            entries = getattr(self, prefix)
            for group in keyfile.get_groups()[0]:
                if (group.startswith(prefix + ":") and group in self._loaded_groups
                        and group.removeprefix(prefix + ":") not in entries):
                    keyfile.remove_group(group)
                    self._loaded_groups.discard(group)
            for ident, entry in entries.items():
                group = f"{prefix}:{ident}"
                store(keyfile, group, entry)
                self._loaded_groups.add(group)
        for group in keyfile.get_groups()[0]:
            if not keyfile.get_keys(group)[0]:
                keyfile.remove_group(group)
        return keyfile

    def save(self, path=None):
        """Write settings.ini, readable only by this user. Raises OSError on failure."""
        target = Path(path or settings_path())
        if self._corrupt_source is not None and target == self._corrupt_source and target.is_file():
            backup = target.with_name(target.name + ".bak")
            try:
                if not backup.exists():
                    write_private(backup, target.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
            self._corrupt_source = None
        text = self.to_keyfile().to_data()[0]
        write_private(target, text)


def read_bool(keyfile, group, name):
    try:
        return keyfile.get_boolean(group, name)
    except GLib.Error:
        return False


def remove(keyfile, group, name):
    try:
        keyfile.remove_key(group, name)
    except GLib.Error:
        pass


def store(keyfile, group, section):
    """Write the values that differ from their defaults; drop the rest from the file."""
    for field, info in type(section).model_fields.items():
        value = getattr(section, field)
        if value is None or (not info.is_required() and value == info.get_default(call_default_factory=True)):
            remove(keyfile, group, key(field))
        elif isinstance(value, bool):
            keyfile.set_boolean(group, key(field), value)
        elif isinstance(value, list):
            keyfile.set_string_list(group, key(field), value)
        else:
            keyfile.set_string(group, key(field), str(value))
