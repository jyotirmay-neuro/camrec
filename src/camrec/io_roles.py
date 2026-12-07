"""Camera line-role validation and safe I/O configuration (plan §6.1–6.2).

The model descriptor supplies electrical limits. A fake rig has an explicit
synthetic I/O model; it never qualifies a physical camera's electrical limits.
"""

from __future__ import annotations

from camrec.errors import ProfileError
from camrec.models import schema as models_schema


def validate(roles: dict[str, str], descriptor, level: str, *, synthetic: bool = False) -> None:
    if not roles:
        return
    if level not in ("L3", "L4") and not synthetic:
        raise ProfileError(f"roles: {descriptor.id} is {level} for sync; line roles need L3 qualification")
    lines = {line.get("name"): line for line in (descriptor.get("io.lines") or [])
             if isinstance(line, dict)}
    used: dict[str, str] = {}
    for role, name in roles.items():
        line = lines.get(name)
        if line is None:
            raise ProfileError(f"roles.{role}: {name!r} is not a line of {descriptor.id}")
        if role not in line.get("allowed_roles", ()):
            raise ProfileError(f"roles.{role}: not allowed on {name}")
        if name in used:
            raise ProfileError(f"roles.{role}: {name} is already assigned to {used[name]}")
        used[name] = role
        if role in models_schema.INPUT_ROLES and not synthetic \
                and not isinstance((line.get("in") or {}).get("v_abs_max"), (int, float)):
            raise ProfileError(f"roles.{role}: {name} has no in.v_abs_max; fill it from the datasheet first")
        if role in models_schema.OUTPUT_ROLES and not synthetic \
                and not isinstance((line.get("out") or {}).get("pullup_v_max"), (int, float)):
            raise ProfileError(f"roles.{role}: {name} has no out.pullup_v_max; fill it from the datasheet first")
