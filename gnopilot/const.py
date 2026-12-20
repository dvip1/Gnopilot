"""Fixed values shared across Gnopilot. Values a person may change live in settings.py."""
from types import MappingProxyType

APP_ID = "io.github.Gnopilot"
CONFIG_DIR = "gnopilot"
LEGACY_CONFIG_DIR = "hermes-launcher"
SETTINGS_FILE = "settings.ini"

# The expanded window
WINDOW_SIZE = (1220, 810)
WINDOW_MIN_SIZE = (640, 480)
# The compact launcher fits its composer; libadwaita would otherwise impose a 200px minimum.
COMPACT_MIN_HEIGHT = 64
READING_WIDTH = 780
READING_WIDTH_RANGE = (560, 1200)
TIGHTEN_BELOW = 560
CONTEXT_PANEL_WIDTH = (300, 480)
WORKSPACE_SIDEBAR_FRACTION = 0.38
CHATS_SIDEBAR_WIDTH = (240, 300)
CHATS_SHOWN = 80
CHATS_LISTED = 500

# Agents over ACP
AGENT_TIMEOUT = 60
AGENT_STOP_GRACE = 5
MAX_LINE = 8 << 20
MAX_BUFFER = 16 << 20
MAX_MESSAGES = 2048
MAX_OUTGOING = 64
# Agents inherit only these variables, so no provider credential leaks into their environment.
ENV_ALLOWLIST = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM",
    "DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS",
    "SSH_AUTH_SOCK", "TMPDIR", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "XDG_RUNTIME_DIR", "XDG_DATA_HOME", "XDG_DATA_DIRS", "XDG_CACHE_HOME",
    "XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CONFIG_DIRS", "XDG_CURRENT_DESKTOP",
})

# Replies
TOOL_OUTPUT_LIMIT = 16000
TOOL_OUTPUT_RANGE = (2000, 200000)
TOOL_PANEL_HEIGHT = 240

# Voice
VOICE_SAMPLE_RATE = 16000
VOICE_MAX_SECONDS = 60
VOICE_TIMEOUT = 120
VOICE_LOCAL_MODEL = "base.en"
VOICE_HOSTED_ENDPOINT = "https://api.openai.com/v1/audio/transcriptions"
VOICE_HOSTED_MODEL = "whisper-1"
VOICE_MAX_UPLOAD = 25 << 20

# API providers
PROVIDER_KINDS = MappingProxyType({
    "anthropic": ("Anthropic", "https://api.anthropic.com", "claude-opus-5-5"),
    "openai": ("OpenAI-compatible", "https://api.openai.com/v1", ""),
})
PROVIDER_MAX_TOKENS = 64000
# Anthropic models that accept server-side refusal fallbacks.
ANTHROPIC_FALLBACK_MODELS = frozenset({
    "claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
})
ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"
PROVIDER_TIMEOUT = 120
PROVIDER_MAX_HISTORY = 200

# The keyring schema that holds API keys. Keys never touch settings.ini, argv or the environment.
SECRET_SCHEMA = APP_ID + ".Credential"

# Paste is refused into windows whose title or class matches one of these.
PROTECTED_APPS = (
    "terminal", "ptyxis", "console", "kgx", "konsole", "kitty", "alacritty", "wezterm",
    "ghostty", "xterm", "tilix", "terminator", "urxvt", "foot", "warp", "tabby",
    "1password", "password", "keepass", "bitwarden", "vaultwarden", "enpass", "authy", "world.secrets",
)

# App themes: (window, sidebar, card, accent) for the light and dark versions.
# "adwaita" keeps the system colours and accent.
THEMES = MappingProxyType({
    "adwaita": ("Adwaita", ("#fafafb", "#ebebed", "#ffffff", "#c64600"),
                ("#222226", "#2e2e32", "#38383c", "#ff7800")),
    "graphite": ("Graphite", ("#f6f5f4", "#e6e5e3", "#ffffff", "#3d3846"),
                 ("#18181a", "#202023", "#2b2b2f", "#99c1f1")),
    "ember": ("Ember", ("#fbf6f1", "#f1e6dc", "#fffdfa", "#b33f00"),
              ("#1f1a17", "#2a221d", "#372d26", "#ff8a4c")),
    "moss": ("Moss", ("#f5f8f4", "#e3ebe2", "#ffffff", "#1d7a3f"),
             ("#191f1b", "#212a24", "#2b362e", "#57e389")),
    "tide": ("Tide", ("#f3f7fb", "#e0e9f3", "#ffffff", "#1a5fb4"),
             ("#141b23", "#1b2530", "#23303e", "#62a0ea")),
    "plum": ("Plum", ("#faf6fb", "#eee3f1", "#ffffff", "#813d9c"),
             ("#1d1722", "#271e2e", "#33283c", "#dc8add")),
    "sand": ("Sand", ("#fbf8f1", "#efe8d8", "#fffdf8", "#865e00"),
             ("#23201b", "#2d2922", "#39342b", "#f5c211")),
    "midnight": ("Midnight", ("#ffffff", "#efefef", "#ffffff", "#0b4a95"),
                 ("#000000", "#0c0c0e", "#19191c", "#78aeed")),
})
DEFAULT_THEME = "adwaita"
