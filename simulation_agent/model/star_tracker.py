#
#  ISC License
#
#  Copyright (c) 2024, Autonomous Vehicle Systems Lab, University of Colorado at Boulder
#

r"""
Star Tracker Radiation Degradation Model — CCD / CMOS / APS
=============================================================

A Python Basilisk module that models radiation-induced degradation of
star tracker image sensors under the combined effects of total ionising
dose (TID) and displacement damage dose (DDD).

The model is grounded in five peer-reviewed radiation-test and mission-
design studies covering CMOS 4T APS, CCD, and CID focal planes across
environments from LEO to the Jovian system.

Physics Basis
-------------
**TID (oxide / interface traps):**
- Cao et al. (2018): 2k×2k 4T CMOS 180 nm, ⁶⁰Co γ experiment.
  Dark current grows *slowly* below ~60 krad(Si) and *exponentially*
  above that threshold.  FPN and ENC follow the same pattern.
- Jerebets (2006): 1 krad(Si) proton TID can add >100 e⁻/pix/s of
  dark current in CCDs.  CID technology survives >1 Mrad(Si).

**DDD (displacement damage — hot pixels, RTS, CTE loss):**
- RAS (2018): CMV4000 (CMOS) vs LEV-4 (CCD), neutron irradiation
  equivalent to 10 yr LEO @ 800 km.  CMOS dark-signal RMS increases
  14.7× (uncooled); CCD only 4.4× (built-in TEC at −18 °C).
  Cooling from +10 °C to −10 °C reduces defect counts by 10×.
- Jerebets (2006): CCD CTE loss from 0.999997 to 0.9991 after only
  5 krad(Si); star centroid errors reach ~0.1 pixel @ 10 krad(Si).

**Temperature dependence (dominant control variable):**
- Jerebets (2006): dark current halves for every ~7 °C cooling
  (Arrhenius: I_dark ∝ exp(−E_a / kT), E_a ≈ 0.63 eV for Si).
- RAS (2018) Table 6: −10 °C vs +10 °C → 10× fewer single-pixel
  defects; −35 °C essentially eliminates ≥4-pixel clusters in CCD.

**Optical degradation:**
- Liebe & Eisenman (1999): glass darkening (exponential TID-driven
  transmission loss), Cherenkov radiation from high-energy electrons
  in optical glass, Bremsstrahlung from shielding.

**RTS (Random Telegraph Signal) pixels:**
- RAS (2018) Figs 7–8: individual pixels jump between 2+ discrete
  dark-current levels frame-to-frame; ~40 % of pixels affected at
  5×10¹⁰ n/cm² fluence.
- Effect: increased star centroid uncertainty (not overall attitude
  spikes — RTS is a per-pixel phenomenon).

Degradation Model
-----------------
1. **Dose accumulation** : mission dose-rate × elapsed time.
2. **Dark current** : piecewise — slow linear below dose threshold,
   exponential above, scaled by Arrhenius temperature factor.
3. **Hot-pixel / RTS count** : linear with DDD fluence, temperature
   sensitivity via Arrhenius.
4. **Optical throughput** : exponential glass darkening + optional
   Cherenkov/Bremsstrahlung background.
5. **CCD CTE loss** : displacement-damage-driven charge-transfer
   inefficiency → star centroid error → attitude noise.
6. **SNR → attitude noise** : noise_angle ∝ √(dark+read) / throughput,
   with RTS centroid-error contribution.

References
----------
- Cao, Wu et al. (2018) IEEE Sensors J. "TID Radiation-Induced Noise
  Modeling … of a 2k×2k 4T CMOS APS for Space Applications."
- Belinskaya et al. (2018) Sovr. Probl. DZZ Kosm. "Comparison of
  structural damage effects in CMOS and CCD … CMV4000 and LEV-4."
- Liebe & Eisenman et al. (1999) IEEE Aerospace. "Star Tracker Design
  Considerations for the Europa Orbiter Mission."
- Jerebets (2006) IEEE Aerospace. "Star Tracker Focal Plane
  Evaluation for the JIMO Mission."
"""

import numpy as np
from .basilisk.architecture import sysModel, messaging

# physical constants
_k_B = 1.380649e-23       # J/K  Boltzmann constant
_q_e = 1.602176634e-19    # C    elementary charge
_E_a_si = 0.63 * _q_e     # J    activation energy for Si dark current


def _arrhenius_factor(T_C, T_ref_C=20.0, E_a=_E_a_si):
    """Arrhenius scaling factor relative to reference temperature.

    f(T) = exp[ (E_a/k_B) * (1/T_ref - 1/T) ]

    At T = T_ref − 7 °C, f ≈ 0.5 (dark current halves per 7 °C).
    """
    T = T_C + 273.15
    T_ref = T_ref_C + 273.15
    return np.exp((E_a / _k_B) * (1.0 / T_ref - 1.0 / T))


def _quat_multiply(q1, q2):
    """Hamilton product q1 ⊗ q2.  q = [w, x, y, z]."""
    w1, x1, y1, z1 = q1
    w2, x2, y2, z2 = q2
    return np.array([
        w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2,
        w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
        w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2,
        w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2,
    ])


def _random_rotation_quat(max_angle_rad, rng=None):
    """Small random rotation quaternion, uniform on S³.

    Parameters
    ----------
    max_angle_rad : float
    rng : numpy.random.Generator, optional
        If None, uses numpy.random (non-reproducible).
    """
    if rng is None:
        rng = np.random
    axis = rng.standard_normal(3)
    axis = axis / np.linalg.norm(axis)
    angle = rng.uniform(0, max_angle_rad) if hasattr(rng, 'uniform') else np.random.uniform(0, max_angle_rad)
    half = angle / 2.0
    return np.array([np.cos(half), np.sin(half) * axis[0],
                     np.sin(half) * axis[1], np.sin(half) * axis[2]])


# ---------------------------------------------------------------------------
# Grade presets — grounded in the five star-tracker papers
# ---------------------------------------------------------------------------
GRADE_PRESETS = {
    "navigation": {
        # Space-grade CCD/CMOS on a cooled platform (e.g. −20 °C TEC)
        "detector_type":         "ccd",
        "detector_temp_C":       -20.0,        # °C   typical cooled star tracker
        "dose_rate_krad_yr":     0.5,          # krad(Si)/yr  LEO 500 km behind shielding
        "dose_threshold_krad":   60.0,         # krad(Si)     Cao 2018
        "dark_rate_below":       0.5,          # e⁻/day       slow linear (Cao Fig 12)
        "dark_rate_above_scale": 300.0,        # e⁻/day/√krad exponential growth
        "hot_pixel_rate":        0.01,         # 1/day        DDD-driven accumulation
        "rts_fraction_ref":      0.02,         # @1e9 p+/cm²  fraction of pixels with RTS
        "throughput_decay_per_krad": 0.001,    # 1/krad  Liebe 1999: <1% per 100 krad
        "base_noise_angle":      0.5,          # arcsec       BOL attitude noise
        "read_noise_e":          3.0,          # e⁻           CCD read noise floor
        "full_well_e":           120e3,        # e⁻           full well capacity
        "cte_initial":           0.999997,     # —            BOL charge transfer eff.
        "cte_damage_coeff":      5e-5,         # 1/krad(Si)   CTE loss per krad
        "star_signal_e":         500.0,        # e⁻           typical 8th-mag star
        "ddd_dark_rate":         0.001,        # e⁻/pix/krad  low (cooled, rad-hard)
        "description": "Space-grade cooled CCD/CMOS (GEO / deep-space, TEC −20°C)"
    },
    "cubesat_cmos": {
        # COTS CMOS without active cooling (e.g. CubeSat)
        "detector_type":         "cmos",
        "detector_temp_C":       10.0,         # °C   uncooled in LEO
        "dose_rate_krad_yr":     3.0,          # krad(Si)/yr  LEO 500 km, thin shielding
        "dose_threshold_krad":   60.0,
        "dark_rate_below":       2.0,          # e⁻/day
        "dark_rate_above_scale": 600.0,        # e⁻/day/√krad
        "hot_pixel_rate":        0.05,         # 1/day
        "rts_fraction_ref":      0.05,
        "throughput_decay_per_krad": 0.005,    # 1/krad  cubesat: thinner shielding
        "base_noise_angle":      2.0,          # arcsec
        "read_noise_e":          10.0,         # e⁻  CMOS read noise
        "full_well_e":           15e3,         # e⁻  smaller pixel FWC
        "cte_initial":           1.0,          # CMOS: no CTE concern
        "cte_damage_coeff":      0.0,
        "star_signal_e":         300.0,        # e⁻  smaller aperture, lower signal
        "ddd_dark_rate":         0.01,         # e⁻/pix/krad  higher (uncooled, COTS)
        "description": "COTS CMOS, uncooled (LEO CubeSat)"
    },
    "radiation_heavy": {
        # Jovian / Van Allen belt, heavily shielded but extreme flux
        "detector_type":         "cid",
        "detector_temp_C":       -30.0,        # °C   aggressively cooled
        "dose_rate_krad_yr":     500.0,        # krad(Si)/yr  e.g. Europa orbit
        "dose_threshold_krad":   60.0,
        "dark_rate_below":       1.0,          # e⁻/day  (cooled suppresses baseline)
        "dark_rate_above_scale": 2000.0,       # e⁻/day/√krad
        "hot_pixel_rate":        0.5,          # 1/day   extreme flux
        "rts_fraction_ref":      0.15,
        "throughput_decay_per_krad": 0.02,     # 1/krad  heavy radiation environment
        "base_noise_angle":      5.0,          # arcsec
        "read_noise_e":          350.0,        # e⁻  CID read noise (Jerebets 2006)
        "full_well_e":           200e3,
        "cte_initial":           1.0,          # CID: no CTE concern
        "cte_damage_coeff":      0.0,
        "star_signal_e":         500.0,        # e⁻  large aperture, high-quality
        "ddd_dark_rate":         0.05,         # e⁻/pix/krad  extreme flux env.
        "description": "Rad-hard CID, aggressive cooling (Jovian / Van Allen)"
    },
}


class StarTrackerPrognostics(sysModel.SysModel):
    """Star tracker radiation degradation model.

    Intercepts star tracker attitude output and applies time-dependent
    degradation driven by cumulative radiation dose, detector temperature,
    and detector technology (CCD / CMOS / CID).

    I/O
    ---
    sensorInMsg      STSensorMsg read  — incoming attitude quaternion
    degradedOutMsg   STSensorMsg write — degraded attitude quaternion
    """

    def __init__(self):
        super().__init__()

        # ---- message I/O ---------------------------------------------------
        self.sensorInMsg    = messaging.STSensorMsgReader()
        self.degradedOutMsg = messaging.STSensorMsg()

        # ---- sensor grade --------------------------------------------------
        self.grade = "navigation"

        # ---- detector & environment ----------------------------------------
        self.detector_type         = "ccd"       # "ccd" | "cmos" | "cid"
        self.detector_temp_C       = -20.0       # °C   operating temperature
        self.temp_ref_C            = 20.0        # °C   reference for Arrhenius

        # ---- dose ----------------------------------------------------------
        self.dose_rate_krad_yr     = 0.5         # krad(Si)/yr  mission avg
        self.dose_threshold_krad   = 60.0        # krad(Si)     Cao 2018

        # ---- dark current --------------------------------------------------
        self.dark_rate_below       = 0.5         # e⁻/day  below threshold
        self.dark_rate_above_scale = 300.0       # e⁻/day  above threshold (Cao 2018 Fig.12 fit)
        self.read_noise_e          = 3.0         # e⁻  read noise floor
        self.integration_time_days = 0.1 / 86400.0  # day  typical star tracker integration
        self.full_well_e           = 120e3       # e⁻  full well capacity
        self.star_signal_e         = 500.0       # e⁻  typical star signal (mV=8, 100ms, 5cm aperture)
        self.ddd_dark_rate         = 0.005       # e⁻/pix/day per unit DDD fluence
        self.max_dark_rate         = 1e6         # e⁻/pix/day  physical saturation cap

        # ---- hot pixels / RTS ----------------------------------------------
        self.hot_pixel_rate        = 0.01        # 1/day
        self.rts_fraction_ref      = 0.02        # at reference DDD fluence
        self.rts_ref_fluence        = 1e9        # 10 MeV p⁺/cm²  reference

        # ---- optics --------------------------------------------------------
        self.throughput_decay_per_krad = 0.001  # 1/krad  Liebe 1999: <1% per 100 krad
        self.throughput_decay      = 0.0         # deprecated; use dose-driven instead
        self.cherenkov_noise_floor = 0.0         # e⁻/pix/s  high-energy env only

        # ---- attitude noise ------------------------------------------------
        self.base_noise_angle      = 0.5         # arcsec  BOL noise
        self.cte_initial           = 0.999997    # BOL charge transfer efficiency
        self.cte_damage_coeff      = 5e-5        # CTE loss / krad(Si)
        self.centroid_jitter_arcsec = 0.05       # arcsec  centroid error per RTS %

        # ---- calibration ---------------------------------------------------
        self.cal_threshold_noise   = 10.0        # arcsec
        self.cal_deadband          = 0.5         # days
        self.residual_fraction     = 0.10        # dark-frame update residual
        self.min_cal_interval      = 1.0         # days
        self.max_noise_hard        = 50.0        # arcsec
        self.max_cal_count         = 200
        self.rul_history_window    = 6

        # ---- thermal-elastic ALFE (N1: GF-7 Wang 2022 + Wang 2025) --------
        self.thermal_alfe_enabled  = False       # enable GF-7 Fourier-series ALFE
        self.thermal_alfe_amp_arcsec = 7.35      # arcsec  Wang 2025: uncorrected thermal drift
        self.thermal_alfe_amp_cal_arcsec = 1.11  # arcsec  Wang 2025: AFTER structural correction
        self.thermal_alfe_harmonics = 3          # GF-7: Fourier harmonics (1-5 typical)
        self.orbital_period_days     = 90.0/1440.0  # 90 min LEO
        # calibration validity (N2: GF-7 ~30 days)
        self._beta_calibrated       = None       # beta angle at last calibration

        # ---- runtime state (private) ---------------------------------------
        self._previous_time        = 0.0
        self._last_cal_day         = -999.0
        self._dark_rate_tid        = 0.0          # e⁻/pix/s  TID dark current RATE
        self._dark_rate_ddd        = 0.0          # e⁻/pix/s  DDD dark current RATE
        self._dark_total_tid       = 0.0          # e⁻/pix    TID accumulated (cal residual)
        self._dark_total_ddd       = 0.0          # e⁻/pix    DDD accumulated (cal residual)
        self._hot_pixel_count      = 0.0          # accumulated DDD hot pixels
        self._accumulated_dose_krad = 0.0          # krad(Si)  total accumulated
        self._cal_count            = 0
        self._cal_times            = []
        self._cal_intervals        = []
        self._rul_days             = float('inf')
        self._failure_mode         = "nominal"
        self._current_elapsed_days = 0.0   # for current_noise_arcsec property
        self._base_seed = 45
        self._rng = np.random.default_rng(self._base_seed)
        # standalone mode
        self._input_quat = np.array([1.0, 0.0, 0.0, 0.0])
        self._degraded_quat_buffer = np.array([1.0, 0.0, 0.0, 0.0])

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
                    if isinstance(v, list):
                        setattr(self, k, list(v))
                    else:
                        setattr(self, k, v)
        return

    # ------------------------------------------------------------------
    #  Basilisk interface
    # ------------------------------------------------------------------
    def Reset(self, CurrentSimNanos, seed=None):
        self._previous_time        = 0.0
        self._last_cal_day         = -999.0
        self._dark_rate_tid        = 0.0
        self._dark_rate_ddd        = 0.0
        self._dark_total_tid       = 0.0
        self._dark_total_ddd       = 0.0
        self._hot_pixel_count      = 0.0
        self._accumulated_dose_krad = 0.0
        self._cal_count            = 0
        self._cal_times            = []
        self._cal_intervals        = []
        self._rul_days             = float('inf')
        self._failure_mode         = "nominal"
        self._current_elapsed_days = 0.0
        self._beta_calibrated = None
        self._input_quat = np.array([1.0, 0.0, 0.0, 0.0])
        self._degraded_quat_buffer = np.array([1.0, 0.0, 0.0, 0.0])
        if seed is not None:
            self._rng = np.random.default_rng(seed)
        return

    def UpdateState(self, CurrentSimNanos):
        dt_ns = CurrentSimNanos - self._previous_time if self._previous_time > 0 else 0
        self._previous_time = CurrentSimNanos
        elapsed_days = CurrentSimNanos * 1e-9 / 86400.0
        self._current_elapsed_days = elapsed_days  # for current_noise_arcsec property

        if dt_ns > 0:
            dt_days = dt_ns * 1e-9 / 86400.0

            # ---- 1. dose accumulation --------------------------------------
            d_dose = self.dose_rate_krad_yr * dt_days / 365.25
            self._accumulated_dose_krad += d_dose

            # ---- 2. dark current RATE — piecewise dose response ------------
            # TID: instantaneous rate from Cao (2018) piecewise model.
            # Arrhenius applied ONCE at line 335 (dark_rate_total), not here.
            rate_tid = self._dark_current_rate()  # e⁻/pix/day (pre-Arrhenius)
            self._dark_rate_tid = rate_tid  # raw rate; arrhenius applied downstream
            self._dark_total_tid += rate_tid * _arrhenius_factor(self.detector_temp_C, self.temp_ref_C) * dt_days

            # DDD: separable displacement-damage dark current.
            # NOTE: uses instantaneous dose rate (d_dose/dt) — valid when
            # dose_rate_krad_yr is constant.  For variable-rate environments
            # (orbit-dependent radiation belts), replace with cumulative
            # fluence: Φ_DDD = ∫ φ_p(E)·NIEL(E)·dE·dt → _dark_rate_ddd ∝ Φ_DDD.
            # Phase 2: subscribe to dentonFluxModel output message.
            self._dark_rate_ddd = self.ddd_dark_rate * d_dose / max(dt_days, 1e-9)
            self._dark_total_ddd += self._dark_rate_ddd * dt_days

            # ---- 3. hot pixels (DDD-driven) --------------------------------
            self._hot_pixel_count += (self.hot_pixel_rate
                                      * _arrhenius_factor(self.detector_temp_C, self.temp_ref_C) * dt_days)

        # ---- 4. effective dark current (rate + calibration residual) -------
        arrhenius = _arrhenius_factor(self.detector_temp_C, self.temp_ref_C)
        dark_rate_total = (self._dark_rate_tid + self._dark_rate_ddd) * arrhenius
        # Calibration residual: accumulated dark charge remaining after
        # imperfect dark-frame subtraction.  Grows between calibrations,
        # partially reset by _trigger_calibration (× residual_fraction).
        cal_residual = max(self._dark_total_tid, 0.0) + max(self._dark_total_ddd, 0.0)

        # ---- 5. optical throughput (dose-driven, Liebe 1999: <1%/100krad) ---
        optical_tau = np.exp(-self.throughput_decay_per_krad
                             * self._accumulated_dose_krad)
        cherenkov_bg = self.cherenkov_noise_floor * arrhenius

        # ---- 6. effective SNR-driven attitude noise ------------------------
        # SNR ∝ star_signal / √(dark_per_frame + cal_per_frame + read_noise + ...)
        # Convert rates/accumulated charges → per-frame electrons
        t_int_days = getattr(self, 'integration_time_days', 0.1 / 86400.0)
        dark_per_frame = dark_rate_total * t_int_days       # e⁻/pix → e⁻/frame
        cal_per_frame = cal_residual * t_int_days            # e⁻/pix → e⁻/frame
        effective_signal = optical_tau * self.star_signal_e
        effective_noise = np.sqrt(max(dark_per_frame + cal_per_frame
                                       + self.read_noise_e + cherenkov_bg, 1.0))
        snr_ratio = effective_signal / effective_noise
        snr_ratio_0 = self.star_signal_e / np.sqrt(self.read_noise_e)
        noise_angle = (self.base_noise_angle / 3600.0 * np.pi / 180.0
                       * snr_ratio_0 / max(snr_ratio, 1e-6))

        # ---- 7. RTS centroid error -----------------------------------------
        # RTS pixel fraction ≈ k * Φ_DDD / Φ_ref.
        # NOTE: _accumulated_dose_krad is TID, not DDD fluence.  In LEO/GEO
        # environments (proton/electron dominated) TID and DDD are correlated,
        # so using TID as proxy is approximately valid.  For neutron-dominated
        # environments, replace with a dedicated DDD fluence accumulator.
        rts_fraction = min(self.rts_fraction_ref
                           * self._accumulated_dose_krad
                           / max(self.dose_threshold_krad * 0.1, 0.01),
                           0.40)   # cap at ~40% (RAS 2018)
        centroid_error_rad = (self.centroid_jitter_arcsec / 3600.0
                              * np.pi / 180.0
                              * rts_fraction / max(self.rts_fraction_ref, 1e-6))

        # ---- 8. CCD CTE degradation ----------------------------------------
        if self.detector_type == "ccd":
            cte_current = max(self.cte_initial
                              - self.cte_damage_coeff * self._accumulated_dose_krad,
                              0.990)  # floor: Jerebets 2006 reports CTE=0.9991 at 5 krad
            cte_factor = self.cte_initial / max(cte_current, 1e-6)
            # centroid error ≈ (1-CTE) × N_transfers × pixel_scale
            cte_noise_arcsec = self.base_noise_angle * (cte_factor - 1.0) * 1.0
            cte_noise_rad = cte_noise_arcsec / 3600.0 * np.pi / 180.0
        else:
            cte_noise_rad = 0.0

        # ---- 9. combined attitude noise ------------------------------------
        total_noise_rad = np.sqrt(noise_angle ** 2
                                   + centroid_error_rad ** 2
                                   + cte_noise_rad ** 2)

        # ---- 9a. thermal-elastic ALFE (GF-7 Wang 2022 + Wang 2025) --------
        # Orbit-periodic attitude error from thermal deformation of optical
        # head and mounting structure.  Dominant star tracker error source
        # (~70% per Wang 2025).  Modelled as Fourier series at orbital
        # harmonics.  Amplitude decays after calibration.
        if self.thermal_alfe_enabled:
            alfe_3axis = self._thermal_alfe(elapsed_days)  # (3,) rad
            # RMS over axes for scalar noise model (P9: triaxial aware)
            total_noise_rad = np.sqrt(total_noise_rad ** 2
                                       + np.sum(alfe_3axis ** 2))

        # ---- 10. random perturbation ---------------------------------------
        noise_q = _random_rotation_quat(total_noise_rad, self._rng)

        # ---- 11. read input quaternion -------------------------------------
        raw_q = self._input_quat.copy()
        if self.sensorInMsg.isLinked():
            rawMsg = self.sensorInMsg()
            raw_q = np.array(rawMsg.qInrtl2Case, dtype=np.float64)

        degraded_q = _quat_multiply(raw_q, noise_q)
        degraded_q /= np.linalg.norm(degraded_q)

        # ---- 12. calibration trigger ---------------------------------------
        noise_arcsec = total_noise_rad * 3600.0 * 180.0 / np.pi
        if (noise_arcsec > self.cal_threshold_noise and
                elapsed_days - self._last_cal_day >= self.cal_deadband):
            self._trigger_calibration(elapsed_days)

        # ---- 13. RUL + failure ---------------------------------------------
        self._predict_rul(elapsed_days)
        self._evaluate_failure(noise_arcsec, optical_tau)

        # ---- 14. write output ----------------------------------------------
        degradedMsg = messaging.STSensorMsgPayload()
        degradedMsg.timeTag = CurrentSimNanos
        degradedMsg.qInrtl2Case = degraded_q.tolist()
        if self.moduleID != 0:
            self.degradedOutMsg.write(degradedMsg, CurrentSimNanos, self.moduleID)
        self._degraded_quat_buffer = degraded_q.copy()
        return

    # ------------------------------------------------------------------
    #  dark current step — piecewise dose response (Cao 2018)
    # ------------------------------------------------------------------
    def _dark_current_rate(self):
        """Compute instantaneous dark-current RATE [e⁻/pix/day] from dose.

        Below dose_threshold_krad: slow linear increase (Cao 2018 Fig 12).
        Above dose_threshold_krad: exponential growth (colour-centre cascade).
        The exponential coefficient 0.05 [/krad] is a fit to Cao 2018 Fig.12
        dark-current growth slope in the 60-150 krad region.
        Arrhenius temperature scaling is applied separately by the caller.

        **Physical saturation cap**: dark current cannot exceed the pixel full-well
        capacity per day (~1e5 e⁻/pix/day).  At this point every pixel is saturated
        within one frame — stars are undetectable regardless.  This cap prevents
        numerical overflow in extreme-dose scenarios (e.g., 500 krad/yr × 5 yr).
        """
        D = self._accumulated_dose_krad
        D_th = self.dose_threshold_krad

        if D < D_th:
            rate = self.dark_rate_below * (1.0 + D / max(D_th, 0.01))
        else:
            excess = D - D_th
            # Continuous transition: use (exp(α·excess) - 1) so rate = baseline
            # at D = D_th, avoiding the 300× step discontinuity.
            rate_at_threshold = self.dark_rate_below * 2.0
            # Clip excess to prevent numerical overflow.
            # exp(0.05 × excess) with excess > 300 → exp(15) ≈ 3.3e6 already
            # saturates any realistic detector.  Cap excess at 300 krad above
            # threshold (equivalent to ~360 krad total dose).
            excess_clipped = min(excess, 300.0)
            rate = (rate_at_threshold
                    + self.dark_rate_above_scale * (np.exp(0.05 * excess_clipped) - 1.0))
            # Physical upper bound: pixel full-well capacity per day.
            # Typical CMOS pixel full well ≈ 10⁴–10⁵ e⁻.  If dark current
            # reaches 1e6 e⁻/pix/day, every pixel saturates within 0.1 s.
            max_rate = getattr(self, 'max_dark_rate', 1e6)
            rate = min(rate, max_rate)

        return max(rate, 0.0)

    # ------------------------------------------------------------------
    #  calibration
    # ------------------------------------------------------------------
    def _thermal_alfe(self, elapsed_days):
        """GF-7 Wang 2022: orbit-periodic ALFE from thermal deformation.

        Fourier series at orbital harmonics with amplitude from Wang 2025.
        After calibration the amplitude drops from ~7.35" to ~1.11".
        N2: calibration validity decays as beta angle drifts from calibration point.
        """
        t_orbit = elapsed_days
        omega_0 = 2.0 * np.pi / self.orbital_period_days
        # calibration validity: beta-drift attenuation (GF-7 ~30 days)
        if self._beta_calibrated is not None:
            # approximate beta drift from orbital precession (~0.5 deg/day LEO)
            beta_drift_days = abs(elapsed_days - self._beta_calibrated)
            validity = max(0.0, 1.0 - beta_drift_days / 30.0)  # GF-7: ~30 day validity
            amp_effective = (self.thermal_alfe_amp_cal_arcsec
                           + validity * (self.thermal_alfe_amp_arcsec
                                        - self.thermal_alfe_amp_cal_arcsec))
        else:
            amp_effective = self.thermal_alfe_amp_arcsec  # never calibrated

        # GF-7: ALFE is primarily pitch/yaw (Y/Z axes); roll (X) less affected
        weights = np.array([0.3, 1.0, 0.8])  # [roll, pitch, yaw] sensitivity
        alfe_3axis = np.zeros(3)
        for k in range(1, self.thermal_alfe_harmonics + 1):
            phase_k = k * omega_0 * t_orbit
            alfe_3axis += (amp_effective / self.thermal_alfe_harmonics
                          * weights * np.sin(phase_k))
        return alfe_3axis / 3600.0 * np.pi / 180.0  # arcsec → rad, (3,)

    def _trigger_calibration(self, elapsed_days):
        self._cal_count += 1
        interval = elapsed_days - (self._cal_times[-1] if self._cal_times else 0.0)
        self._cal_times.append(elapsed_days)
        self._cal_intervals.append(interval)
        self._last_cal_day = elapsed_days
        # dark frame update reduces accumulated dark signal residual
        self._dark_total_tid *= self.residual_fraction
        self._dark_total_ddd *= self.residual_fraction
        # N2: record elapsed_days at calibration (simplified beta proxy).
        # NOTE (P10): GF-7 uses solar beta angle for thermal drift validity;
        # using elapsed_days is a correct proxy for sun-sync orbits (beta ≈
        # constant) but NOT for high-inclination orbits where beta varies ±75°
        # over a year.  Full fix: store orbit beta angle from ephemeris.
        self._beta_calibrated = elapsed_days
        return

    def _predict_rul(self, elapsed_days):
        """Ground-truth RUL from dose-driven dark current growth.

        Dark current grows with accumulated dose (Cao 2018 piecewise).
        RUL = time until dose reaches 2× threshold (criterion E) or
        attitude noise exceeds max_noise_hard (criterion B).
        """
        if self._failure_mode != "nominal":
            self._rul_days = 0.0
            return

        dose_current = self._accumulated_dose_krad
        dose_rate = max(self.dose_rate_krad_yr, 1e-9)
        dose_remaining = self.dose_threshold_krad * 2 - dose_current
        if dose_remaining <= 0:
            self._rul_days = 0.0
            return

        # Dose-driven RUL: linear at current dose rate
        rul_dose = dose_remaining / dose_rate * 365.25

        prev_rul = self._rul_days
        new_rul = rul_dose
        self._rul_days = min(prev_rul, new_rul)
        return

    def _evaluate_failure(self, noise_arcsec, optical_tau):
        failures = []
        if len(self._cal_intervals) > 0 and self._cal_intervals[-1] < self.min_cal_interval:
            failures.append(("A", 0.0))  # interval already below min — immediate
        if noise_arcsec > self.max_noise_hard:
            # RUL_B: linear extrapolation from current noise growth
            margin = self.max_noise_hard - noise_arcsec
            dose_rate = max(self.dose_rate_krad_yr, 1e-9)
            rul_b = margin / (self.dark_rate_above_scale * dose_rate / 365.25) * 365.25
            failures.append(("B", max(rul_b, 0.0)))
        if self._cal_count >= self.max_cal_count:
            failures.append(("C", 0.0))
        if optical_tau < 0.10:
            failures.append(("D", 0.0))  # already below 10% throughput
        # RUL_D (informational only — not a failure unless optical_tau < 0.10):
        # compute and store for telemetry, but do NOT append to failures.
        _rul_d = float('inf')
        decay_rate = self.throughput_decay_per_krad * self.dose_rate_krad_yr / 365.25
        if decay_rate > 1e-15:
            t_fail = np.log(10.0) / decay_rate
            _rul_d = max(t_fail - self._current_elapsed_days, 0.0)
        # E: dose exceeds detector qualification limit
        if self._accumulated_dose_krad > self.dose_threshold_krad * 2:
            failures.append(("E", 0.0))
        if failures:
            failures.sort(key=lambda x: x[1])
            self._failure_mode = failures[0][0]
            self._rul_days = min(self._rul_days, failures[0][1])
        else:
            self._failure_mode = "nominal"
        return

    # ------------------------------------------------------------------
    #  standalone helpers
    # ------------------------------------------------------------------
    def set_input_quat(self, q):
        """Set input quaternion for standalone testing.  q = [w,x,y,z]."""
        self._input_quat = np.asarray(q, dtype=np.float64)
        return

    def get_degraded_quat(self):
        """Return last degraded output quaternion (standalone use)."""
        return self._degraded_quat_buffer.copy()

    @property
    def cal_count(self): return self._cal_count

    @property
    def cal_intervals(self): return list(self._cal_intervals)

    @property
    def dark_current(self):
        arrhenius = _arrhenius_factor(self.detector_temp_C, self.temp_ref_C)
        return float((self._dark_rate_tid + self._dark_rate_ddd) * arrhenius)

    @property
    def hot_pixel_count(self): return float(self._hot_pixel_count)

    @property
    def accumulated_dose_krad(self): return float(self._accumulated_dose_krad)

    @property
    def rul_days(self): return float(self._rul_days)

    @property
    def failure_mode(self): return self._failure_mode

    @property
    def current_noise_arcsec(self):
        """Estimated attitude noise [arcsec] from current SNR degradation."""
        arrhenius = _arrhenius_factor(self.detector_temp_C, self.temp_ref_C)
        dark_rate_total = (self._dark_rate_tid + self._dark_rate_ddd) * arrhenius
        # Use last-known elapsed days (tracked in UpdateState)
        elapsed = self._current_elapsed_days
        optical_tau = np.exp(-self.throughput_decay_per_krad
                             * self._accumulated_dose_krad)
        effective_signal = optical_tau * self.star_signal_e
        effective_noise = np.sqrt(max(dark_rate_total * self.integration_time_days
                                       + self.read_noise_e, 1.0))
        snr_ratio = effective_signal / max(effective_noise, 1e-6)
        snr_ratio_0 = self.star_signal_e / np.sqrt(max(self.read_noise_e, 1e-6))
        noise_rad = (self.base_noise_angle / 3600.0 * np.pi / 180.0
                     * snr_ratio_0 / max(snr_ratio, 1e-6))
        return float(noise_rad * 3600.0 * 180.0 / np.pi)
