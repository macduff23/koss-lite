"""Sensitive-path and file-type filters for koss-connector.

The connector never sends secrets, keys, credential stores, caches or VCS
internals. Matching is done on the path relative to the approved root, on each
path segment, and on the file name.
"""
from __future__ import annotations

import fnmatch
import re

DEFAULT_EXCLUDES = [
    # Secrets and credentials
    ".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks",
    "*.kdbx", "id_rsa*", "id_ed25519*", "id_ecdsa*", "*.ppk",
    "known_hosts", "authorized_keys", "credentials", "credentials.*",
    ".netrc", ".pgpass", ".htpasswd", "secrets", ".password-store",
    # Tool credentials and profiles
    ".ssh", ".gnupg", ".aws", ".kube", ".azure", ".docker",
    ".mozilla", ".config/google-chrome", ".config/chromium", ".config/BraveSoftware",
    # Caches, dependencies, VCS internals
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv",
    ".cache", ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox",
    ".npm", ".cargo", ".local",
    # Databases and archives (may hold secrets; also large binaries)
    "*.sqlite", "*.sqlite3", "*.db", "*.db-wal", "*.db-shm",
    # Editor temp files and OS noise
    "*.swp", "*.swo", "*~", ".DS_Store", "Thumbs.db", "*.tmp", "*.pyc",
]

TEXT_EXT = {
    ".md", ".markdown", ".txt", ".rst", ".adoc",
    ".yaml", ".yml", ".json", ".toml", ".ini", ".cfg", ".conf", ".service", ".env.example",
    ".sh", ".bash", ".zsh", ".fish",
    ".py", ".go", ".js", ".ts", ".tsx", ".jsx", ".rs", ".c", ".h", ".cpp", ".hpp",
    ".java", ".rb", ".php", ".html", ".css", ".scss", ".sql", ".xml", ".csv",
    ".nix", ".tf", ".hcl",
}
TEXT_NAMES = {
    "dockerfile", "makefile", "readme", "license", "changelog", "agents.md",
    "claude.md", ".gitignore", ".dockerignore", ".editorconfig",
}

LANGUAGE_BY_EXT = {
    ".md": "markdown", ".markdown": "markdown", ".txt": "text", ".rst": "rst",
    ".yaml": "yaml", ".yml": "yaml", ".json": "json", ".toml": "toml",
    ".ini": "ini", ".cfg": "ini", ".conf": "ini", ".service": "ini",
    ".py": "python", ".go": "go", ".js": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".jsx": "javascript", ".rs": "rust", ".c": "c", ".h": "c",
    ".cpp": "cpp", ".hpp": "cpp", ".java": "java", ".rb": "ruby", ".php": "php",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell", ".fish": "shell",
    ".sql": "sql", ".html": "html", ".css": "css", ".xml": "xml", ".csv": "csv",
}


def is_excluded(rel_path: str, extra: list[str] | None = None) -> bool:
    """True when the relative path matches a sensitive or ignored pattern."""
    rel = rel_path.replace("\\", "/").strip("/")
    parts = [p for p in rel.split("/") if p]
    if not parts:
        return True
    name = parts[-1]
    patterns = DEFAULT_EXCLUDES + list(extra or [])
    for pat in patterns:
        if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(name, pat):
            return True
        if any(fnmatch.fnmatch(seg, pat) for seg in parts):
            return True
    return False


def is_text_file(rel_path: str) -> bool:
    """True when the connector should send file content for indexing."""
    name = rel_path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name in TEXT_NAMES or name.startswith("readme") or name.startswith("dockerfile"):
        return True
    ext = "." + name.rsplit(".", 1)[-1] if "." in name else ""
    return ext in TEXT_EXT


SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(
        r"(?i)(?:master_key|api_key|apikey|password|secret|token|passwd)"
        r"\s*[:=]\s*[\"']?(?!os\.environ|\$|env\.|\{\{|<|\*)[A-Za-z0-9_\-+/=]{12,}"
    ),
]


def contains_secret(text: str) -> bool:
    """True when text looks like it contains a literal credential or key."""
    for pattern in SECRET_PATTERNS:
        if pattern.search(text):
            return True
    return False


def guess_language(rel_path: str) -> str | None:
    name = rel_path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name in ("dockerfile", "makefile"):
        return name
    if "." not in name:
        return None
    return LANGUAGE_BY_EXT.get("." + name.rsplit(".", 1)[-1])
