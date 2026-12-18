# -*- coding: utf-8 -*-
"""Copy the current user data into ``defaults/`` for first-run seeding.

The installer ships a snapshot of the user's existing bot configuration,
prompts, memories and conversation data so the new desktop app starts with the
same setup.  On first launch the app copies these files once into
``%LOCALAPPDATA%\\WeChatBot`` and never overwrites existing data afterwards.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULTS = ROOT / "defaults"

ITEMS = (
    "config.py",
    "prompts",
    "emojis",
    "CoreMemory",
    "Memory_Temp",
    "forum_data",
    "recurring_reminders.json",
    "chat_contexts.json",
    "user_timers.json",
)

# Never seed transient/dev artifacts.
IGNORE = shutil.ignore_patterns(
    "*.lock", "*.tmp", "*.bak", "*.corrupt-*", ".DS_Store", "Thumbs.db", "__pycache__"
)


def main() -> int:
    if DEFAULTS.exists():
        shutil.rmtree(DEFAULTS)
    DEFAULTS.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for name in ITEMS:
        src = ROOT / name
        if not src.exists():
            continue
        dst = DEFAULTS / name
        if src.is_dir():
            shutil.copytree(src, dst, ignore=IGNORE)
        else:
            shutil.copy2(src, dst)
        copied.append(name)
    print("Seeded defaults from:", ", ".join(copied))
    if "config.py" not in copied:
        print("ERROR: config.py is required", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
