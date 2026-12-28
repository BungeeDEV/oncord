# SPDX-License-Identifier: GPL-3.0-or-later
"""macos/oncord starts Phoenix itself. macOS takes DYLD_INSERT_LIBRARIES away from what nohup, env and its other own
programs start, and GitHub's Macs don't show that."""

from pathlib import Path

text = (Path(__file__).resolve().parent.parent / "macos/oncord").read_text(encoding="utf-8")
starts = [ln.strip() for ln in text.splitlines() if '/Contents/MacOS/$NAME" "$@"' in ln]
assert len(starts) == 1 and starts[0].startswith('exec "$COPY/Contents/MacOS/$NAME"'), starts
print("mac start ok")
