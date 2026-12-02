from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .base import LogConfig, OutputMode


@dataclass
class HandlerConfig:
    type: str
    config: LogConfig
    # ``platform_config`` is accepted for backward compatibility with callers
    # that construct HandlerConfig directly; it is not read internally (the
    # platform config is derived from ``config`` when handlers are built).
    platform_config: Optional[Dict[str, Any]] = None


@dataclass
class MultiHandlerLogConfig(LogConfig):
    """Configuration that supports multiple handlers simultaneously"""

    handlers: List[HandlerConfig] = field(default_factory=list)
    output_mode: OutputMode = "multi"

    def validate_config(self) -> bool:
        """Validate all handler configurations"""
        return all(handler.config.validate_config() for handler in self.handlers)

    def to_platform_config(self) -> Dict[str, Any]:
        """Convert to platform-specific configuration"""
        return {
            "handlers": [
                {
                    "type": handler.type,
                    "config": (
                        handler.config.to_platform_config()
                        if hasattr(handler.config, "to_platform_config")
                        else {}
                    ),
                }
                for handler in self.handlers
            ],
            "output_mode": self.output_mode,
        }

    def get_handler_configs(self) -> List[Dict[str, Any]]:
        """Return all handler configurations"""
        return [
            {
                "type": handler.type,
                "config": handler.config,
                "cloud_config": (
                    handler.config.to_platform_config()
                    if handler.type == "cloud"
                    else None
                ),
            }
            for handler in self.handlers
        ]
