import dataclasses
from typing import Any, Dict, Optional

from requests import get as rget

from unified_respondd import logger
from unified_respondd.backends import REQUEST_TIMEOUT
from unified_respondd.model import Accesspoint, Accesspoints


@dataclasses.dataclass
class ControllerConfig:
    """The UISP specific part of the configuration file.
    Attributes:
        controller_url: The UISP API URL, e.g. https://uisp.example.org/nms/api/v2.1
        token: The UISP API token.
        fallback_domain: The domain of all devices.
    """

    controller_url: str
    # Keep credentials out of logs
    token: str = dataclasses.field(repr=False)
    fallback_domain: str = "uisp_respondd_fallback"

    @classmethod
    def from_dict(cls, cfg: Dict[str, str]) -> "ControllerConfig":
        return cls(
            controller_url=cfg["controller_url"],
            token=cfg["token"],
            fallback_domain=cfg.get("fallback_domain", "uisp_respondd_fallback"),
        )


def scrape(url, token):
    """returns remote json"""
    try:
        return rget(
            url, headers={"X-Auth-Token": token}, timeout=REQUEST_TIMEOUT
        ).json()
    except Exception as ex:
        logger.error("Error: %s" % (ex))
        return ""


def get_hostname(json):
    """returns name of device"""
    try:
        return json["identification"]["hostname"] or ""
    except Exception:
        return ""


def get_mac(json):
    """returns name of device"""
    try:
        return json["identification"]["mac"] or ""
    except Exception:
        return ""


def get_location(json):
    """returns location of device"""
    try:
        location = json["location"]
        return location["latitude"] or 0, location["longitude"] or 0
    except Exception:
        return 0, 0


def get_firmware(json):
    """returns the firmware version, empty if UISP does not know it"""
    try:
        fw = json.get("identification", {}).get("firmwareVersion")
        if fw:
            return str(fw)
        return ""
    except Exception:
        return ""


def get_model(json):
    """returns the model"""
    try:
        ident = json.get("identification", {})
        model = ident.get("model")
        model_name = ident.get("modelName")
        dev_type = ident.get("type")

        if model and str(model).upper() != "UNKNOWN":
            return str(model)
        if model_name and str(model_name).lower() != "unknown":
            return str(model_name)
        if dev_type:
            return str(dev_type)
        return "UNKNOWN"
    except Exception:
        return "UNKNOWN"


def get_device_type(json):
    try:
        dev_type = json.get("identification", {}).get("type")
        if dev_type:
            return str(dev_type)
        return "unknown"
    except Exception:
        return "unknown"


def get_device_status(json):
    """Extract device status: active, disconnected, unauthorized, disabled, unknown"""
    try:
        status = json.get("overview", {}).get("status")
        if status:
            return str(status).lower()
        return "unknown"
    except Exception:
        return "unknown"


def get_uptime(json, interfaces: Any = None):
    """returns the uptime from overview or interfaces (serviceUptime)"""
    try:
        overview = json.get("overview", {})
        uptime = overview.get("uptime")
        if uptime is None:
            uptime = overview.get("serviceUptime")
        if uptime is None:
            uptime = get_uptime_from_interfaces(interfaces)
        if uptime is None:
            return None

        uptime = _as_int(uptime, 0)
        if uptime <= 0:
            return None

        # UISP instances may report uptime in ms. Convert when value is implausibly high for seconds.
        if uptime > 10 * 365 * 24 * 60 * 60:
            uptime = int(uptime / 1000)

        # Protect against bogus values from API/device quirks that would render nonsense in meshviewer.
        if uptime > 5 * 365 * 24 * 60 * 60:
            return None
        return max(uptime, 0)
    except Exception:
        return get_uptime_from_interfaces(interfaces)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except Exception:
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except Exception:
        return default


def get_device_id(json):
    try:
        return json.get("identification", {}).get("id")
    except Exception:
        return None


def get_device_statistics(cfg, device_id: str, interval: str = "hour"):
    if not device_id:
        return None
    stats = scrape(
        cfg.controller_url + f"/devices/{device_id}/statistics?interval={interval}",
        cfg.token,
    )
    if isinstance(stats, dict):
        return stats
    return None


def get_device_interfaces(cfg, device_id: str):
    if not device_id:
        return None
    interfaces = scrape(
        cfg.controller_url + f"/devices/{device_id}/interfaces", cfg.token
    )
    if isinstance(interfaces, list):
        return interfaces
    return None


def _get_latest_series_value(series: Any) -> Optional[float]:
    if not isinstance(series, list) or not series:
        return None
    for item in reversed(series):
        if isinstance(item, dict) and item.get("y") is not None:
            return _as_float(item.get("y"), 0.0)
    return None


def get_loadavg(json, stats: Any = None):
    """returns a pseudo loadavg in range 0..1"""
    cpu = get_cpu_percent(json)
    if cpu is not None:
        return round(cpu / 100.0, 3)

    # Fallback for blackBox devices: try UISP statistics endpoint.
    if not stats:
        return None

    utilization = stats.get("utilization", {})
    avg_series = utilization.get("avg") if isinstance(utilization, dict) else None
    latest = _get_latest_series_value(avg_series)
    if latest is None:
        return None
    return round(max(0.0, min(latest, 1.0)), 3)


def get_uptime_from_interfaces(interfaces: Any) -> Optional[int]:
    if not isinstance(interfaces, list):
        return None

    # Prefer wireless/main interfaces where UISP commonly exposes serviceUptime.
    preferred = sorted(
        interfaces,
        key=lambda i: (
            0
            if isinstance(i, dict)
            and i.get("identification", {}).get("name") in ("main", "wlan0", "wlan")
            else 1
        ),
    )

    for interface in preferred:
        if not isinstance(interface, dict):
            continue

        wireless = interface.get("wireless")
        if not isinstance(wireless, dict):
            continue

        uptime = wireless.get("serviceUptime")
        if uptime is None:
            continue

        uptime = _as_int(uptime, 0)
        if uptime <= 0:
            continue

        if uptime > 10 * 365 * 24 * 60 * 60:
            uptime = int(uptime / 1000)
        if uptime > 5 * 365 * 24 * 60 * 60:
            return None
        return uptime

    return None


def get_cpu_percent(json):
    """returns CPU usage in percent from 0..100"""
    raw = json.get("overview", {}).get("cpu")
    if raw is None:
        return None
    value = _as_int(raw, 0)
    return max(0, min(value, 100))


def get_ram_used_percent(json):
    """returns RAM usage in percent from 0..100"""
    raw = json.get("overview", {}).get("ram")
    if raw is None:
        return None
    value = _as_int(raw, 0)
    return max(0, min(value, 100))


def get_client_total(json):
    """returns connected client/station count when available"""
    overview = json.get("overview", {})
    for key in ("stationsCount", "linkStationsCount", "linkActiveStationsCount"):
        raw = overview.get(key)
        if raw is not None:
            value = _as_int(raw, -1)
            if value >= 0:
                return value
    return None


def get_links(links):
    """returns the ids of the devices each device id has an active link to"""
    neighbours = {}
    for link in links if isinstance(links, list) else []:
        try:
            if link.get("state", "active") != "active":
                continue
            ends = [
                link[end]["device"]["identification"]["id"] for end in ("from", "to")
            ]
        except (AttributeError, KeyError, TypeError):  # one end is not a device
            continue
        for device_id, neighbour in (ends, reversed(ends)):
            if neighbour not in neighbours.setdefault(device_id, []):
                neighbours[device_id].append(neighbour)
    return neighbours


def get_accesspoint(device, cfg):
    """returns the Accesspoint for a device. What UISP does not know stays empty.
    There is no traffic: for airFiber UISP swaps the counters of both ends of the
    link from one answer to the next, so they are useless for a graph."""
    device_id = get_device_id(device)
    device_type = get_device_type(device).lower()
    overview = device.get("overview") or {}

    # UISP has no telemetry of blackBox (third party) devices
    stats = interfaces = None
    if device_type != "blackbox":
        if overview.get("cpu") is None:
            stats = get_device_statistics(cfg, device_id, "hour")
        if overview.get("uptime") is None and overview.get("serviceUptime") is None:
            interfaces = get_device_interfaces(cfg, device_id)

    # The station of an airFiber is the other end of the link, not a client
    client_total = get_client_total(device) if device_type != "airfiber" else None
    loadavg = get_loadavg(device, stats)
    ram_used_percent = get_ram_used_percent(device)
    latitude, longitude = get_location(device)
    return Accesspoint(
        name=get_hostname(device),
        mac=get_mac(device),
        latitude=float(latitude),
        longitude=float(longitude),
        domain_code=cfg.fallback_domain,
        firmware=get_firmware(device),
        firmware_base="UISP",
        model=get_model(device),
        uptime=get_uptime(device, interfaces),
        load_avg=round(loadavg, 2) if loadavg is not None else None,
        # Meshviewer computes the memory usage from total/free/buffers,
        # UISP only reports the usage in percent.
        mem_total=100 * 1024 if ram_used_percent is not None else None,
        mem_used=ram_used_percent * 1024 if ram_used_percent is not None else None,
        mem_buffer=0 if ram_used_percent is not None else None,
        client_count=client_total,
        client_count24=0 if client_total is not None else None,
        client_count5=0 if client_total is not None else None,
    )


def get_infos(cfg):
    devices = scrape(cfg.controller_url + "/devices", cfg.token)
    if not isinstance(devices, list):
        return None  # the error is logged by scrape
    accesspoints = {}
    for device in devices:
        try:
            if "Router" in get_hostname(device) or not get_mac(device):
                continue
            if get_device_status(device) != "active":
                continue
            accesspoints[get_device_id(device)] = get_accesspoint(device, cfg)
        except Exception as ex:
            logger.error("Skipping device %s: %r", get_device_id(device), ex)

    if accesspoints:
        links = get_links(scrape(cfg.controller_url + "/data-links", cfg.token))
        for device_id, ap in accesspoints.items():
            ap.neighbour_macs = [
                accesspoints[neighbour].mac
                for neighbour in links.get(device_id, [])
                if neighbour in accesspoints
            ]
    return Accesspoints(accesspoints=list(accesspoints.values()))


def main():
    """This function is the main function, it's only executed if we aren't imported."""
    from unified_respondd import config

    cfg = config.Config.from_dict(config.load_config())
    for controller in cfg.controllers:
        if controller.backend == "uisp":
            print(get_infos(controller.config))


if __name__ == "__main__":
    main()
