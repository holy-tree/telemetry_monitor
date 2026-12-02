"""Advance the official Basilisk spacecraft model on a nanosecond clock."""

from argparse import ArgumentParser
from contextlib import redirect_stdout
import json
from math import cos, radians, sqrt
import sys

import numpy as np


def samples(rate):
    from Basilisk.architecture import messaging
    from Basilisk.simulation import eclipse, magneticFieldCenteredDipole, spacecraft
    from Basilisk.utilities import RigidBodyKinematics as rbk
    from Basilisk.utilities import SimulationBaseClass, simIncludeGravBody, simSetPlanetEnvironment

    clock = SimulationBaseClass.SimBaseClass()
    period = round(1e9 / rate)
    clock.CreateNewProcess("dynamics").addTask(clock.CreateNewTask("orbit", period))
    craft = spacecraft.Spacecraft()
    craft.ModelTag = "telemetry-spacecraft"
    craft.hub.mHub = 100.0
    craft.hub.IHubPntBc_B = [[20., 0., 0.], [0., 25., 0.], [0., 0., 30.]]
    gravity = simIncludeGravBody.gravBodyFactory()
    earth = gravity.createEarth()
    earth.isCentralBody = True
    gravity.addBodiesTo(craft)
    radius = 7_000_000.
    craft.hub.r_CN_NInit = [[radius], [0.], [0.]]
    craft.hub.v_CN_NInit = [[0.], [sqrt(earth.mu / radius)], [0.]]
    craft.hub.omega_BN_BInit = [[0.], [-sqrt(earth.mu / radius**3)], [0.]]

    earth_state = messaging.SpicePlanetStateMsgPayload()
    earth_state.PlanetName = "earth"
    earth_message = messaging.SpicePlanetStateMsg().write(earth_state)
    sun_state = messaging.SpicePlanetStateMsgPayload()
    sun_state.PlanetName = "sun"
    sun_position = np.array([0., 149_597_870_700., 0.])
    sun_state.PositionVector = sun_position.tolist()
    sun_message = messaging.SpicePlanetStateMsg().write(sun_state)

    magnetic = magneticFieldCenteredDipole.MagneticFieldCenteredDipole()
    magnetic.ModelTag = "earth-magnetic-field"
    simSetPlanetEnvironment.centeredDipoleMagField(magnetic, "earth")
    magnetic.addSpacecraftToModel(craft.scStateOutMsg)

    shadow = eclipse.Eclipse()
    shadow.ModelTag = "earth-shadow"
    shadow.sunInMsg.subscribeTo(sun_message)
    shadow.addPlanetToModel(earth_message)
    shadow.addSpacecraftToModel(craft.scStateOutMsg)

    clock.AddModelToTask("orbit", craft, 3)
    clock.AddModelToTask("orbit", magnetic, 2)
    clock.AddModelToTask("orbit", shadow, 1)
    clock.InitializeSimulation()
    # Eight illustrative probe directions; the embedded model converts incidence to voltage.
    normals = np.array([(x, y, z) for x in (1., -1.) for y in (1., -1.) for z in (1., -1.)]) / sqrt(3)
    seq = 0
    while True:
        clock.ConfigureStopTime(seq * period)
        clock.ExecuteSimulation()
        state = craft.scStateOutMsg.read()
        inertial_to_body = rbk.MRP2C(state.sigma_BN)
        position = np.asarray(state.r_BN_N, dtype=float)
        to_sun = sun_position - position
        sun_body = inertial_to_body @ (to_sun / np.linalg.norm(to_sun))
        sunlight = float(shadow.eclipseOutMsgs[0].read().shadowFactor)
        field_body = inertial_to_body @ magnetic.envOutMsgs[0].read().magField_N
        yield {
            "seq": seq,
            "omega": list(state.omega_BN_B),
            "position_m": position.tolist(),
            "specific_force_mps2": list(state.nonConservativeAccelpntB_B),
            "magnetic_field_nT": (field_body * 1e9).tolist(),
            "quaternion": rbk.MRP2EP(state.sigma_BN).tolist(),
            "star_blinded": bool(sunlight > 0 and sun_body[0] > cos(radians(20))),
            "sun_incidence": (np.maximum(0, normals @ sun_body) * sunlight).tolist(),
            "sunlight": sunlight,
        }
        seq += 1


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--rate", type=int, required=True)
    args = parser.parse_args()
    output = sys.stdout
    with redirect_stdout(sys.stderr):
        frames = samples(args.rate)
        for line in sys.stdin:
            count = int(line)
            if not 1 <= count <= 50:
                raise ValueError("invalid sample batch size")
            print(json.dumps([next(frames) for _ in range(count)], allow_nan=False), file=output, flush=True)


if __name__ == "__main__":
    main()
