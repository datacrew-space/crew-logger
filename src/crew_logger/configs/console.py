"""Console-specific log configuration"""

from dataclasses import dataclass, field
from typing import Any, Dict

from .base import LogConfig


@dataclass
class ConsoleLogConfig(LogConfig):
    """Console-specific log configuration"""

    accept_events: bool = field(default=True, kw_only=True)

    def to_platform_config(self) -> Dict[str, Any]:
        return {"provider": "console"}

    def validate_config(self) -> bool:
        return True
