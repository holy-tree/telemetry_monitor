"""Advance the official Basilisk spacecraft model on a nanosecond clock."""

from argparse import ArgumentParser
from contextlib import redirect_stdout
import json
from math import sqrt
import sys


def samples(rate):
    from Basilisk.simulation import spacecraft
    from Basilisk.utilities import SimulationBaseClass, simIncludeGravBody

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
    clock.AddModelToTask("orbit", craft)
    clock.InitializeSimulation()
    seq = 0
    while True:
        clock.ConfigureStopTime(seq * period)
        clock.ExecuteSimulation()
        state = craft.scStateOutMsg.read()
        yield {"seq": seq, "omega": list(state.omega_BN_B), "position_m": list(state.r_BN_N)}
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
