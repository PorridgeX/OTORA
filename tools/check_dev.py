"""Offline development checks. No installer, devices or personal library needed."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    checks = [
        ["-m", "pip", "check"],
        ["-m", "unittest", "discover", "-s", "tests", "-q"],
        ["tools/pure_mode_check.py"],
        ["tools/ui_state_check.py"],
        ["tools/layouts_check.py"],
        ["tools/artist_tabs_check.py"],
        ["tools/queue_check.py"],
        ["tools/smart_mix_check.py"],
        ["tools/backup_check.py"],
        ["tools/lyric_activity_check.py"],
        ["tools/print_check.py"],
        ["tools/karaoke_check.py"],
        ["tools/cloud_translation_check.py"],
        ["tools/lyrics_check.py"],
        ["tools/liquid_check.py"],
        ["tools/pulse_check.py"],
        ["tools/pulse_switch_check.py"],
        ["tools/seek_glow_check.py"],
        ["tools/pause_lights_check.py"],
    ]
    for args in checks:
        print("Running", *args, flush=True)
        result = subprocess.run([sys.executable, "-B", *args], cwd=ROOT, check=False)
        if result.returncode:
            return result.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
