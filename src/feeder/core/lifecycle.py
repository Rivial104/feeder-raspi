"""Lifecycle contract shared by every long-running component."""

from __future__ import annotations

from abc import ABC, abstractmethod


class Service(ABC):
    """A component that Application starts in order and stops in reverse order."""

    name: str = "service"

    @abstractmethod
    async def start(self) -> None:
        """Acquire resources and start background tasks. Must return promptly."""

    @abstractmethod
    async def stop(self) -> None:
        """Stop background tasks and release resources. Must be safe to call once after start."""
