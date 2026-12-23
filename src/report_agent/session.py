"""Thread-safe per-session state manager for MCP server and agent runs."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from report_agent.toolkit.envelope import ToolLedger

DEFAULT_SESSION_ID = "default"
DEFAULT_SESSION_TTL_SECONDS = 7200


def normalize_session_id(session_id: Optional[str]) -> str:
    """Normalize optional session_id to 'default' when None or blank."""
    if session_id is None:
        return DEFAULT_SESSION_ID
    clean = str(session_id).strip()
    return clean if clean else DEFAULT_SESSION_ID


@dataclass
class SessionState:
    """Isolated runtime state for a single logical session."""

    session_id: str
    ledger: ToolLedger
    chart_paths: dict[str, Path] = field(default_factory=dict)
    save_attempts: dict[str, int] = field(default_factory=dict)
    plan_state: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)
    last_accessed_at: float = field(default_factory=time.time)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)


class SessionManager:
    """Thread-safe registry of SessionState instances with automatic TTL expiration."""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_SESSION_TTL_SECONDS,
        *,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self.ttl_seconds: float = float(ttl_seconds)
        self._clock: Callable[[], float] = clock or time.time
        self._lock = threading.RLock()
        self._sessions: dict[str, SessionState] = {}

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def _is_expired(self, state: SessionState, now: float) -> bool:
        elapsed = now - state.last_accessed_at
        if self.ttl_seconds <= 0:
            return elapsed >= self.ttl_seconds
        return elapsed > self.ttl_seconds

    def cleanup_expired(self) -> int:
        """Remove all sessions whose idle time exceeds ttl_seconds. Returns count removed."""
        with self._lock:
            now = float(self._clock())
            expired_ids = [
                sid for sid, state in self._sessions.items() if self._is_expired(state, now)
            ]
            for sid in expired_ids:
                self._sessions.pop(sid, None)
            return len(expired_ids)

    def get_or_create(self, session_id: Optional[str] = None) -> SessionState:
        """Return existing active SessionState or create a new isolated session."""
        sid = normalize_session_id(session_id)
        with self._lock:
            self.cleanup_expired()
            now = float(self._clock())
            existing = self._sessions.get(sid)
            if existing is not None:
                existing.last_accessed_at = now
                return existing
            state = SessionState(
                session_id=sid,
                ledger=ToolLedger(session_id=sid),
                chart_paths={},
                save_attempts={},
                plan_state={},
                created_at=now,
                last_accessed_at=now,
            )
            self._sessions[sid] = state
            return state

    def reset(self, session_id: Optional[str] = None) -> SessionState:
        """Reset only the specified session_id without affecting any other active sessions."""
        sid = normalize_session_id(session_id)
        with self._lock:
            self.cleanup_expired()
            now = float(self._clock())
            state = SessionState(
                session_id=sid,
                ledger=ToolLedger(session_id=sid),
                chart_paths={},
                save_attempts={},
                plan_state={},
                created_at=now,
                last_accessed_at=now,
            )
            self._sessions[sid] = state
            return state

    def get(self, session_id: Optional[str] = None) -> Optional[SessionState]:
        """Return an active SessionState if present (after TTL cleanup), else None."""
        sid = normalize_session_id(session_id)
        with self._lock:
            self.cleanup_expired()
            state = self._sessions.get(sid)
            if state is not None:
                state.last_accessed_at = float(self._clock())
            return state

    def active_session_ids(self) -> list[str]:
        """Return sorted list of currently active (non-expired) session IDs."""
        with self._lock:
            self.cleanup_expired()
            return sorted(self._sessions.keys())
