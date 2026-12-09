"""Call-detection probe for auto-record (desktop 0.5.1), for Windows and Linux.

Auto-record starts when a meeting app (Teams, Zoom, Webex, ...) is using the microphone. This
probe runs the desktop app's own detector (apps/desktop/runtime/cos_runtime/autorecord.py) every
2 seconds and prints what it sees, so you can check it on a real computer before building the
release. It records nothing and sends nothing anywhere.

From the repository folder, with Python 3.10+ (no packages needed):

    Windows:  py -3 spikes\\capture\\probe_call_detection.py 120
    Linux:    python3 spikes/capture/probe_call_detection.py 120

During the 2 minutes:
  1. 0:00-0:20  no call open (the line should say "no call");
  2. 0:20-1:20  join a Teams (or Zoom) test call with the microphone on, mute and unmute once;
  3. 1:20-2:00  leave the call (the line should go back to "no call" within a few seconds).
Also try the browser version of Teams or Meet if you use it. Send back the summary at the end.
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps" / "desktop" / "runtime"))

from cos_runtime.autorecord import classify, default_detector  # noqa: E402


def main() -> int:
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 120
    detector = default_detector()
    print(f"Detector: {type(detector).__name__} on {sys.platform}. Checking every 2 s for {seconds} s.")
    seen: dict[str, int] = {}
    call_ticks = ticks = 0
    unknown = 0
    start = time.monotonic()
    while time.monotonic() - start < seconds:
        users = detector.mic_users()
        ticks += 1
        stamp = f"{int(time.monotonic() - start):4d}s"
        if users is None:
            unknown += 1
            print(f"{stamp}  can't tell (the detector isn't available here)")
        else:
            app, browser = classify(users)
            for u in users:
                seen[u] = seen.get(u, 0) + 1
            if app:
                call_ticks += 1
                state = f"CALL: meeting app {app}"
            elif browser:
                state = f"browser {browser} (counts only during a calendar meeting)"
            else:
                state = "no call"
            others = [u for u in users if u not in (app, browser)]
            extra = f"   other programs on the mic: {', '.join(others)}" if others else ""
            print(f"{stamp}  {state}{extra}")
        time.sleep(2)
    print("\nSummary")
    print(f"  checks: {ticks}, a meeting app was on the microphone in {call_ticks}, unknown {unknown}")
    print("  programs seen using the microphone (name: checks):")
    for name, count in sorted(seen.items(), key=lambda kv: -kv[1]) or [("(none)", 0)]:
        print(f"    {name}: {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
