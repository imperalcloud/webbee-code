import os
from dataclasses import dataclass

from imperal_mcp.config import DEFAULT_API_URL

@dataclass(frozen=True)
class Config:
    api_url: str
    panel_url: str
    intel_enabled: bool = True   # off switch for the on-disk index/watcher (env IMPERAL_INTEL=false)
    cache_dir: str = ""          # "" -> IntelService's own default (intel.store.default_dir)
    voice_dir: str = ""          # "" -> ~/.webbee/voice
    credentials_file: str = ""   # "" -> ~/.imperal/credentials.json

    @classmethod
    def from_env(cls) -> "Config":
        return cls(
            api_url=os.environ.get("IMPERAL_API_URL", DEFAULT_API_URL).rstrip("/"),
            panel_url=os.environ.get("IMPERAL_PANEL_URL", "https://panel.imperal.io").rstrip("/"),
            intel_enabled=os.environ.get("IMPERAL_INTEL", "true") != "false",
            cache_dir=os.environ.get("IMPERAL_INTEL_CACHE_DIR", ""),
            voice_dir=os.environ.get("IMPERAL_VOICE_DIR", ""),
            credentials_file=os.environ.get("IMPERAL_CREDENTIALS_FILE", ""),
        )
