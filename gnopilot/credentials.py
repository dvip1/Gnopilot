"""API keys in the GNOME Keyring (Secret Service), never in settings, argv, logs or the environment.

Gnopilot only writes keys, checks that one exists, or deletes them; the window never reads a key
back. The provider adapter and hosted dictation look a key up at the moment they use it.
There is no plaintext fallback: without a keyring, keys can't be saved.
"""
import urllib.request

import gi

from .const import SECRET_SCHEMA

try:
    gi.require_version("Secret", "1")
    from gi.repository import Secret
except (ImportError, ValueError):
    Secret = None

VOICE = "voice"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None  # urllib would resend the key to wherever a redirect points.


_opener = urllib.request.build_opener(_NoRedirect)


def open_with_key(request, timeout):
    """Send a request that carries a key, refusing redirects so the key reaches only that address."""
    return _opener.open(request, timeout=timeout)


class KeyringUnavailable(RuntimeError):
    pass


def _schema():
    if Secret is None:
        raise KeyringUnavailable("Install libsecret and a keyring such as GNOME Keyring to save API keys.")
    return Secret.Schema.new(SECRET_SCHEMA, Secret.SchemaFlags.NONE,
                             {"id": Secret.SchemaAttributeType.STRING})


def provider_id(ident):
    return "provider:" + ident


def available():
    return Secret is not None


def store(ident, label, secret, callback):
    """Save a key without blocking the window. callback(error message or None)."""
    secret = secret.strip()
    if not secret:
        callback("Enter a key first.")
        return
    if any(ch in secret for ch in "\r\n"):
        callback("API keys must be a single line.")
        return

    def done(_, result):
        try:
            Secret.password_store_finish(result)
            callback(None)
        except Exception as error:  # GLib.Error, or a missing keyring service
            callback(_message(error))
    try:
        Secret.password_store(_schema(), {"id": ident}, Secret.COLLECTION_DEFAULT,
                              f"Gnopilot: {label}", secret, None, done)
    except KeyringUnavailable as error:
        callback(str(error))


def has(ident, callback):
    """callback(True or False). Reads only whether a key exists, not the key itself."""
    def done(_, result):
        try:
            items = Secret.password_search_finish(result)
        except Exception:
            items = []
        callback(bool(items))
    try:
        Secret.password_search(_schema(), {"id": ident}, Secret.SearchFlags.NONE, None, done)
    except KeyringUnavailable:
        callback(False)


def clear(ident, callback=None):
    def done(_, result):
        try:
            Secret.password_clear_finish(result)
            error = None
        except Exception as exc:
            error = _message(exc)
        if callback:
            callback(error)
    try:
        Secret.password_clear(_schema(), {"id": ident}, None, done)
    except KeyringUnavailable as error:
        if callback:
            callback(str(error))


def lookup(ident):
    """The key, for immediate use off the GTK thread. Raises KeyringUnavailable or LookupError."""
    try:
        secret = Secret.password_lookup_sync(_schema(), {"id": ident}, None)
    except KeyringUnavailable:
        raise
    except Exception as error:
        raise KeyringUnavailable(_message(error)) from None
    if not secret:
        raise LookupError("No API key saved. Add one in Preferences.")
    return secret


def _message(error):
    # GLib error text names the service, never the secret.
    return getattr(error, "message", None) or "The keyring refused the request."
