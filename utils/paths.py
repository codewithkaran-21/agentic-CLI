from pathlib import Path
import fnmatch


class WorkspaceEscapeError(ValueError):
    pass


class ProtectedPathError(ValueError):
    pass


def resolve_path(base : str | Path , path : str | Path | None) -> Path:
    if path is None:
        return Path(base).resolve()
    path = Path(path)
    if path.is_absolute():
        return path.resolve()

    return (Path(base).resolve() / path).resolve()


def resolve_workspace_path(
    base: str | Path,
    path: str | Path | None,
    allow_outside: bool = False,
) -> Path:
    workspace = Path(base).resolve()
    resolved = resolve_path(workspace, path)
    if not allow_outside and not resolved.is_relative_to(workspace):
        raise WorkspaceEscapeError(f"Path is outside the workspace: {path}")
    return resolved


def is_protected_path(
    path: str | Path,
    blocked_patterns: list[str] | None = None,
) -> bool:
    patterns = blocked_patterns or [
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
    path_object = Path(path)
    parts = [
        part.lower() for part in path_object.parts if part != path_object.anchor
    ]
    path_suffixes = ["/".join(parts[index:]) for index in range(len(parts))]
    for pattern in patterns:
        normalized_pattern = pattern.replace("\\", "/").lower()
        if any(
            fnmatch.fnmatchcase(part, normalized_pattern)
            for part in parts
        ) or any(
            fnmatch.fnmatchcase(suffix, normalized_pattern)
            for suffix in path_suffixes
        ):
            return True
    return False


def resolve_safe_path(
    base: str | Path,
    path: str | Path | None,
    *,
    allow_outside: bool = False,
    allow_protected: bool = False,
    blocked_patterns: list[str] | None = None,
) -> Path:
    resolved = resolve_workspace_path(base, path, allow_outside=allow_outside)
    if not allow_protected and is_protected_path(resolved, blocked_patterns):
        raise ProtectedPathError(f"Access to protected path is blocked: {path}")
    return resolved


def ensure_parent_directory(path : str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)

    return path


def display_path_rel_to_cwd(path : str , cwd : Path | None) -> str:
    try:
        p = Path(path)

    except Exception:
        return path
    if cwd:
        try:
            return str(p.relative_to(cwd))
        except ValueError:
            return str(p)

    return str(p)


def is_binary_file(path : str | Path) -> bool:
    try:
        with open(path , "rb") as f:
            chunk = f.read(8192)
            return b"\x00" in chunk
    except (OSError , IOError):
        return False
    