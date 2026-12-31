"""Compare packet skipping to sequential decode in the same offline AAC fixture."""

import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from resonance import engine
from resonance.bili_buffer import GrowingFile
from tests.test_audio_io import first_blocks, make_dash


def benchmark(root):
    full, preview = root / "full.mp4", root / "prefix.mp4"
    make_dash(full, seconds=230)
    raw = full.read_bytes()
    preview.write_bytes(raw[:-208 * 1024])
    buffer = GrowingFile(preview, duration=230)
    buffer.advance(preview.stat().st_size, len(raw))

    def measure(offset, decoder):
        samples = []
        with patch.object(engine, "decode_progressive", decoder):
            for _ in range(7):
                begin = perf_counter()
                blocks = first_blocks(preview, offset)
                samples.append((perf_counter() - begin) * 1000)
        return median(samples), blocks

    try:
        print("AAC-LC 48 kHz -> 44.1 kHz, first 14 PCM blocks (7-run median, buffered prefix only)")
        for offset in (5.44, 25.38, 115.871, 210.037):
            expected = first_blocks(full, offset)
            old, _ = measure(offset, lambda c, s, t: c.decode(s))
            new, actual = measure(offset, engine.decode_progressive)
            np.testing.assert_array_equal(actual, expected)
            print(f"{offset:.3f}s: full decode {old:.2f}ms, skip {new:.2f}ms. Matches indexed seek.")
    finally:
        buffer.finish(failed=True)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        benchmark(Path(folder))
