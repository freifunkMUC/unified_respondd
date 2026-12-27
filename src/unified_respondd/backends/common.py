#!/usr/bin/env python3
"""Helpers shared by the backends of WiFi controllers (unifi, omada)."""

import re
import time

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


def scrape(url):
    """returns remote json"""
    try:
        return rget(url, timeout=REQUEST_TIMEOUT).json()
    except Exception as ex:
        logger.error("Error: %s" % (ex))


def get_offloader(offloader_macs, ffnodes, site_name):
    """This function returns the offloader of a site.
    Arguments:
        offloader_macs: The offloader MAC per site name from the configuration.
        ffnodes: The meshviewer.json nodelist.
        site_name: The name of the site in the controller.
    Returns:
        The configured MAC, the node id and the node of the offloader in the nodelist.
        The node id is None and the node empty if the offloader is not in the nodelist.
    """
    mac = ((offloader_macs or {}).get(site_name) or "").lower() or None
    try:
        node = next(
            node
            for node in ffnodes["nodes"]
            if mac and (node.get("mac") or "").lower() == mac
        )
    except Exception:  # no nodelist or offloader not in it
        return mac, None, {}
    return mac, mac.replace(":", ""), node
