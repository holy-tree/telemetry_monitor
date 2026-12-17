from __future__ import annotations


def assess_model_domain_current(
    pack_current_A: float,
    parallel_count: int,
    cell_capacity_Ah: float,
    model_domain_c_rate: float,
    manufacturer_limit_status: str,
) -> dict[str, float | str | bool]:
    if parallel_count <= 0 or cell_capacity_Ah <= 0 or model_domain_c_rate <= 0:
        raise ValueError("parallel count, cell capacity, and model-domain C-rate must be positive")
    cell_current = abs(float(pack_current_A)) / parallel_count
    c_rate = cell_current / cell_capacity_Ah
    exceeded = c_rate > model_domain_c_rate + 1e-12
    return {
        "cell_current_A": cell_current,
        "cell_C_rate": c_rate,
        "model_domain_limit_C": float(model_domain_c_rate),
        "model_domain_exceeded": exceeded,
        "model_domain_status": "outside_model_domain" if exceeded else "inside_model_domain",
        "manufacturer_safety_status": manufacturer_limit_status,
        "manufacturer_safety_conclusion_allowed": False,
    }

