#!/usr/bin/env python3
"""Helpers shared by the backends of WiFi controllers (unifi, omada)."""

import re
import time
import unicodedata

from geopy.distance import distance
from geopy.point import Point
from requests import get as rget

from unified_respondd import logger
from unified_respondd.backends import REQUEST_TIMEOUT

# Geocoding results by address, None if there is none: Nominatim must not be asked
# for the same address in every run. Errors are kept for a shorter time.
_locations = {}
LOCATION_SECONDS = 24 * 60 * 60
LOCATION_ERROR_SECONDS = 60 * 60


def get_location_by_address(address, app, attempts=3):
    """This function returns latitude and longitude of a given address.
    Raises ValueError if the address is not found."""
    address = address.strip().removeprefix("geo:")
    # Point would take the numbers of a street address ("Weg 3 5") for coordinates
    if not re.search(r"[^\W\d_]{3,}", address):
        try:
            point = Point().from_string(address)
            return point.latitude, point.longitude
        except ValueError:
            pass
    expires, location = _locations.get(address, (0, None))
    if time.monotonic() >= expires:
        seconds = LOCATION_ERROR_SECONDS  # keeps what was known
        for _ in range(attempts):
            time.sleep(1)
            try:
                geocode = app.geocode(address)
            except Exception as ex:
                logger.debug("Could not ask for the location: %r", ex)
                continue
            location = geocode and (geocode.raw["lat"], geocode.raw["lon"])
            seconds = LOCATION_SECONDS
            break
        _locations[address] = time.monotonic() + seconds, location
    if location is None:
        raise ValueError("no location found")
    return location


def check_ssl_verify(value):
    """requests takes an empty value for "do not verify", so only take clear ones."""
    if not isinstance(value, (bool, str)) or value == "":
        raise ValueError("ssl_verify must be true, false or the path of a CA file")
    return value


def check_bool(cfg, key, default):
    """This function returns an optional switch of the configuration."""
    value = cfg.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be true or false")
    return value


def check_macs(cfg, key):
    """This function returns an optional list of MACs of the configuration, lower case."""
    value = cfg.get(key) or []
    if not isinstance(value, list) or not all(
        re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", str(mac).lower())
        for mac in value
    ):
        raise ValueError(f"{key} must be a list of MACs like 02:00:00:00:00:01")
    return tuple(str(mac).lower() for mac in value)


# The firmware base of the nodes this program reports itself
CONTROLLER_BASES = ("UniFi", "Omada", "UISP")


# The last good nodelist by URL, so one failed fetch doesn't unlink all offloaders
_nodelists = {}
NODELIST_SECONDS = 15 * 60


def scrape(url):
    """This function returns the nodelist. If it cannot be fetched or has no nodes,
    the last good one is returned for NODELIST_SECONDS, then None."""
    try:
        response = rget(url, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()
        nodelist = response.json()
        if not isinstance(nodelist, dict) or not nodelist.get("nodes"):
            raise ValueError("no nodes in the nodelist")
    except Exception as ex:
        logger.warning("Could not fetch the nodelist: %s" % (ex))
        expires, nodelist = _nodelists.get(url, (0, None))
        return nodelist if time.monotonic() < expires else None
    _nodelists[url] = time.monotonic() + NODELIST_SECONDS, nodelist
    return nodelist


def get_offloader(offloader_macs, ffnodes, site_name, detected_mac=None):
    """This function returns the offloader of a site.
    Arguments:
        offloader_macs: The offloader MAC per site name from the configuration.
        ffnodes: The meshviewer.json nodelist.
        site_name: The name of the site in the controller.
        detected_mac: The MAC of a node that looks like the offloader. It is used if
            the configured offloader is missing or not in the nodelist.
    Returns:
        The MAC, the node id and the node of the offloader in the nodelist.
        The node id is None and the node empty if the offloader is not in the nodelist.
        If the AP reaches a Freifunk gateway directly, only the domain is known.
    """
    configured = ((offloader_macs or {}).get(site_name) or "").lower() or None
    for mac in (configured, (detected_mac or "").lower()):
        node = _find_node(ffnodes, mac)
        if node is None:
            continue
        if node.get("is_gateway") and mac != configured:
            domain = node.get("domain")
            return configured, None, {"domain": domain} if domain else {}
        return mac, mac.replace(":", ""), node
    return configured, None, {}


def allowed_offloader(mac, cfg):
    """This function returns the MAC of a detected offloader in lower case, None if the
    configuration does not want it."""
    mac = (mac or "").lower()
    if not mac or not cfg.offloader_autodetect or mac in cfg.offloader_exclude:
        return None
    return mac


# Shorter site names ("Schule") would match nodes of others
MIN_NAME_LENGTH = 10
# A node with the name of the site but farther from the AP belongs to someone else
MAX_NAME_DISTANCE_KM = 1


def find_offloader_by_name(ffnodes, site_name, exclude=(), location=(0, 0)):
    """This function returns the MAC of the only node whose hostname contains the name of
    the site as whole words, None if there is none or more than one. Only letters and
    digits count. An only online node wins over offline ones. Excluded MACs and nodes
    far from the location (latitude, longitude) of the AP don't count."""

    def normalize(name):
        return unicodedata.normalize("NFC", str(name or "")).casefold()

    letters = re.sub(r"[\W_]", "", normalize(site_name))
    if len(letters) < MIN_NAME_LENGTH or not isinstance(ffnodes, dict):
        return None
    # separators may differ, but no letter or digit may touch the name
    name = r"[\W_]*".join(map(re.escape, letters))
    pattern = re.compile(rf"(?<![^\W_]){name}(?![^\W_])")
    nodes = [
        node
        for node in ffnodes.get("nodes") or []
        if pattern.search(normalize(node.get("hostname")))
        and not node.get("is_gateway")
        and (node.get("firmware") or {}).get("base") not in CONTROLLER_BASES
        and (node.get("mac") or "").lower() not in exclude
        and not _is_far(node, location)
    ]
    for candidates in ([node for node in nodes if node.get("is_online")], nodes):
        macs = {node.get("mac") for node in candidates}
        if len(macs) == 1:
            return macs.pop()
    return None


def _is_far(node, location):
    """This function returns whether the node is known to be far from the location."""
    try:
        here = float(location[0]), float(location[1])
        there = node["location"]
        there = float(there["latitude"]), float(there["longitude"])
        if (0, 0) in (here, there):  # unknown
            return False
        return distance(here, there).km > MAX_NAME_DISTANCE_KM
    except (KeyError, TypeError, ValueError):  # no or no valid location
        return False


def _find_node(ffnodes, mac):
    """This function returns the node with the MAC, None without a nodelist or node."""
    if not mac or not isinstance(ffnodes, dict):
        return None
    for node in ffnodes.get("nodes") or []:
        if (node.get("mac") or "").lower() == mac:
            return node
    return None
