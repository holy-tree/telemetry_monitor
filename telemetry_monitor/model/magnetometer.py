#
#  ISC License
#
#  Copyright (c) 2024, Autonomous Vehicle Systems Lab, University of Colorado at Boulder
#

r"""
Magnetometer Calibration Uncertainty Model — FGM / AMR
=======================================================

A Python Basilisk module that propagates magnetometer calibration
uncertainty over time for space fluxgate (FGM) and AMR magnetometers.

The model reflects the calibration stability behaviour documented in
four peer-reviewed studies of in-flight magnetometer performance:
Cluster 24-year FGM data, GOES-NOP 6-year bias stability, LVICE²
instrument characterisation, and a systematic FGM-vs-AMR noise
comparison.  The consensus finding is that fluxgate offsets are
**temperature-driven, bounded fluctuations** — not an unbounded
Wiener drift — and that after correcting for temperature there is no
measurable long-term drift.

Physics Basis
-------------
- FGM offset drift: **none measurable** after temperature correction
  (Alconcel et al. 2026; 24 yr Cluster data)
- Temperature–offset relation: linear in *both* sensor and electronics
  temperature, axis-dependent coefficients (Alconcel Table 4):
  O_i = a_i + b_i·T_s + c_i·T_e
- Typical FGM temperature coefficients: ~0.1 nT/°C sensor,
  ~0.01 nT/°C electronics
- GOES-NOP bias stability: 1–2 nT over 6 years (Califf et al. 2023)
- AMR offset temp. coeff.: <2 nT/K (Novotny et al. 2024, Table 1)
- Noise floor: FGM 5–12 pT/√Hz @1 Hz, AMR ~250 pT/√Hz @1 Hz
  (Timmermann et al. 2025, Table 1)
- Discrete offset jumps from power-cycling (non-cumulative, ~0.3–0.5 nT)
  observed on Cluster 1 (Alconcel §6.2.1)
- Yaw-flip bias shifts of 3–4 nT on three-axis-stabilised spacecraft
  (Califf §3.2, Table 1)

Calibration uncertainty model
------------------------------
1. Temperature-driven offset : O_i = a_i + b_i·T_s + c_i·T_e + ε_i
   ε_i is a bounded OU process (mean-reverting), *not* an unbounded
   Wiener random walk.
2. Discrete events : Poisson-process power-cycling jumps and scheduled
   yaw-flip bias shifts.
3. Per-axis calibration tracking with axis-dependent precision:
   spin-axis offset ~0.2 nT uncertainty (only determinable during
   solar-wind season); spin-plane offsets ~0.05 nT (per orbit).
4. Fixed noise floor (no growth term — no on-orbit evidence).

References
----------
- Alconcel et al. (2026) JGR Space Physics, 131, e2026JA035179.
  "Long-term trends in the calibration of the Cluster fluxgate
  magnetometer instruments" — 24 yr, 4 s/c, definitive.
- Califf et al. (2023) Earth and Space Science, 10, e2023EA003035.
  "Long-Term Bias Stability of the GOES-NOP Magnetometers" — 6 yr.
- Novotny et al. (2024) "Magnetometry package for LVICE² mission"
  IEEE MetroAeroSpace / CTU Prague — FGM+AMR characterisation.
- Timmermann et al. (2025) Geosci. Instrum., 14, 447.
  "Comparison of noise levels of two magnetometer types …"
"""

import numpy as np
from .basilisk.architecture import sysModel, messaging

# 1 nT = 1e-9 T
NT2T = 1e-9

# ---------------------------------------------------------------------------
# Grade presets — parameters grounded in the four magnetometer papers
# ---------------------------------------------------------------------------
GRADE_PRESETS = {
    "fluxgate_science": {
        # Alconcel 2026 Table 3 (Cluster 2 — cleanest spacecraft)
        "ou_mean_reversion": 0.15,          # 1/day  OU pull-back rate
        "ou_volatility":    [0.02, 0.02, 0.02],  # nT/√day per-axis residual
        # Alconcel 2026 Table 4 (Cluster 2)
        "temp_b_sensor":    [0.004, -0.019, 0.017],   # nT/°C  sensor coeff
        "temp_c_electronics":[0.001, 0.002, -0.018],  # nT/°C  electronics
        "temp_a_offset":    [-0.028, -2.546, -0.934], # nT     constant
        # discrete events
        "power_cycle_rate":  0.001,          # events/day  ~1 per 3 yr
        "power_cycle_sigma": 0.40,           # nT  ~0.3-0.5 nT (Alconcel §6.2.1)
        "yaw_flip_E_shift":  0.0,            # nT  spin-stabilised: no yaw flips
        "magnetic_disturbance_rate": 0.0003, # events/day (rare)
        "magnetic_disturbance_sigma": 5.0,   # nT
        "noise_floor":       0.005,          # nT  ~5 pT/√Hz equiv.
        "description": "Science-grade fluxgate (Cluster, THEMIS, MMS)"
    },
    "fluxgate_standard": {
        # GOES-NOP-class (Califf 2023: 1-2 nT stability over 6 yr)
        "ou_mean_reversion": 0.10,
        "ou_volatility":    [0.06, 0.06, 0.06],
        "temp_b_sensor":    [0.05, 0.05, 0.05],
        "temp_c_electronics":[0.01, 0.01, 0.01],
        "temp_a_offset":    [0.0, 0.0, 0.0],
        "power_cycle_rate":  0.002,
        "power_cycle_sigma": 0.50,
        "yaw_flip_E_shift":  3.5,            # nT  GOES-15 Table 1
        "magnetic_disturbance_rate": 0.0005,
        "magnetic_disturbance_sigma": 8.0,
        "noise_floor":       0.012,          # nT  ~12 pT/√Hz equiv.
        "description": "Standard fluxgate (attitude-control grade, GOES-class)"
    },
    "amr_cubesat": {
        # Novotny 2024 Table 1 + Timmermann 2025 Table 1
        "ou_mean_reversion": 0.08,
        "ou_volatility":    [0.25, 0.25, 0.25],
        "temp_b_sensor":    [2.0, 2.0, 2.0],    # nT/K  AMR much worse
        "temp_c_electronics":[0.3, 0.3, 0.3],
        "temp_a_offset":    [0.0, 0.0, 0.0],
        "power_cycle_rate":  0.005,
        "power_cycle_sigma": 0.80,
        "yaw_flip_E_shift":  4.0,
        "magnetic_disturbance_rate": 0.002,
        "magnetic_disturbance_sigma": 12.0,
        "noise_floor":       0.250,          # nT  ~250 pT/√Hz @1 Hz
        "description": "AMR magnetometer (CubeSat, SOSMAG-class)"
    },
    "fluxgate_lunar": {
        # Novotny 2024 — LVICE² specification
        "ou_mean_reversion": 0.12,
        "ou_volatility":    [0.03, 0.03, 0.03],
        "temp_b_sensor":    [0.05, 0.05, 0.05],   # <50 pT/K offset
        "temp_c_electronics":[0.01, 0.01, 0.01],
        "temp_a_offset":    [0.0, 0.0, 0.0],
        "power_cycle_rate":  0.001,
        "power_cycle_sigma": 0.30,
        "yaw_flip_E_shift":  0.0,
        "magnetic_disturbance_rate": 0.0003,
        "magnetic_disturbance_sigma": 5.0,
        "noise_floor":       0.005,          # nT  LVICE² 5 pT/√Hz @1 Hz
        "description": "Science-grade fluxgate for cislunar (LVICE²-class)"
    },
}


class MagnetometerCalibration(sysModel.SysModel):
    """Magnetometer calibration uncertainty propagation model.

    Intercepts TAM sensor output and applies time-varying calibration
    uncertainty: temperature-driven offset fluctuations (OU process),
    discrete power-cycling jumps, and yaw-flip bias shifts.

    The model reflects the physics documented in the Cluster 24-year
    FGM dataset and GOES-NOP 6-year bias-stability study: offsets are
    bounded, temperature-correlated, and correctable via in-flight
    calibration — they do *not* drift without bound.

    I/O
    ---
    sensorInMsg      TAMSensorMsg read  — incoming magnetometer data [T]
    degradedOutMsg   TAMSensorMsg write — measurement with uncertainty applied
    """

    def __init__(self):
        super().__init__()

        # ---- message I/O ---------------------------------------------------
        self.sensorInMsg    = messaging.TAMSensorMsgReader()
        self.degradedOutMsg = messaging.TAMSensorMsg()

        # ---- sensor grade --------------------------------------------------
        self.grade = "fluxgate_science"

        # ---- OU (Ornstein-Uhlenbeck) process parameters --------------------
        #   dε_i = θ·(0 - ε_i)·dt + σ_i·dW_i
        self.ou_mean_reversion = 0.15       # θ  [1/day]
        # per-axis residual volatility [nT/√day]
        self.ou_volatility = [0.02, 0.02, 0.02]

        # ---- temperature model: O_i = a_i + b_i·T_s + c_i·T_e -------------
        self.temp_a_offset      = [0.0, 0.0, 0.0]   # a_i [nT]
        self.temp_b_sensor      = [0.0, 0.0, 0.0]   # b_i [nT/°C]
        self.temp_c_electronics = [0.0, 0.0, 0.0]   # c_i [nT/°C]
        self.sensor_temp_ref    = 20.0              # T_s,ref [°C]
        self.electronics_temp_ref = 30.0            # T_e,ref [°C]

        # ---- fixed noise floor ---------------------------------------------
        self.noise_floor = 0.005            # nT

        # ---- discrete events -----------------------------------------------
        # power-cycling: non-cumulative offset jumps (Alconcel §6.2.1)
        self.power_cycle_rate  = 0.001      # events/day
        self.power_cycle_sigma = 0.40       # nT
        # yaw flip: scheduled 180° rotation (three-axis stabilised; Califf §3.2)
        self.yaw_flip_dates    = []         # list of day-of-year or MJD
        self.yaw_flip_E_shift  = 0.0        # nT  E-component shift
        # generic magnetic disturbance (replaces "perming")
        self.magnetic_disturbance_rate  = 0.0003
        self.magnetic_disturbance_sigma = 5.0  # nT

        # ---- temperature model: configurable amplitude --------------------
        self.T_s_amplitude = 50.0           # °C  boom day/night swing
        self.T_e_amplitude = 2.0            # °C  platform annual variation
        self._external_T_s = None           # °C  override for sensor temp
        self._external_T_e = None           # °C  override for electronics temp

        # ---- calibration ---------------------------------------------------
        # per-axis calibration thresholds [nT]
        self.cal_threshold = [1.0, 1.0, 1.0]
        self.cal_deadband  = [1.0, 1.0, 1.0]  # days between calibrations (per-axis)
        self.min_cal_interval = 3.0         # days  min cal interval (criterion A)
        # axis-dependent calibration residual [nT]
        #     axis 0 = spin-axis   → ~0.2 nT (solar-wind method, intermittent)
        #     axes 1,2 = spin-plane → ~0.05 nT (Fourier method, every orbit)
        self.cal_residual = [0.2, 0.05, 0.05]
        self.cal_residual_fraction = 0.05   # fraction of remaining offset (min cal residual)
        self.solar_wind_season = True       # True when spin-axis cal is possible
        self.max_cal_count  = 500

        # ---- failure limits ------------------------------------------------
        self.max_offset_hard    = 50.0      # nT
        self.noise_threshold_hard = 10.0    # nT

        # ---- RUL estimation ------------------------------------------------
        self.rul_history_window = 6

        # ---- runtime state (private) ---------------------------------------
        self._previous_time = 0
        self._last_cal_day  = [-999.0, -999.0, -999.0]
        self._offset_state  = np.zeros(3)   # ε_i residual [nT]
        self._thermal_offset = np.zeros(3)  # temperature-driven offset [nT]
        self._total_offset   = np.zeros(3)  # combined [nT]
        self._noise_multiplier = 1.0       # fixed at 1.0 (no growth)
        self._last_power_cycle_check = 0.0
        self._last_disturbance_check = 0.0
        self._cal_count   = 0
        self._cal_times   = []
        self._cal_intervals = []
        self._rul_days    = float('inf')
        self._failure_mode = "nominal"
        self._base_seed = 44
        self._rng = np.random.default_rng(self._base_seed)
        # standalone (non-Basilisk) mode
        self._input_field_nT = np.zeros(3)   # [nT]  default input for standalone
        self._degraded_field_buffer = np.zeros(3)  # [T]  last output

        self._apply_grade_preset()
        return

    # ------------------------------------------------------------------
    #  grade preset
    # ------------------------------------------------------------------
    def _apply_grade_preset(self):
        p = GRADE_PRESETS.get(self.grade)
        if p:
            for k, v in p.items():
                if k != "description" and hasattr(self, k):
                    # copy lists so they don't share the preset object
                    if isinstance(v, list):
                        setattr(self, k, list(v))
                    else:
                        setattr(self, k, v)
        return

    # ------------------------------------------------------------------
    #  Basilisk interface
    # ------------------------------------------------------------------
    def Reset(self, CurrentSimNanos, seed=None):
        self._previous_time = 0
        self._last_cal_day  = [-999.0, -999.0, -999.0]
        self._offset_state  = np.zeros(3)
        self._thermal_offset = np.zeros(3)
        self._total_offset   = np.zeros(3)
        self._noise_multiplier = 1.0
        self._last_power_cycle_check = 0.0
        self._last_disturbance_check = 0.0
        self._cal_count   = 0
        self._cal_times   = []
        self._cal_intervals = []
        self._rul_days    = float('inf')
        self._failure_mode = "nominal"
        if seed is not None:
            self._rng = np.random.default_rng(seed)
        return

    def UpdateState(self, CurrentSimNanos):
        dt_ns = CurrentSimNanos - self._previous_time if self._previous_time > 0 else 0
        self._previous_time = CurrentSimNanos
        elapsed_days = CurrentSimNanos * 1e-9 / 86400.0

        # ---- 1. temperature-driven offset ----------------------------------
        self._update_temperature_offset(elapsed_days)

        # ---- 2. OU residual (bounded, mean-reverting) ----------------------
        if dt_ns > 0:
            dt_days = dt_ns * 1e-9 / 86400.0
            theta = self.ou_mean_reversion       # 1/day
            for axis in range(3):
                sigma = self.ou_volatility[axis]  # nT/√day
                # Euler-Maruyama for OU: ε ← ε - θ·ε·dt + σ·√dt·N(0,1)
                drift = -theta * self._offset_state[axis] * dt_days
                diffusion = sigma * np.sqrt(dt_days) * self._rng.standard_normal()
                self._offset_state[axis] += drift + diffusion

        # ---- 3. discrete events --------------------------------------------
        self._apply_discrete_events(elapsed_days)

        # ---- 3b. scheduled yaw-flip events (Califf 2023 §3.2) ---------------
        if dt_ns > 0 and self.yaw_flip_dates:
            prev_days = (CurrentSimNanos - dt_ns) * 1e-9 / 86400.0
            for flip_day in self.yaw_flip_dates:
                if prev_days < flip_day <= elapsed_days:
                    self.apply_yaw_flip(elapsed_days)

        # ---- 4. combined offset --------------------------------------------
        self._total_offset = self._thermal_offset + self._offset_state

        # ---- 5. read input -------------------------------------------------
        # When running standalone (no Basilisk sim), the input message may
        # not be connected — use a zero field so the model remains usable.
        rawField = self._input_field_nT * NT2T               # nT → T
        if self.sensorInMsg.isLinked():
            rawMsg = self.sensorInMsg()
            rawField = np.array(rawMsg.tam_S, dtype=np.float64)

        # ---- 6. apply uncertainty ------------------------------------------
        total_offset_T = self._total_offset * NT2T          # nT → T
        noise_T = self.noise_floor * NT2T * self._rng.standard_normal(3)

        degradedField = rawField + total_offset_T + noise_T

        # ---- 7. per-axis calibration check --------------------------------
        # Design convention: thermal offset is assumed known and correctable
        # via pre-flight temperature calibration (Alconcel 2026 Table 4).
        # Calibration here addresses the UNKNOWN OU residual only.
        for axis in range(3):
            abs_offset = abs(self._offset_state[axis])
            deadband = (self.cal_deadband[axis] if hasattr(self.cal_deadband, '__len__')
                           else self.cal_deadband)
            if (abs_offset > self.cal_threshold[axis] and
                    elapsed_days - self._last_cal_day[axis] >= deadband):
                # spin-axis (axis 0) is only calibratable during solar-wind season
                if axis == 0 and not self.solar_wind_season:
                    continue
                self._trigger_calibration(elapsed_days, axis)

        # ---- 8. RUL + failure ----------------------------------------------
        self._predict_rul(elapsed_days)
        self._evaluate_failure()

        # ---- 9. write output (or buffer for standalone) -------------------
        degradedMsg = messaging.TAMSensorMsgPayload()
        degradedMsg.tam_S = degradedField.tolist()
        # moduleID is 0 until the model is added to a Basilisk task
        if self.moduleID != 0:
            self.degradedOutMsg.write(degradedMsg, CurrentSimNanos, self.moduleID)
        self._degraded_field_buffer = degradedField.copy()
        return

    def set_input_field_nT(self, field_nT):
        """Set input magnetic field for standalone (non-Basilisk) operation.

        Args:
            field_nT: array-like [Bx, By, Bz] in nanotesla.
        """
        self._input_field_nT = np.asarray(field_nT, dtype=np.float64)
        return

    def get_degraded_field_nT(self):
        """Return last degraded output field [nT] (standalone use)."""
        return self._degraded_field_buffer / NT2T

    # ------------------------------------------------------------------
    #  temperature model
    # ------------------------------------------------------------------
    def _update_temperature_offset(self, elapsed_days):
        """Compute thermal offset from sensor and electronics temperatures.

        O_i^thermal = a_i + b_i·(T_s − T_s,ref) + c_i·(T_e − T_e,ref)

        External temperature data can be injected via
        ``set_external_temperatures(T_s, T_e)``.  If not provided,
        an orbit-period thermal model is used as approximation.
        """
        # Use external temperatures if provided, else orbital model
        if self._external_T_s is not None:
            T_s = self._external_T_s
        else:
            orbit_period_min = 90.0  # LEO ~90 min
            T_s = (self.sensor_temp_ref
                   + self.T_s_amplitude
                   * np.sin(2.0 * np.pi * elapsed_days * 24 * 60 / orbit_period_min))

        if self._external_T_e is not None:
            T_e = self._external_T_e
        else:
            T_e = (self.electronics_temp_ref
                   + self.T_e_amplitude
                   * np.sin(2.0 * np.pi * elapsed_days / 365.25))

        for axis in range(3):
            self._thermal_offset[axis] = (
                self.temp_a_offset[axis]
                + self.temp_b_sensor[axis] * (T_s - self.sensor_temp_ref)
                + self.temp_c_electronics[axis] * (T_e - self.electronics_temp_ref)
            )
        return

    def set_external_temperatures(self, T_s_C, T_e_C):
        """Inject external temperature data [°C] to replace the orbital model.

        Pass ``None`` for either argument to revert to the internal model.

        Parameters
        ----------
        T_s_C : float or None
            Sensor (boom) temperature [°C].
        T_e_C : float or None
            Electronics (platform) temperature [°C].
        """
        self._external_T_s = T_s_C
        self._external_T_e = T_e_C

    # ------------------------------------------------------------------
    #  discrete events
    # ------------------------------------------------------------------
    def _apply_discrete_events(self, elapsed_days):
        # power-cycling jumps — scale Poisson rate by elapsed interval
        delta_pc = elapsed_days - self._last_power_cycle_check
        if delta_pc >= 1.0:
            self._last_power_cycle_check = elapsed_days
            n_events = self._rng.poisson(self.power_cycle_rate * delta_pc)
            for _ in range(n_events):
                for axis in range(3):
                    jump = self.power_cycle_sigma * self._rng.standard_normal()
                    self._offset_state[axis] += jump

        # magnetic disturbance events
        delta_dist = elapsed_days - self._last_disturbance_check
        if delta_dist >= 1.0:
            self._last_disturbance_check = elapsed_days
            n_events = self._rng.poisson(self.magnetic_disturbance_rate * delta_dist)
            for _ in range(n_events):
                direction = self._rng.standard_normal(3)
                direction /= np.linalg.norm(direction)
                mag = self.magnetic_disturbance_sigma * abs(self._rng.standard_normal())
                self._offset_state += mag * direction
        return

    def apply_yaw_flip(self, elapsed_days):
        """Apply a yaw-flip event (scheduled 180° rotation).

        Three-axis-stabilised spacecraft (GOES): E offset shifts by
        ~3-4 nT; P and N components sign-flip (Califf 2023 §3.2).
        Spin-stabilised spacecraft have yaw_flip_E_shift = 0.
        """
        self._offset_state[0] += self.yaw_flip_E_shift  # E / spin-axis
        self._offset_state[1] *= -1.0                    # P component
        self._offset_state[2] *= -1.0                    # N component
        return

    # ------------------------------------------------------------------
    #  calibration
    # ------------------------------------------------------------------
    def _trigger_calibration(self, elapsed_days, axis):
        self._cal_count += 1
        interval = elapsed_days - (
            self._cal_times[-1] if self._cal_times else 0.0)
        self._cal_times.append(elapsed_days)
        self._cal_intervals.append(interval)
        self._last_cal_day[axis] = elapsed_days

        # residual after calibration = max(cal_residual[axis], fraction · |offset|)
        residual = max(self.cal_residual[axis],
                       self.cal_residual_fraction * abs(self._offset_state[axis]))
        # apply calibration: reduce offset to residual level
        if abs(self._offset_state[axis]) > residual:
            self._offset_state[axis] = (
                np.sign(self._offset_state[axis]) * residual
                + 0.02 * self._rng.standard_normal()  # small random residual
            )
        return

    def _predict_rul(self, elapsed_days):
        """Ground-truth RUL from OU process extrapolation.

        The OU residual is mean-reverting: dε = -θ·ε·dt + σ·dW.
        Deterministic drift toward zero at rate θ·|ε|.  Since the
        process is bounded (Alconcel 2026), RUL is finite only if
        |offset_state| is currently near max_offset_hard.

        Simulation-only — in orbit the true offset is not separable
        from thermal and environmental contributions.
        """
        if self._failure_mode != "nominal":
            self._rul_days = 0.0
            return

        offset_mag = float(np.linalg.norm(self._offset_state))
        remaining = self.max_offset_hard - offset_mag
        if remaining <= 0:
            self._rul_days = 0.0
            return

        # OU drift toward equilibrium (zero): rate = θ·|ε|
        # This is the *restoring* force, not a growth rate.
        # Offset is bounded → if currently below threshold and
        # mean-reverting, it may never cross.  RUL → inf.
        theta = self.ou_mean_reversion
        if theta <= 1e-9:
            self._rul_days = float('inf')
            return

        # Conservative: use worst-axis volatility as growth proxy
        sigma_max = max(self.ou_volatility)
        # If volatility can overcome mean-reversion, estimate crossing time
        net_drift = sigma_max / np.sqrt(365.25) - theta * offset_mag
        if net_drift <= 1e-15:
            self._rul_days = float('inf')
            return

        prev_rul = self._rul_days
        new_rul = remaining / net_drift
        self._rul_days = min(prev_rul, new_rul)
        return

    def _evaluate_failure(self):
        # NOTE (P6): OU stationary std ≈ 0.037 nT vs cal_threshold=1.0 nT
        # (27σ).  Calibration never triggers under normal conditions — this
        # is physically correct: FGM offset is bounded (Alconcel 2026).
        # Criteria A and C are effectively dead code for fluxgate sensors.
        failures = []
        # A: calibration interval too short
        if len(self._cal_intervals) > 0 and self._cal_intervals[-1] < self.min_cal_interval:
            failures.append(("A", 0.0))
        # B: hard offset limit — check uncorrectable OU residual only.
        # Thermal offset is known, deterministic, and correctable via
        # temperature calibration (Alconcel 2026 Table 4).
        if np.any(np.abs(self._offset_state) > self.max_offset_hard):
            failures.append(("B", 0.0))
        # C: too many calibrations
        if self._cal_count >= self.max_cal_count:
            failures.append(("C", 0.0))
        # D: noise floor too high
        if self.noise_floor > self.noise_threshold_hard:
            failures.append(("D", float('inf')))
        if failures:
            failures.sort(key=lambda x: x[1])
            self._failure_mode = failures[0][0]
            self._rul_days = min(self._rul_days, failures[0][1])
        else:
            self._failure_mode = "nominal"
        return

    # ------------------------------------------------------------------
    #  telemetry properties
    # ------------------------------------------------------------------
    @property
    def cal_count(self): return self._cal_count

    @property
    def cal_intervals(self): return list(self._cal_intervals)

    @property
    def offset_magnitude_nT(self): return float(np.linalg.norm(self._total_offset))

    @property
    def offset_per_axis_nT(self):
        """Return per-axis total offset [nT] as list [x, y, z]."""
        return self._total_offset.tolist()

    @property
    def thermal_offset_per_axis_nT(self):
        return self._thermal_offset.tolist()

    @property
    def noise_floor_nT(self): return float(self.noise_floor)

    @property
    def rul_days(self): return float(self._rul_days)

    @property
    def failure_mode(self): return self._failure_mode
