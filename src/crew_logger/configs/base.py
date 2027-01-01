from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional

from ..client.enums import LogLevel

# Type for valid output modes
OutputMode = Literal["cloud", "console", "file", "multi"]


@dataclass
class LogConfig(ABC):
    """Abstract base configuration for logging system"""

    level: LogLevel = LogLevel.INFO
    output_mode: OutputMode = "console"  # cloud, console, file, or multi
    format: str = "json"  # json, text
    destination: Optional[str] = None  # file path, webhook URL, etc.
    batch_size: int = 100
    flush_interval: int = 30  # seconds
    correlation_enabled: bool = True
    include_traceback: bool = True
    max_buffer_size: int = 1000
    pretty_print: bool = False  # Pretty print JSON for development
    #: True if the handler is sent Events: their ``event`` part and the Events that
    #: have no level. False: a Log still arrives as an ordinary line, without them.
    accept_events: bool = field(default=False, kw_only=True)

    @abstractmethod
    def validate_config(self) -> bool:
        """Validate the configuration"""
        raise NotImplementedError()

    @abstractmethod
    def to_platform_config(self) -> Dict[str, Any]:
        """Convert to platform-specific configuration"""
        raise NotImplementedError()

    def get_handler_configs(self) -> List[Dict[str, Any]]:
        """Get handler configurations for this config. Default implementation returns single handler."""
        return [
            {
                "type": self.output_mode,
                "config": self,
                "cloud_config": (
                    self.to_platform_config() if self.output_mode == "cloud" else None
                ),
            }
        ]
