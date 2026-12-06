"""
Optional Debug Visualizer Module for AutoGamingAgent
----------------------------------------------------
Provides a No-op debugger (`NullDebugVisualizer`) when debugging is disabled,
and a skeletal `DebugVisualizer` structure for subsequent phases (grid/marker
overlay, frame/action snapshots, and telemetry logging).
"""

from typing import Any, Dict, Optional, Tuple
from PIL import Image


class NullDebugVisualizer:
    """
    No-op debugger returned when debug mode is disabled.
    All hooks are lightweight no-ops to keep runtime overhead near zero.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.enabled: bool = False
        self.config: Dict[str, Any] = config or {}

    def on_session_start(self, context: Optional[Dict[str, Any]] = None) -> None:
        """Hook called when the agent loop starts."""
        pass

    def on_frame_observed(
        self,
        turn_id: int,
        frame: Optional[Image.Image] = None,
        metrics: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Hook called after capturing and evaluating a game frame."""
        pass

    def on_action_executed(
        self,
        turn_id: int,
        tool_name: str,
        args: Optional[Dict[str, Any]] = None,
        result: Any = None,
        mapped_coords: Optional[Tuple[int, int]] = None,
    ) -> None:
        """Hook called after executing an agent tool."""
        pass

    def on_session_end(self, reason: Optional[str] = None) -> None:
        """Hook called when the agent loop exits or is interrupted."""
        pass


class DebugVisualizer(NullDebugVisualizer):
    """
    Skeleton for the active debug visualizer.
    Concrete rendering, snapshot persistence, and telemetry recording will be
    implemented in subsequent checklist items.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config=config)
        self.enabled: bool = True

    def on_session_start(self, context: Optional[Dict[str, Any]] = None) -> None:
        """Initialize session state and debug outputs (to be implemented)."""
        pass

    def on_frame_observed(
        self,
        turn_id: int,
        frame: Optional[Image.Image] = None,
        metrics: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Record frame observation and stasis metrics (to be implemented)."""
        pass

    def on_action_executed(
        self,
        turn_id: int,
        tool_name: str,
        args: Optional[Dict[str, Any]] = None,
        result: Any = None,
        mapped_coords: Optional[Tuple[int, int]] = None,
    ) -> None:
        """Record tool execution and coordinate mapping (to be implemented)."""
        pass

    def on_session_end(self, reason: Optional[str] = None) -> None:
        """Flush and close debug resources cleanly (to be implemented)."""
        pass


def create_debug_visualizer(
    enabled: bool = False,
    config: Optional[Dict[str, Any]] = None,
) -> NullDebugVisualizer:
    """
    Factory returning `DebugVisualizer` when enabled, or `NullDebugVisualizer` otherwise.
    """
    if enabled:
        return DebugVisualizer(config=config)
    return NullDebugVisualizer(config=config)
