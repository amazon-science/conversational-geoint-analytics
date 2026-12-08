"""FFT periodicity detector — deployed as a stateless compute function.

Accepts a time series signal array and returns the dominant period in hours.
Used by test_deploy_compute.py integration tests.
"""

import numpy as np


def predict(payload):
    """Detect dominant frequency in a signal via FFT."""
    signal = np.array(payload["signal"], dtype=float)
    n = len(signal)
    if n < 4:
        return {"predictions": [{"dominant_period": None, "power": 0.0}]}

    fft_vals = np.fft.rfft(signal)
    power = np.abs(fft_vals) ** 2
    freqs = np.fft.rfftfreq(n, d=payload.get("stride_hours", 1.0))

    # Skip DC component
    freqs, power = freqs[1:], power[1:]
    if len(power) == 0 or power.max() == 0:
        return {"predictions": [{"dominant_period": None, "power": 0.0}]}

    peak_idx = int(np.argmax(power))
    dominant_freq = float(freqs[peak_idx])
    dominant_period = 1.0 / dominant_freq if dominant_freq > 0 else None

    return {
        "predictions": [
            {
                "dominant_period": dominant_period,
                "power": float(power[peak_idx] / power.sum()),
            }
        ]
    }
