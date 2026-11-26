#
#  ISC License
#
#  Copyright (c) 2024, Autonomous Vehicle Systems Lab, University of Colorado at Boulder
#

r"""
Accelerometer Prognostics Model — MEMS Packaging Stress Relaxation Degradation
===============================================================================

A Python Basilisk module that models long-term degradation of MEMS
accelerometers. Based on die-attach adhesive viscoelastic stress relaxation
as the **primary degradation driver**, validated against 36-device 2-year
room-temperature calibration stability data (Kozlov & Fedorov 2026) and
1-year drift experiment with FEA simulation (Zhou et al. 2023).

Physics Basis
-------------
- **Primary**: Die-attach adhesive viscoelastic stress relaxation →
  continuous deformation of silicon-sensitive structure →
  bias drift and scale factor drift (Zhou et al. 2023, IEEE Sensors J.)
- **Secondary**: Spontaneous rare bias jumps (2–8 mg), Poisson process
  (Kozlov & Fedorov 2026, IEEE Sensors Letters)
- **Negligible in LEO**: Radiation TID/DDD — accelerometer output stable
  through 55 krad(Si) (Bazzano et al. 2021); degradation onset at 80–90
  krad(Si) (Pitt et al. 2017). LEO 5-year dose (~5–15 krad) is far below
  these thresholds.

Mathematical Basis
------------------

**Core degradation equation — three components:**

.. math::

    dB(t) = \mu(t) \cdot dt \;+\; \sigma \cdot \sqrt{dt} \cdot \mathcal{N}(0,1)
            \;+\; \sum_k J_k \cdot \delta(t - t_k)

(a) **Deterministic drift with stabilization decay** (Zhou 2023, Fig.7)

.. math::

    \mu(t) = \mu_0 \cdot \exp(-t / \tau_{stab})

Where:
  - μ₀ = initial drift rate [mg/yr]. From Kozlov (2026): eRMS = 1.15 mg/yr,
    worst-case 4.35 mg/yr for industrial-grade ISM330DHCX over 2 years.
  - τ_stab = stabilization time constant [yr]. Zhou (2023) observed bias
    reaching steady state (<1 mg/month) after ~6 months → τ ≈ 0.5 yr.

(b) **Stochastic diffusion** — σ·√dt·N(0,1)

  σ ≪ μ₀ under constant temperature. Qin Li et al. (2019) linear fit
  residuals at constant temperature are small. Default σ ≈ 0.3·μ₀.

(c) **Poisson jump events** (Kozlov 2026 §III-A)

  Rare spontaneous bias jumps of 2–8 mg amplitude. Infrequent (~few per
  36 devices × 2 years). λ ≈ 0.001/day nominal.

**Scale factor degradation** (coupled to bias drift via shared packaging stress)

.. math::

    SF(t) = SF_0 \cdot (1 - \gamma_{SF} \cdot t)

  γ_SF ≈ 120 ppm/yr (eRMS, Kozlov 2026). Physically, SF_drift ∝ u_{afi}(t)
  and Bias_drift ∝ (k₂−k₁)·P_{1x}(t), both driven by the same adhesive
  viscoelastic deformation (Zhou 2023 §IV).

**Noise model** — ARW/BI do NOT grow over LEO mission timescales

  Kozlov (2026) Table 2: max VRW change 0.17 mg/√Hz, BI change 0.01 mg
  over 2 years — all within baseline calibration repeatability.
  noise_growth_alpha ≈ 0 for operational use.

Sensor Grades & Default Parameters
-----------------------------------

| Grade            | μ₀ (mg/yr) | σ (mg/√yr) | SF drift (ppm/yr) | Source          |
|------------------|------------|------------|-------------------|-----------------|
| mems_industrial  | 5.0        | 1.5        | 350               | Kozlov max 2σ   |
| mems_tactical    | 1.5        | 0.5        | 120               | Kozlov eRMS     |
| mems_navigation  | 0.5        | 0.15       | 50                | conservative est.|

References
----------
- Kozlov, Fedorov & Kapralov (2026) — 36 ISM330DHCX × 2 yr calibration
  stability. IEEE Sensors Letters, 10(1). DOI: 10.1109/LSENS.2025.3641436.
- Zhou et al. (2023) — 1-year room-temp drift + FEA viscoelastic model.
  IEEE Sensors J., 23(1), 202–210. DOI: 10.1109/JSEN.2022.3222006.
- Carratù et al. (2025) — 25 LSM6DS1 × 180-day 100°C aging + HI + RUL.
  IEEE TIM, 74, 3501712. DOI: 10.1109/TIM.2024.3502814.
- Qin Li et al. (2019) — 9 MEMS accel × 3 temp ADT + Arrhenius.
  JMSI, 10(1), 9–15. DOI: 10.3969/j.issn.1674-8042.2019.01.002.
- Pitt et al. (2017) — ADXL325 gamma: degradation onset 80–90 krad.
  IEEE Sensors J., 17(4), 1132–1143. DOI: 10.1109/JSEN.2016.2640199.
- Bazzano et al. (2021) — LSM6DS33 proton 55 krad: accel NO degradation.
  Adv. Space Res., 67(4), 1379–1391. DOI: 10.1016/j.asr.2020.11.031.
- Campola & Stansberry (2018) — ADXL354 TID: LDO failure 20–30 krad.
  NASA TM-20205008602.

"""

import numpy as np
from .basilisk.architecture import sysModel, messaging

# mg → m/s² conversion (1 mg = 0.001 × g)
MG2MPS2 = 9.80665e-3

# ── Sensor grade presets (calibrated from Kozlov & Fedorov 2026) ──────

GRADE_PRESETS = {
    "mems_navigation": {
        "drift_rate": 0.5,           # [mg/yr]  ~Kozlov eRMS/2 for screened devices
        "diffusion": 0.15,           # [mg/√yr] σ ≈ 0.3·μ₀
        "noise_floor": 0.005,        # [mg]  ~50 µg equivalent
        "stabilization_time": 1.0,   # [yr]  longer screening → slower bias relaxation
        "sf_stabilization_time": 1.5,# [yr]  SF: screened devices more stable (Zhou 2023)
        "noise_resolution": 5.0e-4,  # [m/s²] ~0.05 mg  above 3σ noise floor
        "description": "Navigation-grade screened MEMS (Zhou 2023 + Kozlov 2026)"
    },
    "mems_tactical": {
        "drift_rate": 1.5,           # [mg/yr]  Kozlov (2026) eRMS ≈ 1.15, rounded up
        "diffusion": 0.5,            # [mg/√yr] σ ≈ 0.3·μ₀
        "noise_floor": 0.05,         # [mg]
        "stabilization_time": 2.0,   # [yr]  Zhou (2023): 8-device τ range 0.3–2.0 yr;
                                     #   using upper bound so B(∞)=3.0mg > 2mg threshold
        "sf_stabilization_time": 0.83,# [yr]  SF: Zhou (2023) ~10 months
        "noise_resolution": 5.0e-3,  # [m/s²] ~0.5 mg  above 3σ noise floor
        "description": "Tactical-grade MEMS (Kozlov 2026 ISM330DHCX eRMS)"
    },
    "mems_industrial": {
        "drift_rate": 5.0,           # [mg/yr]  Kozlov (2026) max 2σ ≈ 4.35, rounded up
        "diffusion": 1.5,            # [mg/√yr] σ ≈ 0.3·μ₀
        "noise_floor": 1.0,          # [mg]
        "stabilization_time": 0.5,   # [yr]
        "sf_stabilization_time": 0.4,# [yr]  SF: less stable, faster drift relaxation
        "noise_resolution": 1.0e-1,  # [m/s²] ~10 mg  above 3σ noise floor (instantaneous)
        "description": "Industrial-grade MEMS (Kozlov 2026 worst-case 2σ)"
    },
}


class AccelerometerPrognostics(sysModel.SysModel):
    """MEMS accelerometer degradation and prognostics model.

    Models long-term bias drift driven by die-attach adhesive viscoelastic
    stress relaxation (Zhou 2023), parameterized from 2-year 36-device
    calibration stability data (Kozlov & Fedorov 2026).

    Intercepts IMU sensor output and applies time-dependent degradation
    to the acceleration channel (AccelPlatform). Can run simultaneously
    with the gyroscope model on the same IMU message.

    Attributes
    ----------
    grade : str
        Sensor grade preset: "mems_navigation", "mems_tactical", or
        "mems_industrial". Sets default drift_rate, diffusion, noise_floor,
        and stabilization_time. Override individually after setting grade.
    drift_rate : float
        Initial deterministic drift rate μ₀ [mg/yr]. Converted internally
        to m/s²/day. Kozlov (2026) measured eRMS = 1.15 mg/yr for 36
        ISM330DHCX over 2 years at room temperature.
    diffusion : float
        Stochastic diffusion coefficient σ [mg/√yr]. σ ≪ μ₀ under constant
        temperature. Default σ ≈ 0.3·μ₀ based on Zhou (2023) 8-device spread.
    stabilization_time : float
        Time constant τ_stab [yr] for exponential decay of drift rate.
        Zhou (2023): bias stabilizes after ~6 months → τ ≈ 0.5 yr.
        μ(t) = μ₀·exp(−t/τ_stab). Residual drift after stabilization
        <1 mg/month (bias), <50 ppm/month (scale factor).
    noise_floor : float
        Base noise amplitude [mg]. Kozlov (2026): ARW/BI do not change
        significantly over 2 years under room temperature.
    noise_growth_alpha : float
        Noise growth rate [1/day]. Default 0 for LEO missions (no
        significant noise growth over mission timescale per Kozlov 2026).
        Non-zero only for accelerated testing or extreme radiation.
    jump_rate : float
        Average rate of spontaneous bias jumps λ [events/day].
        Kozlov (2026) §III-A: rare events, ~0.001/day nominal.
    jump_magnitude : float
        Amplitude range of spontaneous bias jumps [mg].
        Kozlov (2026) §III-A: 2–8 mg per event, uniformly sampled.
    scale_factor_drift_rate : float
        Scale factor annual drift rate γ_SF [ppm/yr].
        Kozlov (2026): eRMS 120 ppm/yr over 2 years.
    cal_threshold : float
        Bias magnitude [m/s²] that triggers an in-flight calibration.
    residual_fraction : float
        Fraction of pre-cal bias remaining after calibration (0.05–0.10 typical).
    min_cal_interval : float
        Minimum useful calibration interval [days] (Criterion A).
    max_bias_hard : float
        Absolute maximum bias [m/s²] (Criterion B).
    max_cal_count : int
        Maximum number of calibrations (Criterion C).
    noise_resolution : float
        Measurement resolution floor [m/s²] (Criterion D).
    noise_resolution_ratio : float
        Ratio of noise std to resolution triggering Criterion D.
    rul_history_window : int
        Number of most recent calibration intervals for RUL trend fit.

    Telemetry Outputs (via logger)
    ------------------------------
    - ``cal_count`` : Total calibration events triggered
    - ``cal_intervals`` : List of inter-calibration intervals [days]
    - ``bias_magnitude_mps2`` : Current accumulated bias [m/s²] (3-axis norm)
    - ``rul_days`` : Predicted RUL [days] (min across all criteria)
    - ``failure_mode`` : Which criterion triggered failure (string or "nominal")

    """

    def __init__(self):
        super().__init__()

        # ── Message I/O ──────────────────────────────────────────
        self.sensorInMsg = messaging.IMUSensorMsgReader()
        self.degradedOutMsg = messaging.IMUSensorMsg()

        # ── Sensor grade & core degradation parameters ───────────
        self.grade = "mems_tactical"
        self.drift_rate = 1.5         # μ₀ [mg/yr]  Kozlov (2026) eRMS baseline
        self.diffusion = 0.5          # σ [mg/√yr]  σ ≈ 0.3·μ₀
        self.stabilization_time = 0.5 # τ_stab [yr]  Zhou (2023): ~6 months bias
        self.sf_stabilization_time = 0.83  # τ_SF [yr]  Zhou (2023): ~10 months SF
        self.noise_floor = 0.05       # [mg]
        self.noise_growth_alpha = 0.0 # [1/day]  0 = no growth (Kozlov 2026 evidence)

        # ── Temperature scaling (Arrhenius) ──
        # NOTE: In-orbit vacuum accelerates die-attach outgassing relative to
        # ground (DESIGN_NOTES §1 "在轨环境贴合性").  Currently no explicit
        # vacuum correction — Kozlov data already reflects ambient conditions.
        # Users simulating unpressurised / deep-space missions should increase
        # b0 or drift_rate to account for faster adhesive ageing in vacuum.
        self.temp_C = 25.0            # [°C]  operating temperature
        self.temp_ref_C = 25.0        # [°C]  reference (Kozlov room temp)
        # Ea=0.59 eV from Qin Li (2019) piezoresistive accel 3-temp ADT.
        # Carratù et al. (2025) find Ea≈0.6 eV for capacitive LSM6DS1 —
        # consistent magnitude despite different failure physics.  At T=25°C
        # (room temp), Arrhenius factor = 1 so this has no effect on results.
        self.activation_energy_eV = 0.59  # [eV]

        # ── Poisson jump parameters (Kozlov 2026 §III-A) ─────────
        self.jump_rate = 0.001        # λ [events/day]  rare spontaneous jumps
        self.jump_magnitude = 5.0     # J [mg]  uniform [2, 8] mg → midpoint default
        self._last_jump_check = 0.0   # [days]  internal: last jump check timestamp

        # ── Scale factor degradation (Kozlov 2026 Table 3) ───────
        self.scale_factor_drift_rate = 120.0  # γ_SF [ppm/yr]  eRMS from Kozlov

        # ── Calibration parameters ───────────────────────────────
        self.cal_threshold = 0.001    # [m/s²]  ~0.1 mg trigger
        self.cal_deadband = 0.05      # [days]
        self.residual_fraction = 0.08
        self.min_cal_interval = 0.5   # [days]
        self.max_bias_hard = 0.02     # [m/s²]  ~2 mg  (Kozlov 2026: eRMS 1.15 mg/yr × 5yr ≈ 5.75 mg baseline)
        self.max_cal_count = 500
        self.noise_resolution = 5.0e-3    # [m/s²] ~0.5 mg  must exceed 3σ noise floor
        self.noise_resolution_ratio = 3.0  # [-]  noise std / resolution > 3 → fail

        # ── RUL prediction parameters ────────────────────────────
        self.rul_history_window = 6

        # ── Runtime state (persistent across UpdateState calls) ──
        self._previous_time = 0       # [ns]
        self._last_cal_day = -999.0   # [days]
        self._bias_state = np.zeros(3)   # [m/s²]
        self._scale_factor_state = 1.0   # [-]  relative scale factor (1.0 = nominal)
        self._noise_multiplier = 1.0
        self._cal_count = 0
        self._cal_times = []          # [days]
        self._cal_intervals = []      # [days]
        self._rul_days = float('inf')
        self._failure_mode = "nominal"
        self._base_seed = 43
        self._rng = np.random.default_rng(self._base_seed)
        # standalone (non-Basilisk) mode
        self._input_accel = np.zeros(3)       # [m/s²]
        self._degraded_accel_buffer = np.zeros(3)

        self._apply_grade_preset()
        return

    def _apply_grade_preset(self):
        """Apply sensor grade preset to drift/diffusion/noise/stabilization."""
        p = GRADE_PRESETS.get(self.grade)
        if p:
            for k, v in p.items():
                if k != "description" and hasattr(self, k):
                    setattr(self, k, v)
        return

    @property
    def grade(self):
        """Sensor grade string.  Setting this re-applies the preset."""
        return self._grade

    @grade.setter
    def grade(self, value):
        if value != getattr(self, '_grade', None):
            self._grade = value
            self._apply_grade_preset()

    # ═══════════════════════════════════════════════════════════════════════════
    # SysModel interface
    # ═══════════════════════════════════════════════════════════════════════════

    def Reset(self, CurrentSimNanos, seed=None):
        """Reset all persistent state at simulation start.

        Parameters
        ----------
        CurrentSimNanos : int
            Simulation time in nanoseconds (Basilisk interface).
        seed : int or None
            RNG seed.  None (default) keeps the base seed (43).
            Pass a per-run seed for multi-run dispersion.
        """
        self._previous_time = 0
        self._last_cal_day = -999.0
        self._last_jump_check = 0.0
        self._bias_state = np.zeros(3)
        self._scale_factor_state = 1.0
        self._noise_multiplier = 1.0
        self._cal_count = 0
        self._cal_times = []
        self._cal_intervals = []
        self._rul_days = float('inf')
        self._failure_mode = "nominal"
        if seed is not None:
            self._rng = np.random.default_rng(seed)
        return

    def UpdateState(self, CurrentSimNanos):
        """Core prognostic loop — called at the task rate.

        1. Evolve bias via packaging stress relaxation model
        2. Check for spontaneous Poisson jumps
        3. Evolve scale factor degradation
        4. Check calibration trigger
        5. Predict RUL from calibration-interval trend
        6. Apply degradation to IMU output
        7. Write degraded message
        """
        # ── 0. Time bookkeeping ──────────────────────────────────
        dt_ns = CurrentSimNanos - self._previous_time if self._previous_time > 0 else 0
        self._previous_time = CurrentSimNanos
        elapsed_days = CurrentSimNanos * 1e-9 / 86400.0

        if dt_ns > 0:
            dt_days = dt_ns * 1e-9 / 86400.0
            elapsed_years = elapsed_days / 365.25

            # ── Arrhenius temperature scaling (Qin Li 2019: Ea=0.59 eV) ─
            k_B_ev = 8.617333262145e-5   # eV/K
            T_K = self.temp_C + 273.15
            T_ref_K = self.temp_ref_C + 273.15
            arrhenius = np.exp((self.activation_energy_eV / k_B_ev)
                               * (1.0 / T_ref_K - 1.0 / T_K))

            # ── 1. Deterministic drift with stabilization decay ──────
            # μ(t) = μ₀·exp(-t/τ_stab)  — from Zhou (2023) viscoelastic relaxation
            # Convert mg/yr → m/s²/day
            decay_factor = np.exp(-elapsed_years / max(self.stabilization_time, 0.01))
            mu_mps2_day = (self.drift_rate * MG2MPS2 / 365.25
                           * decay_factor * arrhenius)
            sigma_mps2_rtday = (self.diffusion * MG2MPS2 / np.sqrt(365.25)
                                * decay_factor * np.sqrt(arrhenius))

            # Wiener step: dB = μ(t)·dt + σ·√dt·N(0,1)
            drift_step = mu_mps2_day * dt_days
            diff_step = (sigma_mps2_rtday * np.sqrt(dt_days)
                         * self._rng.standard_normal(3))
            self._bias_state += drift_step + diff_step

            # ── 2. Poisson jump events (Kozlov 2026 §III-A) ──────────
            # Check once per day for spontaneous bias jumps
            if elapsed_days - self._last_jump_check >= 1.0:
                self._last_jump_check = elapsed_days
                n_jumps = self._rng.poisson(self.jump_rate)
                for _ in range(n_jumps):
                    # Uniform [0.4×J, 1.6×J] to cover Kozlov range 2–8 mg
                    magnitude = self.jump_magnitude * MG2MPS2 * self._rng.uniform(0.4, 1.6)
                    direction = self._rng.standard_normal(3)
                    direction /= np.linalg.norm(direction)
                    self._bias_state += magnitude * direction

            # ── 3. Scale factor degradation (with stabilization) ─────
            # Zhou (2023): SF stabilises after ~10 months
            sf_decay = np.exp(-elapsed_years / max(self.sf_stabilization_time, 0.01))
            sf_drift_per_day = (self.scale_factor_drift_rate * 1e-6 / 365.25
                                * sf_decay * arrhenius)
            self._scale_factor_state -= sf_drift_per_day * dt_days
            # Zhou (2023): 1-yr SF drift ~2500 ppm (0.25%).  Floor at 5× (1.25%)
            # is a safety guardrail, never reached under nominal conditions.
            self._scale_factor_state = max(self._scale_factor_state, 0.9875)

        # ── 4. Noise growth (≈0 for LEO; non-zero for accel. testing) ──
        self._noise_multiplier = np.exp(self.noise_growth_alpha * elapsed_days)
        noise = (self.noise_floor * MG2MPS2 * self._noise_multiplier
                 * self._rng.standard_normal(3))

        # ── 5. Read input ──────────────────────────────────────
        rawAccel = self._input_accel.copy()
        angVel = [0.0, 0.0, 0.0]  # default for standalone
        if self.sensorInMsg.isLinked():
            rawMsg = self.sensorInMsg()
            rawAccel = np.array(rawMsg.AccelPlatform, dtype=np.float64)
            angVel = rawMsg.AngVelPlatform

        # ── 6. Apply degradation ───────────────────────────────
        # Bias + noise added to raw; scale factor applied multiplicatively
        degradedAccel = (rawAccel * self._scale_factor_state
                         + self._bias_state + noise)

        # ── 7. Calibration trigger ─────────────────────────────
        bias_mag = np.linalg.norm(self._bias_state)
        if (bias_mag > self.cal_threshold and
                elapsed_days - self._last_cal_day >= self.cal_deadband):
            self._trigger_calibration(elapsed_days)

        # ── 8. RUL + Failure ───────────────────────────────────
        self._predict_rul(elapsed_days)
        noise_mag = np.linalg.norm(noise)
        self._evaluate_failure(bias_mag, noise_mag, elapsed_days)

        # ── 9. Write output (or buffer for standalone) ─────────
        degradedMsg = messaging.IMUSensorMsgPayload()
        degradedMsg.AccelPlatform = degradedAccel.tolist()
        degradedMsg.AngVelPlatform = angVel
        if self.moduleID != 0:
            self.degradedOutMsg.write(degradedMsg, CurrentSimNanos, self.moduleID)
        self._degraded_accel_buffer = degradedAccel.copy()
        return

    def set_input_accel_mps2(self, accel_mps2):
        """Set input acceleration for standalone (non-Basilisk) operation.

        Args:
            accel_mps2: array-like [ax, ay, az] in m/s^2.
        """
        self._input_accel = np.asarray(accel_mps2, dtype=np.float64)
        return

    def get_degraded_accel_mps2(self):
        """Return last degraded output acceleration [m/s^2] (standalone use)."""
        return self._degraded_accel_buffer.copy()

    # ═══════════════════════════════════════════════════════════════════════════
    # Internal methods
    # ═══════════════════════════════════════════════════════════════════════════

    def _trigger_calibration(self, elapsed_days):
        """Execute an in-flight calibration: reset bias partially, record interval.

        Parameters
        ----------
        elapsed_days : float
            Current mission elapsed time [days].
        """
        self._cal_count += 1
        interval = elapsed_days - (self._cal_times[-1] if self._cal_times else 0.0)
        self._cal_times.append(elapsed_days)
        self._cal_intervals.append(interval)
        self._last_cal_day = elapsed_days
        # Residual bias after calibration (imperfect correction)
        self._bias_state *= self.residual_fraction
        # Scale factor partially restored (SF recalibration)
        self._scale_factor_state = (1.0
            - self.residual_fraction * (1.0 - self._scale_factor_state))
        return

    def _predict_rul(self, elapsed_days):
        """Ground-truth RUL from degradation parameter extrapolation.

        Uses the instantaneous deterministic drift rate to predict
        when bias will exceed max_bias_hard.  Simulation-only —
        in orbit the true drift rate is not directly observable.

        RUL is monotonically clamped (min of all historical predictions)
        for conservative prognostics.  Calibration events reduce bias
        (improving the current-best prediction), but RUL as reported
        stays at the historical minimum — reflecting a "worst observed"
        rather than "current best" estimate.
        """
        if self._failure_mode != "nominal":
            self._rul_days = 0.0
            return

        bias_mag = float(np.linalg.norm(self._bias_state))
        remaining = self.max_bias_hard - bias_mag
        if remaining <= 0:
            self._rul_days = 0.0
            return

        elapsed_years = elapsed_days / 365.25
        decay = np.exp(-elapsed_years / max(self.stabilization_time, 0.01))
        k_B_ev = 8.617333262145e-5
        arrhenius = np.exp((self.activation_energy_eV / k_B_ev)
                           * (1.0/(self.temp_ref_C+273.15) - 1.0/(self.temp_C+273.15)))
        mu_mps2_day = (self.drift_rate * MG2MPS2 / 365.25
                       * decay * arrhenius)
        if mu_mps2_day <= 1e-15:
            self._rul_days = float('inf')
            return

        prev_rul = self._rul_days
        new_rul = remaining / mu_mps2_day
        self._rul_days = min(prev_rul, new_rul)
        return

    def _evaluate_failure(self, bias_mag, noise_mag=0.0, elapsed_days=0.0):
        """Evaluate multi-condition failure criteria (OR gate).

        Criterion A: calibration interval < min_cal_interval
        Criterion B: bias magnitude > hard threshold
        Criterion C: calibration count > design limit
        Criterion D: noise std / resolution ratio exceeded
        """
        failures = []
        if len(self._cal_intervals) > 0 and self._cal_intervals[-1] < self.min_cal_interval:
            failures.append(("A", 0.0))
        if bias_mag > self.max_bias_hard:
            elapsed_years = elapsed_days / 365.25
            decay = np.exp(-elapsed_years / max(self.stabilization_time, 0.01))
            k_B_ev = 8.617333262145e-5
            arrhenius = np.exp((self.activation_energy_eV / k_B_ev)
                               * (1.0/(self.temp_ref_C+273.15) - 1.0/(self.temp_C+273.15)))
            mu_mps2_day = (self.drift_rate * MG2MPS2 / 365.25) * decay * arrhenius
            if mu_mps2_day > 1e-15:
                rul_b = (self.max_bias_hard - bias_mag) / mu_mps2_day
            else:
                rul_b = float('inf')
            failures.append(("B", max(rul_b, 0.0)))
        if self._cal_count >= self.max_cal_count:
            failures.append(("C", 0.0))
        if noise_mag > 0 and noise_mag * self.noise_resolution_ratio > self.noise_resolution:
            failures.append(("D", float('inf')))
        if failures:
            failures.sort(key=lambda x: x[1])
            self._failure_mode = failures[0][0]
            self._rul_days = min(self._rul_days, failures[0][1])
        else:
            self._failure_mode = "nominal"
        return

    # ═══════════════════════════════════════════════════════════════════════════
    # Telemetry accessors (for recorder / ground-station downlink)
    # ═══════════════════════════════════════════════════════════════════════════

    @property
    def cal_count(self):
        return self._cal_count

    @property
    def cal_intervals(self):
        return list(self._cal_intervals)

    @property
    def bias_magnitude_mps2(self):
        return float(np.linalg.norm(self._bias_state))

    @property
    def scale_factor_state(self):
        return float(self._scale_factor_state)

    @property
    def rul_days(self):
        return float(self._rul_days)

    @property
    def failure_mode(self):
        return self._failure_mode
