import copy
import os
import re
from pathlib import Path
from typing import Any

from tool.base import ToolResult


_SENSITIVE_ENV_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.I)
_CREDENTIAL_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "GITHUB_TOKEN"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"), "GITHUB_TOKEN"),
    (re.compile(r"\bsk-(?:or-v1-)?[A-Za-z0-9_-]{20,}\b"), "API_KEY"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "AWS_ACCESS_KEY"),
    (
        re.compile(
            r"(?i)\bBearer\s+[A-Za-z0-9._~+/\-=]{8,}"
        ),
        "BEARER_TOKEN",
    ),
    (
        re.compile(
            r"\b[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
        ),
        "JWT",
    ),
    (
        re.compile(
            r"(?i)([a-z][a-z0-9+.-]*://[^:/@\s]+:)[^@\s/]+(@)"
        ),
        "DATABASE_PASSWORD",
    ),
    (
        re.compile(
            r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"
            r".*?-----END (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----",
            re.S,
        ),
        "PRIVATE_KEY",
    ),
)


class SecretRedactor:
    def __init__(
        self,
        environment: dict[str, str] | None = None,
        minimum_length: int = 8,
        redact_environment: bool = True,
    ) -> None:
        self.minimum_length = minimum_length
        self._secrets: list[tuple[str, str]] = []
        if redact_environment:
            env = environment if environment is not None else os.environ
            for name, value in env.items():
                if (
                    _SENSITIVE_ENV_NAME.search(name)
                    and value
                    and len(value) >= minimum_length
                ):
                    self._secrets.append((value, name))
            self._secrets.sort(key=lambda item: len(item[0]), reverse=True)

    def scrub_text(self, text: str) -> tuple[str, int]:
        count = 0
        for value, name in self._secrets:
            occurrences = text.count(value)
            if occurrences:
                text = text.replace(value, f"[REDACTED:{name}]")
                count += occurrences

        for pattern, label in _CREDENTIAL_PATTERNS:
            text, replaced = pattern.subn(f"[REDACTED:{label}]", text)
            count += replaced
        return text, count

    def scrub_result(self, result: ToolResult) -> ToolResult:
        redactions = 0
        result.output, count = self.scrub_text(result.output)
        redactions += count
        if result.error is not None:
            result.error, count = self.scrub_text(result.error)
            redactions += count

        result.metadata, count = self._scrub_value(result.metadata)
        redactions += count
        if result.diff is not None:
            result.diff.old_content, count = self.scrub_text(result.diff.old_content)
            redactions += count
            result.diff.new_content, count = self.scrub_text(result.diff.new_content)
            redactions += count
            path, count = self.scrub_text(str(result.diff.path))
            redactions += count
            result.diff.path = Path(path)

        if redactions:
            result.metadata["redaction_count"] = redactions
        return result

    def scrub_message_history(
        self, messages: list[dict[str, Any]]
    ) -> tuple[list[dict[str, Any]], int]:
        sanitized = copy.deepcopy(messages)
        redactions = 0
        for index, message in enumerate(sanitized):
            if message.get("role") not in {"assistant", "tool"}:
                continue
            sanitized[index], count = self._scrub_value(message)
            redactions += count
        return sanitized, redactions

    def _scrub_value(self, value: Any) -> tuple[Any, int]:
        if isinstance(value, str):
            return self.scrub_text(value)
        if isinstance(value, list):
            result = []
            count = 0
            for item in value:
                cleaned, item_count = self._scrub_value(item)
                result.append(cleaned)
                count += item_count
            return result, count
        if isinstance(value, tuple):
            result = []
            count = 0
            for item in value:
                cleaned, item_count = self._scrub_value(item)
                result.append(cleaned)
                count += item_count
            return tuple(result), count
        if isinstance(value, dict):
            result = {}
            count = 0
            for key, item in value.items():
                cleaned_key, key_count = self._scrub_value(key)
                cleaned_item, item_count = self._scrub_value(item)
                result[cleaned_key] = cleaned_item
                count += key_count + item_count
            return result, count
        return value, 0
