"""Configuration for kb-agent service."""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    """Runtime settings for the LangGraph parenting agent."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    llm_base_url: str = "http://localhost:8081/v1"
    llm_model_name: str = "Qwen3-8B-Q4_K_M"
    mcp_server_url: str = "http://localhost:8088/mcp/sse"
    agent_db_path: Path = Path("/app/data/agent_chat.db")
    request_timeout: float = 120.0


@lru_cache
def get_agent_settings() -> AgentSettings:
    """Return cached agent settings."""
    return AgentSettings()
