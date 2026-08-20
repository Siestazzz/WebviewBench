from __future__ import annotations

from pathlib import Path


class PromptError(RuntimeError):
    pass


def load_prompt(project_root: Path, template: str, **fields: object) -> str:
    """Render prompts/<template>.md with {{field}} placeholder substitution."""
    path = project_root / "prompts" / f"{template}.md"
    try:
        template = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PromptError(f"prompt file is missing or unreadable: {path}") from exc
    for key, value in fields.items():
        template = template.replace("{{" + key + "}}", str(value))
    return template
