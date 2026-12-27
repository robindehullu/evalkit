"""The history of this machine's hardware readings. Telegraf reads the machine every second and VictoriaMetrics stores it
(telemetry/, README.md "Hardware history"); this module only asks VictoriaMetrics, at site.toml's [telemetry] url. The
readings of this moment come from evalkit/hw.py."""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import site_config

EVERY_S = 1             # telemetry/telegraf.conf, interval
LAG_S = 3               # a reading is stored within this time; the history ends this long ago, so its end is not a gap
TIMEOUT_S = 10
FIELDS = ("util", "power", "power_max", "temp", "mem_gib", "cpu", "ram_gib", "cpu_t", "ssd_t", "ram_t")


class TelemetryError(Exception):
    """VictoriaMetrics does not answer, or not with what was asked."""


def _queries(w: str) -> dict[str, str]:
    """What each field of a point is in MetricsQL, over a bucket of width `w`."""
    site = site_config.get()

    def gpu(field, over="avg"):
        return f'max({over}_over_time(gpu_{field}{{gpu="0"}}[{w}]))'

    def mean(metric):
        return f"max(avg_over_time({metric}[{w}]))"

    def hottest(chip):
        return mean(f'temp_temp{{sensor=~"{chip}(_.*)?"}}')

    return {"util": gpu("util"), "power": gpu("power_w"), "power_max": gpu("power_w", "max"), "temp": gpu("temp_c"),
            "mem_gib": gpu("mem_used_mib") + " / 1024",
            "cpu": f"100 - {mean('cpu_usage_idle')} - {mean('cpu_usage_iowait')}",
            "ram_gib": f"({mean('mem_total')} - {mean('mem_available')}) / 2^30",
            "cpu_t": f'{mean(f"""temp_temp{{sensor="{site.hwmon_cpu}_package_id_0"}}""")} or {hottest(site.hwmon_cpu)}',
            "ssd_t": hottest(site.hwmon_ssd), "ram_t": hottest(site.hwmon_ram)}


def _ask(params: dict) -> list[dict]:
    url = site_config.get().telemetry_url.rstrip("/") + "/api/v1/query_range"
    try:
        with urllib.request.urlopen(url, urllib.parse.urlencode(params).encode(), timeout=TIMEOUT_S) as r:
            return json.load(r)["data"]["result"]
    except urllib.error.HTTPError as e:
        raise TelemetryError(f"{url}: {e.code} {e.read(500).decode(errors='replace')}") from None
    except (OSError, ValueError, KeyError) as e:
        raise TelemetryError(f"no hardware history from {url}: {e}") from None


def history(minutes: float, n=300) -> dict:
    """The readings of the last `minutes`, averaged over at most n equal time buckets that cover the whole range (sizes
    in GiB). A bucket without readings (the machine or Telegraf was off) is a point with empty values. A bucket is at
    least two readings wide, so that one between two readings is never empty."""
    count = max(1, min(n, int(minutes * 60 // (2 * EVERY_S))))
    width = round(minutes * 60_000 / count)          # ms, as VictoriaMetrics counts time
    end = round((time.time() - LAG_S) * 1000)
    ends = [end - (count - 1 - k) * width for k in range(count)]
    query = ", ".join(f'alias({q}, "{name}")' for name, q in _queries(f"{width}ms").items())
    # nocache: with its cache VictoriaMetrics moves the start and the end to multiples of the step
    found = _ask({"query": f"union({query})", "start": ends[0] / 1000, "end": end / 1000, "step": f"{width}ms",
                  "nocache": 1})
    points = [{"t": (t - width / 2) / 1000, **dict.fromkeys(FIELDS)} for t in ends]
    for series in found:
        for t, v in series["values"]:
            points[round((t * 1000 - ends[0]) / width)][series["metric"]["__name__"]] = float(v)
    if not found:
        points = []
    return {"minutes": minutes, "bucket_s": width / 1000, "points": points}
