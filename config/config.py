from __future__ import annotations
from enum import Enum
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel , Field, model_validator 


class ModelConfig(BaseModel):
    name : str = "nvidia/nemotron-3.5-super-vl:free"
    temperature : float = Field(default=1,ge=0.0,le=2.0)
    context_window : int = 256_000

class ShellEnvironmentPolicy(BaseModel):
    ignore_default_excludes : bool = False
    exclude_patterns : list[str] = Field(
        default_factory=lambda: [
            "*KEY*",
            "*TOKEN*",
            "*SECRET*",
            "*PASSWORD*",
            "*PASSWD*",
            "*CREDENTIAL*",
        ]
    )
    set_vars : dict[str,str] = Field(default_factory=dict)


class SandboxConfig(BaseModel):
    mode: str = Field("host", pattern="^(host|docker)$")
    image: str = Field(
        "python:3.12-slim",
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/@-]*$",
    )
    network_enabled: bool = False
    memory_limit: str = Field("512m", pattern=r"^\d+[kKmMgG]?$")
    cpus: float = Field(1.0, gt=0)
    pids_limit: int = Field(64, ge=1)
    fallback_to_host: bool = False


class SecurityConfig(BaseModel):
    allow_outside_workspace: bool = False
    allow_protected_paths: bool = False
    protected_patterns: list[str] = Field(
        default_factory=lambda: [
            ".env",
            ".env.*",
            ".ssh",
            ".aws",
            "*.pem",
            "*.key",
            "id_rsa*",
            "id_ed25519*",
            "credentials",
            "credentials.*",
        ]
    )
    redact_sensitive_environment: bool = True
    redact_min_length: int = Field(8, ge=1)


class MCPServerConfig(BaseModel):
    enabled: bool = True
    startup_timeout_sec: float = 10

    # stdio transport
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: Path | None = None

    # http/sse transport
    url: str | None = None

    @model_validator(mode="after")
    def validate_transport(self) -> MCPServerConfig:
        has_command = self.command is not None
        has_url = self.url is not None

        if not has_command and not has_url:
            raise ValueError(
                "MCP Server must have either 'command' (stdio) or 'url' (http/sse)"
            )

        if has_command and has_url:
            raise ValueError(
                "MCP Server cannot have both 'command' (stdio) and 'url' (http/sse)"
            )

        return self
    
class ApprovalPolicy(str,Enum):
    ON_REQUEST = "on-request"
    ON_FAILURE = "on-failure"
    AUTO = "auto"
    AUTO_EDIT = "auto-edit"
    NEVER = "never"
    YOLO = "yolo"


class HookTrigger(str, Enum):
    BEFORE_AGENT = "before_agent"
    AFTER_AGENT = "after_agent"
    BEFORE_TOOL = "before_tool"
    AFTER_TOOL = "after_tool"
    ON_ERROR = "on_error"

class HookConfig(BaseModel):
    name : str 
    trigger : HookTrigger
    command : str | None = None 
    script : str | None = None 
    timeout_sec : float = 30 
    enabled : bool = True 

    @model_validator(mode='after') 
    def validate_hook(self) -> HookConfig:
        if not self.command and not self.script:
            raise ValueError("Hook must either have 'command' or 'script'")

        return self

class Config(BaseModel):
    model : ModelConfig = Field(default_factory=ModelConfig)
    cwd :  Path = Field(default_factory=Path.cwd)
    shell_environment : ShellEnvironmentPolicy = Field(default_factory=ShellEnvironmentPolicy)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    hooks_enabled : bool = False

    hooks: list[HookConfig] = Field(default_factory=list) 
    approval_policy : ApprovalPolicy = ApprovalPolicy.ON_REQUEST 
    max_turns : int = 100
    mcp_servers : dict[str,MCPServerConfig] = Field(default_factory=dict)
    allowed_tools : list[str] | None = Field(None,description="If set, only these tools are availabile for the agent")

    max_tool_output_tokens : int = 50000
    repo_map_token_budget: int = Field(1800, ge=100, le=10000)
    devloper_instructions : str | None = None
    user_instructions : str | None = None 
    debug : bool =  False 


    @property
    def api_key(self)->str:
        return os.environ.get("API_KEY")

    @property
    def base_url(self) -> str | None:
        return os.environ.get("BASE_URL")

    @property
    def model_name(self) -> str:
        return self.model.name

    @model_name.setter
    def model_name(self,value:str) -> None:
        self.model.name = value

    @property
    def temperature(self) -> float:
        return self.model.temperature

    @temperature.setter
    def temperature(self, value: float) -> None:
        self.model.temperature = value

    @property
    def approval(self) -> ApprovalPolicy:
        return self.approval_policy

    @approval.setter
    def approval(self, value: ApprovalPolicy) -> None:
        self.approval_policy = value

    @property
    def context_window(self) -> int:
        return self.model.context_window

    def validate(self) -> list[str]:
        error : list[str] = [] 

        if not self.api_key:
            error.append("No API Key found. Set API_KEY environment variable")
        if not self.cwd.exists():
            error.append(f"Working directory does not exist {self.cwd}")

        return error

    def to_dict(self) -> dict[str,Any]:
        return self.model_dump(mode="json")


