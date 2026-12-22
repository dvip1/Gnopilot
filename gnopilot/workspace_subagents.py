"""Normalized, provider- and parent-keyed subagent activity state.

Pure Python (no GTK imports). Never infers unverified lifecycle states, never exposes
thought/reasoning content, and never claims routing or cancellation capabilities.
"""
from dataclasses import dataclass, replace
from pathlib import Path
import re
import time

from .workspace_files import resolve_within_root

MAX_SUBAGENTS_PER_SESSION = 200
MAX_TEXT_LEN = 8000
MAX_STEPS = 200
MAX_STEP_TEXT = 4000
STEP_KINDS = ("tool", "text", "message", "error")

_COLLAB_AGENT_STATUS = {
    "pendingInit": "pending",
    "running": "running",
    "completed": "completed",
    "errored": "failed",
    "interrupted": "interrupted",
    "shutdown": "closed",
    "notFound": "unavailable",
}

_ACTIVITY_KIND_STATUS = {
    "started": "running",
    "interacted": "running",
    "interrupted": "interrupted",
    "completed": "completed",
}

STATUS_LABELS = {
    "pending": "Starting",
    "running": "Running",
    "completed": "Completed",
    "failed": "Failed",
    "interrupted": "Stopped",
    "closed": "Closed",
    "unavailable": "Not found",
    "unknown": "Reported",
}

STATUS_ICONS = {
    "pending": "content-loading-symbolic",
    "running": "content-loading-symbolic",
    "completed": "object-select-symbolic",
    "failed": "dialog-error-symbolic",
    "interrupted": "process-stop-symbolic",
    "closed": "window-close-symbolic",
    "unavailable": "dialog-question-symbolic",
    "unknown": "system-users-symbolic",
}

_PATH_CANDIDATE_RE = re.compile(
    r"`([^`\n]{1,260})`|(?<![\w/:])([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+(?::\d+)?|/[A-Za-z0-9_./-]+(?::\d+)?)"
)


def _clean_text(value, limit=MAX_TEXT_LEN):
    if not isinstance(value, str):
        return ""
    cleaned = "".join(ch for ch in value if ch in ("\n", "\t") or ord(ch) >= 32)
    return cleaned.strip()[:limit]


def _short_title_from_prompt(prompt):
    first = next((line.strip() for line in prompt.splitlines() if line.strip()), "")
    if not first:
        return ""
    first = re.sub(r"^#+\s*", "", first)
    return first[:72] + ("…" if len(first) > 72 else "")


def _clean_agent_path(path_text):
    text = _clean_text(path_text, 160).strip("/")
    if not text:
        return ""
    return text.rsplit("/", 1)[-1] or text


@dataclass(frozen=True)
class SubagentRecord:
    provider: str
    parent_session: str
    subagent_id: str
    title: str
    model: str = ""
    status: str = "unknown"
    task: str = ""
    result: str = ""
    last_tool: str = ""
    call_ids: tuple[str, ...] = ()
    kind: str = ""            # The agent type it was started as, such as "Explore".
    progress: str = ""        # What it is doing right now, in the agent's words.
    steps: tuple = ()         # Its own messages and actions, oldest first.
    dropped: int = 0          # Older steps left out.
    parent_id: str = ""       # The subagent that started this one, if one did.
    started: float = 0
    finished: float = 0
    tokens: int = 0
    can_stop: bool = False
    has_more: bool = False    # The agent can still be asked for the steps.

    @property
    def is_active(self):
        return self.status in ("pending", "running")

    @property
    def name(self):
        """The title as a person would write it; some agents name a subagent "layout_checker"."""
        text = self.title
        if " " not in text and ("_" in text or "-" in text):
            text = re.sub(r"[_-]+", " ", text).strip()
        return text[:1].upper() + text[1:]

    def seconds(self, now=None):
        """How long it worked, or None when the agent never said when it started."""
        if not self.started:
            return None
        if self.finished:
            return max(0, self.finished - self.started)
        return max(0, (now or time.time()) - self.started) if self.is_active else None

    @property
    def status_label(self):
        return STATUS_LABELS.get(self.status, "Reported")

    @property
    def status_icon(self):
        return STATUS_ICONS.get(self.status, "system-users-symbolic")


def _derive_status(event, existing_status=None):
    """Map verified provider fields to a normalized lifecycle state without guessing."""
    if event.get("itemType") == "report":  # Already translated by the agent's own adapter.
        status = event.get("status")
        return status if status in STATUS_LABELS else existing_status or "unknown"
    item_type = event.get("itemType")
    if item_type == "subAgentActivity":
        mapped = _ACTIVITY_KIND_STATUS.get(str(event.get("activityKind") or ""))
        if mapped:
            return mapped
        return existing_status or "unknown"

    agent_status = str(event.get("agentStatus") or "")
    if agent_status in _COLLAB_AGENT_STATUS:
        return _COLLAB_AGENT_STATUS[agent_status]

    call_status = str(event.get("callStatus") or "")
    tool = str(event.get("tool") or "")
    if call_status == "failed":
        return "failed"
    if call_status == "interrupted":
        return "interrupted"
    if call_status == "inProgress" and tool in ("spawnAgent", "sendInput", "resumeAgent", "followupTask", "wait"):
        return "running"
    if call_status == "completed":
        if tool == "closeAgent":
            return "closed"
        if tool == "interruptAgent":
            return "interrupted"
    return existing_status or "unknown"


def _clean_step(step):
    if not isinstance(step, dict) or step.get("kind") not in STEP_KINDS:
        return None
    ident = step.get("id")
    if not isinstance(ident, str) or not ident:
        return None
    clean = {"id": ident, "kind": step["kind"]}
    if step["kind"] == "tool":
        call = step.get("call")
        if not isinstance(call, dict):
            return None
        clean["call"] = {key: value for key, value in call.items() if value is not None}
    else:
        clean["text"] = _clean_text(step.get("text"), MAX_STEP_TEXT)
        if not clean["text"]:
            return None
    return clean


def _merge_steps(existing, updates, dropped):
    """Add new steps and complete the known ones, keeping the newest MAX_STEPS."""
    if not isinstance(updates, list):
        return existing, dropped
    steps = {step["id"]: step for step in existing}
    for update in updates[-MAX_STEPS:]:
        step = _clean_step(update)
        if step is None:
            continue
        old = steps.get(step["id"])
        if old and "call" in old and "call" in step:
            step["call"] = {**old["call"], **step["call"]}
        elif step["kind"] == "tool" and not step["call"].get("title"):
            continue  # The result of a call that was never seen.
        steps[step["id"]] = step
    found = tuple(steps.values())
    extra = max(0, len(found) - MAX_STEPS)
    return found[extra:], dropped + extra


def _time(value, fallback):
    return float(value) if isinstance(value, (int, float)) and value > 0 else fallback


class SubagentStore:
    """In-memory normalized subagent store keyed by (provider, parent_session)."""

    def __init__(self):
        self._sessions = {}

    def apply(self, provider, parent_session, event):
        """Ingest one verified subagent_update payload. Returns the updated record or None."""
        if not isinstance(provider, str) or not provider:
            return None
        if not isinstance(parent_session, str) or not parent_session:
            return None
        if not isinstance(event, dict):
            return None
        payload_parent = event.get("parentSessionId")
        if payload_parent and payload_parent != parent_session:
            return None
        payload_provider = event.get("provider")
        if payload_provider and payload_provider != provider:
            return None

        subagent_id = event.get("subagentId")
        if not isinstance(subagent_id, str) or not subagent_id.strip():
            return None
        subagent_id = subagent_id.strip()

        key = (provider, parent_session)
        bucket = self._sessions.setdefault(key, {})
        call_id = _clean_text(event.get("callId"), 160)

        # Reconcile an early pending:<callId> placeholder once the real child thread ID arrives.
        placeholder = None
        if not subagent_id.startswith("pending:") and call_id:
            placeholder_key = f"pending:{call_id}"
            if placeholder_key in bucket:
                placeholder = bucket.pop(placeholder_key)

        existing = bucket.get(subagent_id) or placeholder
        if existing is None and len(bucket) >= MAX_SUBAGENTS_PER_SESSION:
            return None

        prompt = _clean_text(event.get("prompt"))
        message = _clean_text(event.get("message"))
        model = _clean_text(event.get("model"), 120)
        agent_path = _clean_agent_path(event.get("agentPath"))
        tool = _clean_text(event.get("tool") or event.get("activityKind"), 64)

        status = _derive_status(event, existing.status if existing else None)
        if event.get("replay") and status in ("pending", "running"):
            status = "unknown"
        task = prompt or (existing.task if existing else "")
        result = message or (existing.result if existing else "")
        resolved_model = model or (existing.model if existing else "")

        kind = _clean_text(event.get("agentType"), 64) or (existing.kind if existing else "")
        given = _clean_text(event.get("title"), 160)
        title = ""
        if given:
            title = " ".join(given.split())
        elif agent_path:
            title = agent_path
        elif existing and existing.title and not existing.title.startswith("Subagent "):
            title = existing.title
        elif prompt:
            title = _short_title_from_prompt(prompt)
        if not title:
            short_id = subagent_id.removeprefix("pending:")[:8]
            title = f"Subagent {short_id}"

        call_ids = existing.call_ids if existing else ()
        if call_id and call_id not in call_ids:
            call_ids = (*call_ids[-15:], call_id)

        steps, dropped = _merge_steps(existing.steps if existing else (), event.get("steps"),
                                      existing.dropped if existing else 0)
        active = status in ("pending", "running")
        was_active = existing is not None and existing.is_active
        live = not event.get("replay")
        now = time.time() if live else 0
        started = _time(event.get("startedAt"), existing.started if existing else 0) or (now if active else 0)
        finished = _time(event.get("finishedAt"), existing.finished if existing else 0)
        if active:
            if existing is not None and not was_active and existing.finished and not event.get("startedAt"):
                started = now  # It was given more work.
            finished = 0
        elif was_active and not finished:
            finished = now
        progress = _clean_text(event.get("progress"), 200) or (existing.progress if existing else "")

        def kept(field, attribute):
            value = event.get(field)
            return value if isinstance(value, bool) else bool(existing and getattr(existing, attribute))

        tokens = event.get("tokens")
        record = SubagentRecord(
            kind=kind,
            progress=progress if active else "",
            steps=steps,
            dropped=dropped,
            parent_id=_clean_text(event.get("parentSubagentId"), 160) or (existing.parent_id if existing else ""),
            started=started,
            finished=finished,
            tokens=tokens if isinstance(tokens, int) and tokens > 0 else existing.tokens if existing else 0,
            can_stop=kept("canStop", "can_stop"),
            has_more=kept("hasMore", "has_more"),
            provider=provider,
            parent_session=parent_session,
            subagent_id=subagent_id,
            title=title,
            model=resolved_model,
            status=status,
            task=task,
            result=result,
            last_tool=tool or (existing.last_tool if existing else ""),
            call_ids=call_ids,
        )
        bucket[subagent_id] = record
        return record

    def list_for(self, provider, parent_session):
        """Return (running, finished) lists for (provider, parent_session)."""
        if not provider or not parent_session:
            return [], []
        bucket = self._sessions.get((provider, parent_session))
        if not bucket:
            return [], []
        running = [r for r in bucket.values() if r.is_active]
        finished = [r for r in bucket.values() if not r.is_active]
        return running, finished

    def get(self, provider, parent_session, subagent_id):
        if not provider or not parent_session or not subagent_id:
            return None
        return self._sessions.get((provider, parent_session), {}).get(subagent_id)

    def end_running(self, provider, parent_session):
        """The agent process is gone, and its subagents with it."""
        bucket = self._sessions.get((provider, parent_session), {})
        for ident, record in bucket.items():
            if record.is_active:
                bucket[ident] = replace(record, status="interrupted", progress="", can_stop=False,
                                        finished=time.time() if record.started else 0)

    def clear_session(self, provider, parent_session):
        if provider and parent_session:
            self._sessions.pop((provider, parent_session), None)

    def replace_session(self, provider, parent_session):
        """Clear prior state for a session before replay starts."""
        self.clear_session(provider, parent_session)


def extract_related_files(record, workspace_root_resolved, *, max_files=6):
    """Extract unique workspace-contained file paths referenced in a subagent's task or result."""
    if workspace_root_resolved is None or record is None:
        return []
    try:
        root = Path(workspace_root_resolved).resolve(strict=True)
    except (OSError, RuntimeError):
        return []
    found = []
    index = {}  # path -> position in `found`, keeping only the most precise line reference
    for text in (record.result, record.task):
        if not text:
            continue
        for match in _PATH_CANDIDATE_RE.finditer(text):
            raw = (match.group(1) or match.group(2) or "").strip()
            if not raw or "://" in raw:
                continue
            # Strip optional :line suffix
            line = 1
            if ":" in raw:
                head, tail = raw.rsplit(":", 1)
                if tail.isdigit():
                    raw = head
                    line = max(1, int(tail))
            resolved = resolve_within_root(root, raw, allow_dir=False)
            if resolved is None:
                continue
            try:
                rel = resolved.relative_to(root).as_posix()
            except ValueError:
                continue
            if rel in index:
                i = index[rel]
                if line > found[i][1]:
                    found[i] = (rel, line)
                continue
            if len(found) >= max_files:
                return found
            index[rel] = len(found)
            found.append((rel, line))
    return found
