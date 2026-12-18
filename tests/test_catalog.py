from simulation_agent.api import device_catalog, public_settings
from simulation_agent.core import Settings
from simulation_agent.devices import SOURCES


def test_model_metadata_and_defaults():
    catalog = device_catalog()
    assert set(catalog) == set(SOURCES)
    for name, device in catalog.items():
        assert device["channels"] == list(SOURCES[name].channels)
        assert device["unit"] == SOURCES[name].unit
        assert public_settings(Settings(**device["defaults"])) == device["defaults"]
    assert catalog["battery"]["parameters"]["battery_speed"]["maximum"] == 600
    assert "battery_speed" not in catalog["gyroscope"]["defaults"]
