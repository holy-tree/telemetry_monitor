"""Adapt one telemetry run to the ESA custom evaluation contract."""

from .devices import device_channels


def channel_id(sensor, channel):
    return f"{sensor}_{channel}"


def export_evaluation(samples, sample_rate_hz):
    """Return the request header, observed truth, and injection log for one run."""
    first = samples[0]
    sensor, run_id = first["sensor"], first["run_id"]
    times = {row["seq"]: row["t_s"] for row in samples}
    origin = first["t_s"] - first["seq"] / sample_rate_hz

    def next_boundary(seq):
        return times.get(seq + 1, origin + (seq + 1) / sample_rate_hz)

    header = dict(schema_version="0.1", time_unit="unix_s", run_id=run_id,
                  window=dict(start_s=first["t_s"], end_s=next_boundary(samples[-1]["seq"])),
                  channels=[dict(id=channel_id(sensor, c["id"]), unit=c["unit"])
                            for c in device_channels(sensor)])
    truth, injections, previous = [], {}, {}
    for sample in samples:
        seq, start = sample["seq"], sample["t_s"]
        for fault in sample["faults"]:
            event_id = fault["id"]
            channels = [channel_id(sensor, ch) for ch in fault["channels"]]
            if event_id not in injections:
                injections[event_id] = dict(event_id=event_id, channels=channels, **{
                    key: fault[key] for key in ("kind", "source", "start_s", "end_s", "amplitude")})
            if fault["effective"] is not True:
                continue
            for channel in channels:
                key = event_id, channel
                if key in previous and previous[key][0] == seq - 1:
                    fragment = previous[key][1]
                    fragment["end_s"] = next_boundary(seq)
                else:
                    fragment = dict(event_id=event_id, channel=channel, category="Anomaly",
                                    start_s=start, end_s=next_boundary(seq))
                    truth.append(fragment)
                previous[key] = (seq, fragment)
    return header, truth, list(injections.values())
