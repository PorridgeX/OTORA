"""Measure command-to-first-PCM callback with silence on the default shared output.

No music, microphone, system setting or user profile is touched. This measures
the engine and the host callback, not speaker or Bluetooth transport latency.
"""

import argparse
import statistics
import sys
import time
import wave
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from resonance.engine import Engine


def wait(condition, engine):
    until = time.perf_counter() + 5
    while not condition():
        session = engine._session
        if session and (session.fault or session.error or session.output_issue):
            raise RuntimeError(session.fault or session.error or session.output_issue)
        if time.perf_counter() > until:
            raise TimeoutError("No PCM callback from output")
        time.sleep(.0005)


def probe(count):
    with TemporaryDirectory() as directory:
        path = Path(directory) / "silence.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((2, 2, 48000, 0, "NONE", ""))
            audio.writeframes(bytes(48000 * 4 * 12))
        engine = Engine()
        engine.configure({"volume": 0})
        rows = {"load": [], "seek": [], "resume": []}
        underflows = 0
        try:
            for i in range(count):
                for action, command in [
                    ("load", lambda: engine.load(path)),
                    ("seek", lambda i=i: engine.seek(1.125 + i % 7)),
                    ("resume", lambda: engine.pause(False)),
                ]:
                    old = engine._session
                    if action == "resume":
                        engine.pause(True)
                        wait(lambda old=old: old.paused and not old.transport and not old.dac_until, engine)
                        time.sleep(.06)
                    before = old.clock[1] if old else 0
                    start = time.perf_counter()
                    command()
                    wait(lambda before=before, old=old: engine._session.clock[1] >
                         (before if old is engine._session else 0), engine)
                    rows[action].append((time.perf_counter() - start) * 1000)
                    time.sleep(.11)
                    if old and old is not engine._session:
                        underflows += old.underruns
            state = engine.transport_status()
            print("rate", state["sampleRate"], "device buffer ms", state["outputLatency"],
                  "underruns", underflows + state["underruns"])
            for key, values in rows.items():
                print(f"{key:7} median {statistics.median(values):.2f} ms  max {max(values):.2f} ms",
                      [round(v, 2) for v in values])
        finally:
            engine.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=10)
    probe(max(1, min(100, parser.parse_args().count)))
