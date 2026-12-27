#!/usr/bin/env python3

import dataclasses
import re
from typing import Dict, Tuple

from geopy.geocoders import Nominatim
from pyunifi.controller import Controller

from unified_respondd import logger
from unified_respondd.backends.common import (
    allowed_offloader,
    check_bool,
    check_macs,
    check_ssl_verify,
    get_location_by_address,
    get_offloader,
    scrape,
)
from unified_respondd.model import Accesspoint, Accesspoints, Radio

# Connected, upgrading, provisioning. Others are offline or not adopted (yet).
CONNECTED_STATES = (1, 4, 5)


@dataclasses.dataclass
class ControllerConfig:
    """The unifi specific part of the configuration file.
    Attributes:
        controller_url: The unifi controller URL.
        controller_port: The unifi Controller port.
        username: The username for unifi controller.
        password: The password for unifi controller.
        ssid_regex: Only APs broadcasting a matching SSID are reported.
        offloader_mac: The MAC of the offloader per site name.
        nodelist: The meshviewer.json URL to look up the offloaders.
        fallback_domain: The domain used if no offloader is found.
        version: The controller version passed to pyunifi.
        ssl_verify: Whether to verify the TLS certificate of the controller.
        offloader_autodetect: Whether the default gateway of an AP is taken for its
            offloader if none is configured.
        offloader_exclude: The MACs of offloaders that are never detected.
    """

    controller_url: str
    controller_port: int
    username: str
    # Keep credentials out of logs
    password: str = dataclasses.field(repr=False)
    ssid_regex: str
    offloader_mac: Dict[str, str]
    nodelist: str
    fallback_domain: str
    version: str = "v5"
    ssl_verify: bool = True
    offloader_autodetect: bool = True
    offloader_exclude: Tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, cfg: Dict[str, str]) -> "ControllerConfig":
        return cls(
            controller_url=cfg["controller_url"],
            controller_port=cfg["controller_port"],
            username=cfg["username"],
            password=cfg["password"],
            ssid_regex=cfg["ssid_regex"],
            offloader_mac=cfg["offloader_mac"],
            nodelist=cfg["nodelist"],
            fallback_domain=cfg.get("fallback_domain", "unifi_respondd_fallback"),
            version=cfg["version"],
            ssl_verify=check_ssl_verify(cfg["ssl_verify"]),
            offloader_autodetect=check_bool(cfg, "offloader_autodetect", True),
            offloader_exclude=check_macs(cfg, "offloader_exclude"),
        )


def get_client_count_for_ap(ap_mac, clients, cfg):
    """This function returns the number total clients, 2,4Ghz clients and 5Ghz clients connected to an AP."""
    client5_count = 0
    client24_count = 0
    for client in clients:
        if re.search(cfg.ssid_regex, client.get("essid") or "", re.IGNORECASE):
            if client.get("ap_mac", "No mac") == ap_mac:
                # respondd knows two bands, 6 GHz counts as 5 GHz
                if client.get("radio") == "6e" or (client.get("channel") or 0) > 14:
                    client5_count += 1
                else:
                    client24_count += 1
    return client24_count + client5_count, client24_count, client5_count


def get_ap_channel_usage(ssids, cfg):
    """This function returns the channels used for the Freifunk SSIDs.
    The traffic of several matching SSIDs on one radio is added up, 6 GHz is left out."""
    channel5 = None
    rx_bytes5 = None
    tx_bytes5 = None
    channel24 = None
    rx_bytes24 = None
    tx_bytes24 = None
    for ssid in ssids:
        if ssid.get("radio") == "6e":
            continue
        if re.search(cfg.ssid_regex, ssid.get("essid") or "", re.IGNORECASE):
            channel = ssid.get("channel") or 0
            rx_bytes = ssid.get("rx_bytes", 0)
            tx_bytes = ssid.get("tx_bytes", 0)
            if channel > 14:
                channel5 = channel
                rx_bytes5 = (rx_bytes5 or 0) + rx_bytes
                tx_bytes5 = (tx_bytes5 or 0) + tx_bytes
            else:
                channel24 = channel
                rx_bytes24 = (rx_bytes24 or 0) + rx_bytes
                tx_bytes24 = (tx_bytes24 or 0) + tx_bytes

    return channel5, rx_bytes5, tx_bytes5, channel24, rx_bytes24, tx_bytes24


def frequency_from_channel(channel):
    """This function returns the frequency in MHz of a WiFi channel."""
    if channel >= 36:
        return 5000 + (channel) * 5
    else:
        if channel == 14:
            return 2484
        elif channel < 14:
            return 2407 + (channel) * 5


def get_accesspoint(ap, clients, site_name, cfg, ffnodes, geolookup):
    """This function returns the Accesspoint for an AP of the site.
    Returns None if the AP doesn't broadcast the Freifunk SSID."""
    ssids = ap.get("vap_table", None)
    containsSSID = False
    tx = 0
    rx = 0
    if ssids is not None:
        for ssid in ssids:
            if re.search(cfg.ssid_regex, ssid.get("essid") or "", re.IGNORECASE):
                containsSSID = True
                tx = tx + ssid.get("tx_bytes", 0)
                rx = rx + ssid.get("rx_bytes", 0)
    if not containsSSID:
        return None

    (
        client_count,
        client_count24,
        client_count5,
    ) = get_client_count_for_ap(ap.get("mac", None), clients, cfg)

    (
        channel5,
        rx_bytes5,
        tx_bytes5,
        channel24,
        rx_bytes24,
        tx_bytes24,
    ) = get_ap_channel_usage(ssids, cfg)

    lat, lon = 0, 0
    neighbour_macs = []
    if ap.get("snmp_location", None):
        try:
            lat, lon = get_location_by_address(ap["snmp_location"], geolookup)
        except Exception as ex:
            logger.debug(
                "Could not geocode the location of %s: %s",
                ap.get("name"),
                ex,
            )
    offloader_mac, offloader_id, offloader = get_offloader(
        cfg.offloader_mac,
        ffnodes,
        site_name,
        allowed_offloader(ap.get("gateway_mac"), cfg),
    )
    neighbour_macs.append(offloader_mac)
    radios = []
    if channel5:
        radios.append(
            Radio(
                frequency=frequency_from_channel(channel5),
                rx_bytes=rx_bytes5,
                tx_bytes=tx_bytes5,
            )
        )
    if channel24:
        radios.append(
            Radio(
                frequency=frequency_from_channel(channel24),
                rx_bytes=rx_bytes24,
                tx_bytes=tx_bytes24,
            )
        )
    uplink = ap.get("uplink", None)
    if uplink is not None and uplink.get("ap_mac", None) is not None:
        neighbour_macs.append(uplink.get("ap_mac"))
    lldp_table = ap.get("lldp_table", None)
    if lldp_table is not None:
        for lldp_entry in lldp_table:
            if not lldp_entry.get("is_wired", True):
                neighbour_macs.append(lldp_entry.get("chassis_id"))
    return Accesspoint(
        name=ap.get("name", None),
        mac=ap.get("mac", None),
        client_count=client_count,
        client_count24=client_count24,
        client_count5=client_count5,
        latitude=float(lat),
        longitude=float(lon),
        model=ap.get("model", None),
        firmware=ap.get("version", None),
        firmware_base="UniFi",
        uptime=ap.get("uptime", None),
        contact=ap.get("snmp_contact", None),
        load_avg=float(ap.get("sys_stats", {}).get("loadavg_1", 0.0)),
        mem_used=ap.get("sys_stats", {}).get("mem_used", 0),
        mem_buffer=ap.get("sys_stats", {}).get("mem_buffer", 0),
        mem_total=ap.get("sys_stats", {}).get("mem_total", 0),
        tx_bytes=tx,
        rx_bytes=rx,
        gateway=offloader.get("gateway", None),
        gateway6=offloader.get("gateway6", None),
        gateway_nexthop=offloader_id,
        neighbour_macs=neighbour_macs,
        domain_code=offloader.get("domain", cfg.fallback_domain),
        radios=radios,
    )


def get_infos(cfg):
    """This function gathers all the information and returns a list of Accesspoint objects."""
    ffnodes = scrape(cfg.nodelist)
    try:
        c = Controller(
            host=cfg.controller_url,
            username=cfg.username,
            password=cfg.password,
            port=cfg.controller_port,
            version=cfg.version,
            ssl_verify=cfg.ssl_verify,
        )
    except Exception as ex:
        logger.error("Error: %s" % (ex))
        return
    geolookup = Nominatim(user_agent="ffmuc_respondd")
    aps = Accesspoints(accesspoints=[])
    for site in c.get_sites():
        if cfg.version == "UDMP-unifiOS":
            c.site_id = site["name"]
        else:
            try:
                c.switch_site(site["desc"])
            except Exception as ex:
                logger.error("Error: %s" % (ex))
                continue

        try:
            aps_for_site = c.get_aps()
            clients = c.get_clients()
        except Exception as ex:
            logger.error("Error: %s" % (ex))
            continue
        for ap in aps_for_site:
            if (
                ap.get("name", None) is not None
                and ap.get("state", 0) in CONNECTED_STATES
                and ap.get("type", "na") == "uap"
            ):
                try:
                    accesspoint = get_accesspoint(
                        ap, clients, site["desc"], cfg, ffnodes, geolookup
                    )
                except Exception as ex:
                    logger.error("Skipping AP %s: %r", ap.get("mac"), ex)
                    continue
                if accesspoint is not None:
                    aps.accesspoints.append(accesspoint)
    return aps


def main():
    """This function is the main function, it's only executed if we aren't imported."""
    from unified_respondd import config

    cfg = config.Config.from_dict(config.load_config())
    for controller in cfg.controllers:
        if controller.backend == "unifi":
            print(get_infos(controller.config))


if __name__ == "__main__":
    main()
