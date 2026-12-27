#!/usr/bin/env python3
"""Unit tests for unified_respondd/backends/common.py module."""

from unittest.mock import Mock, patch

import pytest

from unified_respondd.backends import common
from unified_respondd.backends.common import (
    find_offloader_by_name,
    get_location_by_address,
    get_offloader,
    scrape,
)


class TestGetLocationByAddress:
    """Test the get_location_by_address function."""

    @pytest.fixture(autouse=True)
    def no_known_locations(self):
        with patch.dict(common._locations, clear=True):
            yield

    def test_valid_point_string(self):
        """Test with a valid point string (lat, lon)."""
        address = "48.1351, 11.5820"
        app = Mock()

        lat, lon = get_location_by_address(address, app)
        assert lat == pytest.approx(48.1351, rel=1e-4)
        assert lon == pytest.approx(11.5820, rel=1e-4)

    @patch("unified_respondd.backends.common.time.sleep")
    def test_geocoding_fallback(self, mock_sleep):
        """Test fallback to geocoding when point parsing fails."""
        address = "Munich, Germany"
        app = Mock()
        app.geocode.return_value = Mock(raw={"lat": "48.1351", "lon": "11.5820"})

        lat, lon = get_location_by_address(address, app)
        assert lat == "48.1351"
        assert lon == "11.5820"
        mock_sleep.assert_called_once_with(1)

    @pytest.mark.parametrize("address", ["Weg 3 5", "Hauptstr. 5 12"])
    @patch("unified_respondd.backends.common.time.sleep")
    def test_street_numbers_are_no_coordinates(self, mock_sleep, address):
        app = Mock()
        app.geocode.return_value = Mock(raw={"lat": "48.1", "lon": "11.5"})
        assert get_location_by_address(address, app) == ("48.1", "11.5")

    @patch("unified_respondd.backends.common.time")
    def test_answers_are_kept(self, time):
        time.monotonic.return_value = 0
        app = Mock()
        app.geocode.return_value = None
        for now, calls in ((0, 1), (86399, 1), (86400, 2)):
            time.monotonic.return_value = now
            with pytest.raises(ValueError):
                get_location_by_address("Nowhere", app)
            assert app.geocode.call_count == calls

    @patch("unified_respondd.backends.common.time")
    def test_errors_are_retried_later(self, time):
        time.monotonic.return_value = 0
        app = Mock()
        app.geocode.side_effect = Exception("timeout")
        for now, calls in ((0, 3), (3599, 3), (3600, 6)):
            time.monotonic.return_value = now
            with pytest.raises(ValueError):
                get_location_by_address("Munich", app)
            assert app.geocode.call_count == calls

    @patch("unified_respondd.backends.common.time")
    def test_known_location_survives_an_error(self, time):
        time.monotonic.return_value = 0
        app = Mock()
        app.geocode.return_value = Mock(raw={"lat": "48.1", "lon": "11.5"})
        get_location_by_address("Munich", app)
        app.geocode.side_effect = Exception("down")
        time.monotonic.return_value = 90000
        assert get_location_by_address("Munich", app) == ("48.1", "11.5")

    def test_geo_uri(self):
        assert get_location_by_address("geo:48.137,11.575", None) == (48.137, 11.575)


class TestScrape:
    """Test the scrape function."""

    @pytest.fixture(autouse=True)
    def no_known_nodelists(self):
        with patch.dict(common._nodelists, clear=True):
            yield

    @patch("unified_respondd.backends.common.rget")
    def test_scrape_success(self, mock_rget):
        """Test successful scraping of JSON data."""
        mock_response = Mock()
        mock_response.json.return_value = {"nodes": [{"mac": "00:11:22:33:44:55"}]}
        mock_rget.return_value = mock_response

        result = scrape("http://example.com/api")
        assert result == {"nodes": [{"mac": "00:11:22:33:44:55"}]}
        mock_rget.assert_called_once_with("http://example.com/api", timeout=30)

    @patch("unified_respondd.backends.common.rget")
    @patch("unified_respondd.backends.common.logger.warning")
    def test_scrape_failure(self, mock_logger, mock_rget):
        """Test scraping failure handling."""
        mock_rget.side_effect = Exception("Network error")

        result = scrape("http://example.com/api")
        assert result is None
        mock_logger.assert_called_once()

    @pytest.mark.parametrize(
        "broken", [{}, {"nodes": []}, {"nodes": None}, [], "status"]
    )
    @patch("unified_respondd.backends.common.logger.warning")
    @patch("unified_respondd.backends.common.time")
    @patch("unified_respondd.backends.common.rget")
    def test_last_good_nodelist_is_kept(self, rget, time, warning, broken):
        good = {"nodes": [{"mac": "a"}]}
        time.monotonic.return_value = 0
        rget.return_value = Mock(json=Mock(return_value=good))
        assert scrape("url") == good

        rget.return_value = Mock(json=Mock(return_value=broken))
        if broken == "status":  # an error status with a valid nodelist as body
            rget.return_value.json.return_value = {"nodes": [{"mac": "b"}]}
            rget.return_value.raise_for_status.side_effect = Exception("502")
        time.monotonic.return_value = 899
        assert scrape("url") == good
        assert scrape("other url") is None
        time.monotonic.return_value = 900
        assert scrape("url") is None
        assert warning.call_count == 3


class TestGetOffloader:
    """Test the get_offloader function."""

    NODES = {"nodes": [{"mac": "02:00:00:00:00:01", "domain": "ffmuc_test"}]}

    def test_offloader_in_nodelist(self):
        mac, node_id, node = get_offloader(
            {"Site": "02:00:00:00:00:01"}, self.NODES, "Site"
        )
        assert mac == "02:00:00:00:00:01"
        assert node_id == "020000000001"
        assert node == {"mac": "02:00:00:00:00:01", "domain": "ffmuc_test"}

    def test_offloader_not_in_nodelist(self):
        mac, node_id, node = get_offloader(
            {"Site": "02:00:00:00:00:02"}, self.NODES, "Site"
        )
        assert (mac, node_id, node) == ("02:00:00:00:00:02", None, {})

    def test_no_offloader_for_site(self):
        assert get_offloader({"Other": "x"}, self.NODES, "Site") == (None, None, {})

    def test_no_offloaders_configured(self):
        assert get_offloader(None, self.NODES, "Site") == (None, None, {})

    def test_no_nodelist(self):
        mac, node_id, node = get_offloader({"Site": "02:00:00:00:00:01"}, None, "Site")
        assert (mac, node_id, node) == ("02:00:00:00:00:01", None, {})

    def test_case_of_the_mac_does_not_matter(self):
        nodes = {"nodes": [{"mac": "02:00:00:00:00:AA", "domain": "x"}]}
        mac, node_id, node = get_offloader({"s": "02:00:00:00:00:Aa"}, nodes, "s")
        assert (mac, node_id) == ("02:00:00:00:00:aa", "0200000000aa")
        assert node["domain"] == "x"

    def test_node_without_mac(self):
        nodes = {"nodes": [{"mac": None}, {}, {"mac": "02:00:00:00:00:aa", "x": 1}]}
        assert get_offloader({"s": "02:00:00:00:00:aa"}, nodes, "s")[2]["x"] == 1
        assert get_offloader({}, nodes, "s") == (None, None, {})

    @pytest.mark.parametrize(
        "configured,gateway_mac,expected",
        [
            (None, "02:00:00:00:00:0B", ("02:00:00:00:00:0b", "02000000000b", "b")),
            (
                "02:00:00:00:00:0a",
                "02:00:00:00:00:0b",
                ("02:00:00:00:00:0a", "02000000000a", "a"),
            ),
            (
                "02:00:00:00:00:99",
                "02:00:00:00:00:0b",
                ("02:00:00:00:00:0b", "02000000000b", "b"),
            ),
            (
                "02:00:00:00:00:99",
                "02:00:00:00:00:98",
                ("02:00:00:00:00:99", None, None),
            ),
            (None, "02:00:00:00:00:0c", (None, None, "c")),  # only the domain
            ("02:00:00:00:00:0c", None, ("02:00:00:00:00:0c", "02000000000c", "c")),
            (None, None, (None, None, None)),
        ],
    )
    def test_default_gateway(self, configured, gateway_mac, expected):
        nodes = {
            "nodes": [
                {"mac": None, "domain": "none"},
                {"mac": "02:00:00:00:00:0a", "domain": "a"},
                {"mac": "02:00:00:00:00:0b", "domain": "b", "is_gateway": False},
                {"mac": "02:00:00:00:00:0c", "domain": "c", "is_gateway": True},
            ]
        }
        mac, node_id, node = get_offloader({"s": configured}, nodes, "s", gateway_mac)
        assert (mac, node_id, node.get("domain")) == expected


class TestFindOffloaderByName:
    @pytest.mark.parametrize(
        "site_name,mac",
        [
            ("Town - Parish Hall", "a"),
            ("town_parish-hall", "a"),
            ("Town Library 2", None),  # none
            ("Community", None),  # too short
            ("Refugee Home", None),  # two
            ("Gateway Domain 1", None),
            ("Access Point Bar", None),  # an AP of this program
            ("", None),
            (None, None),
        ],
    )
    def test_names(self, site_name, mac):
        nodes = [
            {"hostname": "ff-Town-ParishHall-Offloader", "mac": "a"},
            {"hostname": "Community", "mac": "b"},
            {"hostname": "Refugee-Home-1", "mac": "c"},
            {"hostname": "Refugee-Home-2", "mac": "d"},
            {"hostname": "Gateway Domain 1", "mac": "e", "is_gateway": True},
            {"hostname": "Access Point Bar", "mac": "f", "firmware": {"base": "Omada"}},
            {"hostname": None, "firmware": None},
        ]
        assert find_offloader_by_name({"nodes": nodes}, site_name) == mac

    @pytest.mark.parametrize("nodelist", [None, "", {}, {"nodes": None}])
    def test_no_nodelist(self, nodelist):
        assert find_offloader_by_name(nodelist, "Town - Parish Hall") is None

    @pytest.mark.parametrize(
        "hostname,found",
        [
            ("ff-Test-Hall-North-1", True),
            ("testhallnorth1.offloader", True),
            ("Test Hall North 12", False),
            ("Test Hall North 1b", False),
            ("oldtesthallnorth1", False),
        ],
    )
    def test_whole_words(self, hostname, found):
        nodes = {"nodes": [{"hostname": hostname, "mac": "a"}]}
        assert find_offloader_by_name(nodes, "Test Hall North 1") == (
            "a" if found else None
        )

    def test_unicode_normalization_and_case(self):
        nodes = {"nodes": [{"hostname": "M\u00fchlen-Stra\u00dfe", "mac": "a"}]}
        assert find_offloader_by_name(nodes, "Mu\u0308hlen STRASSE") == "a"
        assert find_offloader_by_name(nodes, "Muhlen Strasse") is None

    def test_excluded_nodes_do_not_count(self):
        nodes = {
            "nodes": [
                {"hostname": "Town Parish Hall", "mac": "A"},
                {"hostname": "Town Parish Hall cam", "mac": "B"},
            ]
        }
        assert find_offloader_by_name(nodes, "Town Parish Hall") is None
        assert find_offloader_by_name(nodes, "Town Parish Hall", ("b",)) == "A"

    @pytest.mark.parametrize(
        "online,mac",
        [
            ((True, False), "a"),
            ((False, True), "b"),
            ((True, True), None),
            ((False, False), None),
        ],
    )
    def test_online_nodes_first(self, online, mac):
        nodes = {
            "nodes": [
                {"hostname": f"Town Parish Hall {m}", "mac": m, "is_online": on}
                for m, on in zip("ab", online)
            ]
        }
        assert find_offloader_by_name(nodes, "Town Parish Hall") == mac

    def test_only_offline_node(self):
        nodes = {"nodes": [{"hostname": "Town Parish Hall", "mac": "a"}]}
        assert find_offloader_by_name(nodes, "Town Parish Hall") == "a"

    @pytest.mark.parametrize(
        "ap,node,found",
        [
            ((48.1, 11.5), {"latitude": 48.105, "longitude": 11.5}, True),  # 0.6 km
            ((48.1, 11.5), {"latitude": 48.12, "longitude": 11.5}, False),  # 2 km
            (("48.1", "11.5"), {"latitude": 49, "longitude": 11.5}, False),
            ((0, 0), {"latitude": 49, "longitude": 11.5}, True),
            ((48.1, 11.5), {"latitude": 0, "longitude": 0}, True),
            ((48.1, 11.5), None, True),
            ((48.1, 11.5), {"latitude": 999, "longitude": 11.5}, True),  # invalid
        ],
    )
    def test_distance(self, ap, node, found):
        nodes = {
            "nodes": [{"hostname": "Town Parish Hall", "mac": "a", "location": node}]
        }
        mac = find_offloader_by_name(nodes, "Town Parish Hall", location=ap)
        assert mac == ("a" if found else None)

    def test_far_namesake_does_not_count(self):
        nodes = {
            "nodes": [
                {
                    "hostname": "Town Parish Hall",
                    "mac": mac,
                    "location": {"latitude": latitude, "longitude": 11.5},
                }
                for mac, latitude in (("a", 48.1), ("b", 49.0))
            ]
        }
        location = (48.1, 11.5)
        assert (
            find_offloader_by_name(nodes, "Town Parish Hall", location=location) == "a"
        )
