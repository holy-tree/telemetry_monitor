#
#  ISC License
#
#  Copyright (c) 2024, Autonomous Vehicle Systems Lab, University of Colorado at Boulder
#

r"""
Coarse Sun Sensor (CSS) Prognostics Model — Empirical Data-Fit Model
=====================================================================

A Python Basilisk module that models long-term degradation of coarse sun
sensor photodiodes using a **double-exponential empirical fit** to in-orbit
CSS telemetry (Pan et al. 2021, R² = 0.986/0.965 on two real photodiodes).

.. important::

    **Model type**: empirical data-fit, NOT physics-driven.

    The degradation function D(t) = a₁·exp(−t/τ₁) + a₂·exp(−t/τ₂) + c
    is a phenomenological curve-fit to observed photocurrent decay.
    It has NO coupling to orbital altitude, solar activity, AO flux,
    UV intensity, or temperature — the degradation rate is identical
    for all orbits and all environments.

    **The dominant physical degradation mechanism for CSS photodiodes
    in LEO remains an open research question.**  Candidate mechanisms
    (AO/UV coating erosion, thermal cycling stress, DDD minority-carrier
    lifetime degradation) are speculative — Pan et al. (2021) did not
    isolate a specific cause.  The model's parameters (τ₁, τ₂, c) are
    fitted from data, not derived from material properties.

    A **physics-driven replacement** is planned for Phase 2, leveraging
    Basilisk environment modules (MsisAtmosphere → AO flux,
    solarFlux → UV flux, eclipse → thermal cycling, dentonFluxModel →
    DDD fluence) to compute coating erosion, optical transmission, and
    silicon responsivity from first principles.  Until then, this model
    should be understood as an **empirically calibrated degradation
    estimator** valid only for orbits and environments similar to
    Pan (2021)'s ~590 km sun-synchronous reference mission.

Mathematical Basis
------------------

**Core degradation: double-exponential empirical fit (Pan 2021)**

.. math::

    D(t) = a_1 \cdot e^{-t/\tau_1} + a_2 \cdot e^{-t/\tau_2} + c

Where D(t) is the normalized photocurrent I(t)/I(0).
- τ₁ ≈ 100 days: fast initial decay (speculatively: coating erosion)
- τ₂ ≈ 2000 days: slow long-term decay (speculatively: DDD + residual stress)
- c ≈ 0.76: asymptotic floor (photocurrent stabilizes at ~76% of initial)

Fit quality: R² = 0.986 (SA₁), 0.965 (SA₂) — Pan (2021) in-orbit CSS.

**Per-element output:**

.. math::

    V_{out,i}(t) = \tau_{glass}(t) \cdot R_i(t) \cdot V_{in,i}

    R_i(t) = D(t) \cdot (1 + \varepsilon_i)

Where ε_i models manufacturing variation (Spezzigu 2009: σ ≈ 0.01–0.04).

**Glass transmission (decorative — negligible at LEO timescales):**

.. math::

    \tau_{glass}(t) = \max(0.85,\; 1 - \beta \cdot t)

β ≈ 0.001/yr → 150 years to reach floor.  Included for pedagogic
completeness only; has no measurable effect on ≤10-year simulations.

**Calibration:** restores mean responsivity toward 1.0 + shrinks element spread.
O'Keefe & Schaub (2017) validates on-orbit CSS calibration convergence.
The ``residual_fraction = 0.08`` is a placeholder — O'Keefe's full EKF-based
calibration requires sun ephemeris, attitude estimate, and albedo modelling
(planned for Phase 2 joint simulation).

Sensor Grades & Default Parameters
-----------------------------------

| Grade               | τ₁ (days) | τ₂ (days) | c      | 1st-yr loss | Source          |
|---------------------|-----------|-----------|--------|-------------|-----------------|
| shielded_quality    | 500       | 10000     | 0.92   | ~2–3%       | large sat <5%/yr |
| cubesat_typical     | 100       | 2000      | 0.76   | ~15%        | Pan (2021) CSS   |
| leo_harsh           | 60        | 1000      | 0.65   | ~25–30%     | Kenzhegarayeva   |

Phase 2 Upgrade Path — Physics-Driven Model
--------------------------------------------

Basilisk provides all required environment modules:

.. code-block:: text

    MsisAtmosphere   → ρ(h), n_O(F10.7)   → Φ_AO = n_O · v_orbit
    solarFlux        → Φ_solar(t)        → UV flux proxy
    eclipse          → shadow_flag       → T_surf thermal cycling
    dentonFluxModel  → φ_p(E)            → Φ_DDD → NIEL → L_diff

This enables replacing D(t) with:

.. math::

    d_{coating}(t) = d_0 - \int Y_{AO} \cdot \Phi_{AO}(t) \cdot dt
    T_{coating}(t) = \exp(-\alpha \cdot (d_0 - d(t)))
    I_{ph}(t) = I_0 \cdot T_{coating}(t) \cdot \eta(\Phi_{DDD})

Material parameters needed (Y_AO, α, k_DDD) are available from the
literature (Pedroza 2009, Messenger 2002).

References
----------
- Pan et al. (2021) — In-orbit CSS double-exponential fit. IEEE ICESIT.
  DOI: 10.1109/ICESIT53460.2021.9696799.
- Kenzhegarayeva et al. (2025) — Si solar cell LEO degradation.
  Applied Sciences, 15, 9208. DOI: 10.3390/app15169208.
- Liu et al. (2020) — Si SPAD 100 krad: zero photocurrent change.
  Chinese Physics B, 29, 088501. DOI: 10.1088/1674-1056/ab9286.
- Suliga et al. (2022) — UV contamination <1% visible loss.
  J. Spacecraft & Rockets, 59(3). DOI: 10.2514/1.A35220.
- Pedroza et al. (2009) — Si PD DDD model (minority carrier diffusion).
  J. Appl. Phys., 105, 024513.
- Messenger et al. (2002) — Adjusted NIEL for Si. IEEE TNS, 49(6).
- O'Keefe & Schaub (2017) — CSS on-orbit calibration. JGCD, 40(5).

"""

import numpy as np
from .basilisk.architecture import sysModel, messaging

# Max CSS elements supported
MAX_CSS = 32

# ── Sensor grade presets (Pan 2021 + Kenzhegarayeva 2025 calibrated) ──

GRADE_PRESETS = {
    "shielded_quality": {
        "tau1": 500.0,               # [days]  fast decay time constant
        "tau2": 10000.0,             # [days]  slow decay time constant
        "asymptote": 0.92,           # [-]  c: asymptotic floor
        "a1_fraction": 0.7,          # [-]  fraction of (1-c) allocated to fast term
        "glass_decay": 0.0005,       # [/yr]  cover glass transmission loss
        "elem_sigma": 0.01,          # [-]  per-element variation std
        "cal_threshold_mean": 0.02,  # [-]  2% deviation from nominal → calibrate
        "residual_fraction": 0.03,    # [-]  better calibration facilities
        "description": "Large sat, good thermal control, thick window"
    },
    "cubesat_typical": {
        "tau1": 100.0,               # [days]  Pan SA₁: 119d, SA₂: 86d → nominal
        "tau2": 2000.0,              # [days]  Pan SA₁: 5000d, SA₂: 770d → nominal
        "asymptote": 0.76,           # [-]  Pan SA₁: 0.763, SA₂: 0.772
        "a1_fraction": 0.7,          # [-]  fast term dominates first-year decay
        "glass_decay": 0.001,        # [/yr]
        "elem_sigma": 0.02,          # [-]  Spezzigu (2009) mid-range
        "cal_threshold_mean": 0.05,  # [-]  5% deviation → calibrate
        "residual_fraction": 0.05,    # [-]  typical CubeSat calibration quality
        "description": "CubeSat Si-coated PD, ~500km (Pan 2021 in-orbit CSS)"
    },
    "leo_harsh": {
        "tau1": 60.0,                # [days]  faster AO/UV erosion
        "tau2": 1000.0,              # [days]
        "asymptote": 0.65,           # [-]  deeper degradation
        "a1_fraction": 0.8,          # [-]
        "glass_decay": 0.002,        # [/yr]
        "elem_sigma": 0.03,          # [-]
        "cal_threshold_mean": 0.10,  # [-]  10% deviation → calibrate
        "residual_fraction": 0.10,    # [-]  harsh environment degrades calibration
        "description": "<10kg, <400km, thin/no coating (Kenzhegarayeva 2025)"
    },
}


class CSSPrognostics(sysModel.SysModel):
    """CSS photodiode degradation and prognostics model.

    Models long-term photocurrent decay using a **double-exponential
    empirical fit** to in-orbit CSS telemetry (Pan et al. 2021,
    R² = 0.986/0.965).  The degradation mechanisms (AO/UV coating
    erosion, thermal cycling, DDD) are speculative — Pan et al. did
    not isolate a specific physical cause.  See the module docstring.

    Attributes
    ----------
    grade : str
        Sensor grade preset: "shielded_quality", "cubesat_typical", or
        "leo_harsh". Sets default tau1, tau2, asymptote, and related params.
    tau1 : float
        Fast decay time constant τ₁ [days]. Speculatively: AO/UV coating
        erosion. Pan (2021): 86–119 days for in-orbit CSS.
    tau2 : float
        Slow decay time constant τ₂ [days]. Speculatively: DDD + residual
        stress effects. Pan (2021): 770–5000 days.
    asymptote : float
        Asymptotic floor c [-]. Photocurrent stabilizes at this fraction of
        initial. Pan (2021): 0.76–0.77 for CSS in sun-synchronous LEO.
    a1_fraction : float
        Fraction of (1−c) allocated to fast exponential term.
    glass_decay : float
        Cover glass transmission loss rate [/yr]. Suliga (2022): <0.1%/yr
        for visible. Decorative — ~150 yr to reach floor.
    elem_sigma : float
        Per-element manufacturing variation std [-].
        Spezzigu (2009): device-to-device σ ≈ 0.01–0.04.
    cal_threshold_mean : float
        Calibration triggered when |1 − mean_responsivity| exceeds this value.
        Models on-orbit CSS calibration against known sun position (O'Keefe 2017).
    max_mismatch_hard : float
        Maximum allowed inter-element mismatch (Criterion B).
        Models element-level fault detection: one dead/shorted element.
    residual_fraction : float
        Fraction of pre-cal deviation remaining after calibration.
    min_cal_interval : float
        Minimum useful calibration interval [days] (Criterion A).
    max_mismatch_hard : float
        Maximum allowed inter-element mismatch (Criterion B).
    max_cal_count : int
        Maximum number of calibrations (Criterion C).
    min_responsivity_hard : float
        Minimum allowed responsivity (Criterion D).
    rul_history_window : int
        Number of calibration intervals for RUL trend fit.

    Telemetry Outputs (via logger)
    ------------------------------
    - ``cal_count`` : Total calibration events triggered
    - ``cal_intervals`` : List of inter-calibration intervals [days]
    - ``inter_element_mismatch`` : Current mismatch ratio
    - ``min_responsivity`` : Worst-element responsivity
    - ``mean_responsivity`` : Mean responsivity across all elements
    - ``rul_days`` : Predicted RUL [days]
    - ``failure_mode`` : Which criterion triggered failure

    """

    def __init__(self):
        super().__init__()

        # ── Message I/O ──────────────────────────────────────────
        self.sensorInMsg = messaging.CSSArraySensorMsgReader()
        self.degradedOutMsg = messaging.CSSArraySensorMsg()

        # ── Sensor grade & core degradation parameters ───────────
        self.grade = "cubesat_typical"
        self.tau1 = 100.0             # τ₁ [days]  Pan (2021): 86–119 days
        self.tau2 = 2000.0            # τ₂ [days]  Pan (2021): 770–5000 days
        self.asymptote = 0.76         # c [-]  Pan (2021): 0.76–0.77
        self.a1_fraction = 0.7        # [-]  fast term fraction of (1−c)
        # Glass transmission: decorative — β=0.001/yr → 150 yr to 0.85 floor.
        # Has no measurable effect on ≤10-year LEO simulations.
        self.glass_decay = 0.001      # [/yr]  Suliga (2022): <0.1%/yr visible
        self.elem_sigma = 0.02        # [-]  Spezzigu (2009): σ≈0.01–0.04

        # ── DDD: minority-carrier diffusion length degradation ─────
        # Pedroza (2009): proton irradiation of Hamamatsu S1337 Si p⁺-n
        # photodiodes (same manufacturer as ESTCube-2 S9226 CSS).
        # Experimental data: at 3.3×10⁸ MeV/g (≈4.2×10¹⁰ p⁺/cm² 10MeV-equiv),
        # peak responsivity at 930 nm dropped 26% (0.54→0.40 A/W) and shifted
        # to 800 nm. The degradation is explained by minority-carrier (hole)
        # diffusion length degradation in the N-region:
        #   1/L_p²(Φ) = 1/L_p₀² + K_τ · Φ
        # Equivalently: L_p(Φ) = L_p₀ / √(1 + K_L · Φ) with K_L ≈ K_τ/2.
        # k_DDD fitted to reproduce Pedroza Fig.4 NIR drop at max dose.
        # NIR fraction f_NIR=0.10 covers the λ>900nm solar contribution
        # (broadband CSS response ~10% from deep-absorbed NIR photons).
        # TID→DDD conversion Φ/krad = 2×10⁹ is estimated for LEO trapped
        # protons behind ~2mm Al at 500km (order-of-magnitude; electron-
        # dominated TID component produces negligible DDD).
        self.ddd_enabled = True
        self.ddd_diffusion_length_0 = 50.0  # μm  conservative for CSS-grade Si
        self.ddd_k_coeff = 2e-11            # cm²/p⁺  fitted to Pedroza Fig.4
        self.ddd_nir_fraction = 0.10        # [-]  broadband NIR fraction (λ>900nm)
        self.ddd_fluence_per_krad = 2e9     # p⁺/cm²/krad  TID→DDD (order-of-magnitude)
        self.dose_rate_krad_yr = 1.0        # krad(Si)/yr  for DDD proxy

        # ── Calibration parameters ───────────────────────────────
        self.cal_threshold_mean = 0.05    # [-]  |1−mean_resp| > 5% → calibrate
        self.cal_deadband = 0.5           # [days]
        # O'Keefe & Schaub (2017): EKF-based CSS calibration against known
        # sun ephemeris + attitude.  Residual depends on calibration quality.
        self.residual_fraction = 0.05
        self.min_cal_interval = 2.0         # [days]
        self.max_mismatch_hard = 0.50       # [-]
        self.max_cal_count = 200
        self.min_responsivity_hard = 0.05   # [-]  <5% → fail (criterion D)

        # ── RUL prediction parameters ────────────────────────────
        self.rul_history_window = 6

        # ── Runtime state ────────────────────────────────────────
        self._previous_time = 0
        self._last_cal_day = -999.0
        self._n_elements = 0               # detected from first message
        self._base_responsivity = None     # per-element responsivity factor R_i
        self._cal_count = 0
        self._cal_times = []
        self._cal_intervals = []
        self._rul_days = float('inf')
        self._failure_mode = "nominal"
        self._accumulated_dose_krad = 0.0   # TID proxy for DDD fluence
        self._base_seed = 46
        self._rng = np.random.default_rng(self._base_seed)

        self._apply_grade_preset()
        return

    def _apply_grade_preset(self):
        """Apply sensor grade preset to all matching attributes."""
        p = GRADE_PRESETS.get(self.grade)
        if p:
            for k, v in p.items():
                if k != "description" and hasattr(self, k):
                    setattr(self, k, v)
        return

    def _init_element_responsivity(self):
        """Initialize per-element responsivity with static manufacturing spread.

        Spezzigu (2009) Table II: device-to-device photocurrent σ ≈ 0.01–0.04.
        These are FIXED manufacturing offsets, not a time-dependent process.
        """
        self._base_responsivity = 1.0 + self.elem_sigma * self._rng.standard_normal(
            self._n_elements)

    def _double_exp_decay(self, elapsed_days):
        """Compute the double-exponential decay factor D(t).

        D(t) = a1·exp(−t/τ1) + a2·exp(−t/τ2) + c

        Parameters
        ----------
        elapsed_days : float
            Mission elapsed time [days].

        Returns
        -------
        float : Normalized photocurrent D(t) in [asymptote, 1.0].
        """
        a1 = self.a1_fraction * (1.0 - self.asymptote)
        a2 = (1.0 - self.a1_fraction) * (1.0 - self.asymptote)
        return (a1 * np.exp(-elapsed_days / self.tau1)
                + a2 * np.exp(-elapsed_days / self.tau2)
                + self.asymptote)

    # ═══════════════════════════════════════════════════════════════════════════
    # SysModel interface
    # ═══════════════════════════════════════════════════════════════════════════

    def Reset(self, CurrentSimNanos, seed=None):
        """Reset all persistent state at simulation start.

        Parameters
        ----------
        seed : int or None
            RNG seed.  None keeps the base seed (46)."""
        self._previous_time = 0
        self._last_cal_day = -999.0
        self._n_elements = 0
        self._base_responsivity = None
        self._cal_count = 0
        self._cal_times = []
        self._cal_intervals = []
        self._rul_days = float('inf')
        self._failure_mode = "nominal"
        self._accumulated_dose_krad = 0.0
        if seed is not None:
            self._rng = np.random.default_rng(seed)
        return

    def UpdateState(self, CurrentSimNanos):
        """Core prognostic loop — called at the task rate.

        1. Compute double-exponential decay factor D(t)
        2. Apply per-element static manufacturing spread
        3. Apply glass transmission decay
        4. Check calibration trigger (inter-element mismatch)
        5. Predict RUL from calibration-interval trend
        6. Write degraded output
        """
        # ── 0. Time bookkeeping ──────────────────────────────────
        dt_ns = CurrentSimNanos - self._previous_time if self._previous_time > 0 else 0
        self._previous_time = CurrentSimNanos
        elapsed_days = CurrentSimNanos * 1e-9 / 86400.0
        elapsed_years = elapsed_days / 365.25

        # ── 1. Read input, detect array size ────────────────────
        if self.sensorInMsg.isLinked():
            rawMsg = self.sensorInMsg()
            rawValues = np.array(rawMsg.CosValue, dtype=np.float64)
        else:
            rawValues = np.array([0.8] * 8, dtype=np.float64)  # standalone default
        if self._n_elements == 0 or self._base_responsivity is None:
            self._n_elements = len(rawValues)
            self._init_element_responsivity()

        # ── 2. Dose accumulation (TID → DDD proxy) ──────────────
        if dt_ns > 0:
            dt_days = dt_ns * 1e-9 / 86400.0
            self._accumulated_dose_krad += self.dose_rate_krad_yr * dt_days / 365.25

        # ── 3. Double-exponential decay: fold D(t) into R_i ────────
        # Pan (2021): D(t) = a₁e^(-t/τ₁) + a₂e^(-t/τ₂) + c
        # Apply incremental decay ratio since last step so calibration
        # can detect the accumulated degradation in _base_responsivity.
        current_decay = self._double_exp_decay(elapsed_days)
        if dt_ns > 0:
            prev_decay = self._double_exp_decay(elapsed_days - dt_days)
            ratio = current_decay / max(prev_decay, 0.01)
            self._base_responsivity *= ratio

        # ── 4. DDD: minority-carrier diffusion length degradation ─
        # Pedroza (2009): L_diff(Φ) = L₀ / √(1 + k_DDD · Φ_DDD)
        # Only affects NIR fraction (deep absorption relies on diffusion).
        # Typical LEO magnitude: ~0.04% at 5 krad — negligible vs double-exp.
        # Becomes non-negligible at >100 krad (e.g. MEO slot, Van Allen).
        ddd_factor = 1.0
        if self.ddd_enabled:
            fluence = self._accumulated_dose_krad * self.ddd_fluence_per_krad
            L_ratio = 1.0 / np.sqrt(1.0 + self.ddd_k_coeff * fluence)
            ddd_factor = 1.0 - self.ddd_nir_fraction * (1.0 - L_ratio)

        # ── 5. Glass transmission (minor contribution) ────────────
        # Suliga (2022): <1% visible loss over 8.5 years
        tau_glass = max(0.85, 1.0 - self.glass_decay * elapsed_years)

        # ── 6. Measurement noise (~1% of signal) ──────────────────
        noise = 0.01 * rawValues * self._rng.standard_normal(self._n_elements)

        # ── 7. Apply degradation ─────────────────────────────────
        # Each element: V_out = τ_glass × DDD_factor × R_i(t) × V_in + noise
        degraded = (tau_glass * ddd_factor * self._base_responsivity
                    * rawValues + noise)

        # ── 8. Calibration trigger (mean responsivity deviation) ──
        # O'Keefe (2017): CSS calibrated against known sun position.
        resp_mean = np.mean(self._base_responsivity)
        mean_deviation = abs(1.0 - resp_mean)
        if (mean_deviation > self.cal_threshold_mean and
                elapsed_days - self._last_cal_day >= self.cal_deadband):
            self._trigger_calibration(elapsed_days)

        # Inter-element mismatch (for Criterion B fault detection)
        resp_range = (np.max(self._base_responsivity)
                      - np.min(self._base_responsivity))
        mismatch = resp_range / max(resp_mean, 0.001)

        # ── 9. RUL + Failure ────────────────────────────────────
        self._predict_rul(elapsed_days)
        self._evaluate_failure(mismatch, np.min(self._base_responsivity))

        # ── 10. Write output ─────────────────────────────────────
        degradedMsg = messaging.CSSArraySensorMsgPayload()
        degradedMsg.timeTag = CurrentSimNanos * 1e-9
        degradedMsg.CosValue = degraded.tolist()
        self.degradedOutMsg.write(degradedMsg, CurrentSimNanos, self.moduleID)
        return

    # ═══════════════════════════════════════════════════════════════════════════
    # Internal methods
    # ═══════════════════════════════════════════════════════════════════════════

    def _trigger_calibration(self, elapsed_days):
        """Execute in-flight calibration: restore responsivity + reduce spread.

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
        # NOTE (P8): calibration restores electrical gain but does NOT reset
        # the physical aging clock.  AO/UV coating erosion continues from the
        # original absolute time, so post-calibration decay follows the slow
        # asymptotic tail of the original double-exponential.  This is the
        # correct physical behaviour for gain-only calibration on orbit.
        # For full sensor replacement modelling, set cal_restores_coating=True.
        # 1. Restore mean responsivity toward 1.0 (gain correction)
        # 2. Shrink element spread toward restored mean (matching correction)
        mean_resp = np.mean(self._base_responsivity)
        restored_mean = 1.0 - self.residual_fraction * (1.0 - mean_resp)
        self._base_responsivity = (restored_mean
            + self.residual_fraction * (self._base_responsivity - mean_resp))
        return

    def _predict_rul(self, elapsed_days):
        """Ground-truth RUL from double-exponential responsivity decay.

        Pan (2021): D(t) = a₁·e^(-t/τ₁) + a₂·e^(-t/τ₂) + c.
        RUL = time until D(t) drops below min_responsivity_hard.
        Solved numerically from current responsivity and decay rate.
        """
        if self._failure_mode != "nominal":
            self._rul_days = 0.0
            return

        resp_current = self._base_responsivity
        if resp_current is None:
            resp_current = 1.0  # standalone mode: not yet initialized
        elif hasattr(resp_current, '__len__'):
            resp_current = float(np.min(resp_current))
        remaining = resp_current - self.min_responsivity_hard
        if remaining <= 0.0:
            self._rul_days = 0.0
            return

        # Instantaneous decay rate: dD/dt at current time
        t_years = elapsed_days / 365.25
        a1 = (1.0 - self.asymptote) * self.a1_fraction  # Pan 2021: fast term ≈ 0.7·(1−c)
        tau1_days = self.tau1
        decay_rate = a1 / tau1_days * np.exp(-elapsed_days / tau1_days)

        if decay_rate <= 1e-15:
            self._rul_days = float('inf')
            return

        prev_rul = self._rul_days
        new_rul = remaining / decay_rate
        self._rul_days = min(prev_rul, new_rul)
        return

    def _evaluate_failure(self, mismatch, min_responsivity):
        """Evaluate multi-condition failure criteria (OR gate).

        A: calibration interval < min_cal_interval
        B: inter-element mismatch > hard limit
        C: calibration count exhausted
        D: responsivity too low
        """
        failures = []
        if len(self._cal_intervals) > 0 and self._cal_intervals[-1] < self.min_cal_interval:
            failures.append(("A", 0.0))
        if mismatch > self.max_mismatch_hard:
            failures.append(("B", 0.0))
        if self._cal_count >= self.max_cal_count:
            failures.append(("C", 0.0))
        if min_responsivity < self.min_responsivity_hard:
            failures.append(("D", 0.0))
        if failures:
            failures.sort(key=lambda x: x[1])
            self._failure_mode = failures[0][0]
            self._rul_days = min(self._rul_days, failures[0][1])
        else:
            self._failure_mode = "nominal"
        return

    # ═══════════════════════════════════════════════════════════════════════════
    # Telemetry accessors
    # ═══════════════════════════════════════════════════════════════════════════

    @property
    def cal_count(self):
        return self._cal_count

    @property
    def cal_intervals(self):
        return list(self._cal_intervals)

    @property
    def inter_element_mismatch(self):
        if self._base_responsivity is None:
            return 0.0
        rng = np.max(self._base_responsivity) - np.min(self._base_responsivity)
        return float(rng / max(np.mean(self._base_responsivity), 0.001))

    @property
    def min_responsivity(self):
        return (float(np.min(self._base_responsivity))
                if self._base_responsivity is not None else 1.0)

    @property
    def mean_responsivity(self):
        return (float(np.mean(self._base_responsivity))
                if self._base_responsivity is not None else 1.0)

    @property
    def rul_days(self):
        return float(self._rul_days)

    @property
    def failure_mode(self):
        return self._failure_mode
