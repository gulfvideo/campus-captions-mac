"""Which recognition options the relay may change while capture runs.

Kept apart from capture/__main__.py, which imports the audio stack, so the
check can be imported (and tested) anywhere.
"""

from __future__ import annotations

import re

# The only recognition options a relay may change at run time. The relay's
# own allow-list (relay/server.py BACKEND_OPTIONS) is enforced on the sending
# side, but the capture client must not trust that: whatever answers on the
# relay socket could send mock_script, whisper_model_dir or any other key and
# turn the mock backend into a reader of local files.
WHISPER_COMPUTE = ("int8", "int8_float16", "float16", "float32")


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


RUNTIME_OPTIONS = {
    "whisper_compute_type": lambda v: v in WHISPER_COMPUTE,
    "whisper_interim_interval": lambda v: _is_number(v) and 0.2 <= v <= 5.0,
    "whisper_silence_commit": lambda v: _is_number(v) and 0.2 <= v <= 5.0,
    "locale": lambda v: isinstance(v, str) and bool(
        re.fullmatch(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*", v)),
}


def clean_backend_options(options: dict) -> dict:
    """Keep only known run-time options with valid values; drop the rest."""
    if not isinstance(options, dict):
        return {}
    kept = {k: v for k, v in options.items()
            if k in RUNTIME_OPTIONS and RUNTIME_OPTIONS[k](v)}
    dropped = sorted(set(options) - set(kept))
    if dropped:
        print(f"[capture] ignored recognition options: {', '.join(map(str, dropped))[:200]}")
    return kept
