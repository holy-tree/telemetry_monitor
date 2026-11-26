"""
Coloured noise models for MEMS inertial sensors.

Generates noise with correct Allan variance structure:
  - VRW/ARW: white noise → τ^(-1/2) slope
  - BI: 1/f flicker → τ^0 flat bottom
  - RRW: rate random walk → τ^(+1/2) slope

Parameters from Kozlov (2026) Table 2 + Wang (2025) for star trackers.

Usage:
    noise = MEMSNoiseModel(vrw=0.17, bi=0.01, rrw=0.0, fs_hz=104.0)
    samples = noise.generate(n_samples, axis=3)  # (n, 3) array
"""
import numpy as np


class MEMSNoiseModel:
    """Coloured noise generator with Allan variance structure.

    Parameters
    ----------
    vrw : float
        Velocity Random Walk [mg/√Hz] (accel) or Angular Random Walk [°/h/√Hz] (gyro).
        Kozlov (2026) Table 2: accel VRW max 0.17 mg/√Hz, gyro ARW max 2.5 °/h/√Hz.
    bi : float
        Bias Instability [mg] (accel) or [°/h] (gyro).
        Kozlov (2026) Table 2: accel BI max 0.01 mg, gyro BI max 3.2 °/h.
    rrw : float
        Rate Random Walk [mg/√hr] or [°/h/√hr].  Default 0 (LEO negligible).
    fs_hz : float
        Sampling frequency [Hz].
    tau_bi : float
        BI correlation time [s].  Default 100s (typical MEMS 1/f corner).
    """

    def __init__(self, vrw=0.17, bi=0.01, rrw=0.0, fs_hz=104.0,
                 tau_bi=100.0):
        self.vrw = vrw
        self.bi = bi
        self.rrw = rrw
        self.fs_hz = fs_hz
        self.dt = 1.0 / fs_hz
        self.tau_bi = tau_bi
        self._bi_state = None   # Gauss-Markov state (per-axis)
        self._rrw_state = None  # integrated random walk state (per-axis)

    def reset(self, seed=None):
        """Reset internal Markov states."""
        rng = np.random.default_rng(seed) if seed is not None else np.random
        self._bi_state = None
        self._rrw_state = None
        self._rng = rng

    def generate(self, n_samples, n_axis=3):
        """Generate n_samples of coloured noise for n_axis channels.

        Returns
        -------
        noise : ndarray (n_samples, n_axis)
        """
        rng = self._rng if hasattr(self, '_rng') else np.random

        # VRW/ARW: white noise, σ_vrw / √dt
        vrw_std = self.vrw / np.sqrt(self.dt)
        vrw_noise = rng.standard_normal((n_samples, n_axis)) * vrw_std

        # BI: first-order Gauss-Markov process
        if self.bi > 0 and self.tau_bi > 0:
            alpha = np.exp(-self.dt / self.tau_bi)
            sigma_bi = self.bi * np.sqrt(1.0 - alpha ** 2)
            bi_noise = np.zeros((n_samples, n_axis))
            if self._bi_state is None:
                self._bi_state = rng.standard_normal(n_axis) * self.bi
            state = self._bi_state.copy()
            for k in range(n_samples):
                state = alpha * state + sigma_bi * rng.standard_normal(n_axis)
                bi_noise[k] = state
            self._bi_state = state
        else:
            bi_noise = np.zeros((n_samples, n_axis))

        # RRW: Wiener process integral
        if self.rrw > 0:
            rrw_step_std = self.rrw * np.sqrt(self.dt / 3600.0)
            rrw_noise = np.zeros((n_samples, n_axis))
            if self._rrw_state is None:
                self._rrw_state = np.zeros(n_axis)
            state = self._rrw_state.copy()
            for k in range(n_samples):
                state = state + rrw_step_std * rng.standard_normal(n_axis)
                rrw_noise[k] = state
            self._rrw_state = state
        else:
            rrw_noise = np.zeros((n_samples, n_axis))

        return vrw_noise + bi_noise + rrw_noise


# ── Sensor-specific noise presets (paper-grounded) ──────────────

NOISE_PRESETS = {
    "accel_tactical": {
        "vrw": 0.17,     # mg/√Hz  Kozlov 2026 Table 2 max
        "bi":  0.01,     # mg      Kozlov 2026 Table 2 max
        "rrw": 0.0,      # LEO negligible
        "fs_hz": 104.0,  # Hz  ISM330DHCX typical ODR
    },
    "accel_carratu": {
        "vrw": 0.126,    # μg/√Hz  LSM6DS1 FXOS8700CQ (design/08)
        "bi":  0.003,    # mg      Kozlov 2026 eRMS
        "rrw": 0.0,
        "fs_hz": 0.04,   # Hz  Carratù (2025) experimental rate
    },
    "gyro_tactical": {
        "vrw": 2.5,      # °/h/√Hz  Kozlov 2026 Table 2 gyro ARW max
        "bi":  3.2,      # °/h     Kozlov 2026 Table 2 gyro BI max
        "rrw": 0.0,
        "fs_hz": 104.0,
    },
    "star_tracker": {
        "vrw": 1.35,     # arcsec  Wang (2025) random noise
        "bi":  0.91,     # arcsec  Wang (2025) LFE
        "rrw": 0.0,
        "fs_hz": 8.0,    # Hz  GF-7 star sensor frequency
    },
    "magnetometer_fgm": {
        "vrw": 0.005,    # nT/√Hz  Timmermann (2025) FGM @1Hz
        "bi":  0.001,    # nT
        "rrw": 0.0,
        "fs_hz": 1.0,
    },
}
