#!/usr/bin/env python3
"""Unit tests for unified_respondd/backends/uisp.py module."""

import copy
from unittest.mock import patch

import pytest

from unified_respondd.backends import uisp
from unified_respondd.backends.uisp import (
    ControllerConfig,
    get_client_total,
    get_infos,
    get_links,
    get_loadavg,
    get_model,
    get_uptime,
    get_uptime_from_interfaces,
)

BASE = "https://uisp.example.org/nms/api/v2.1"
UISP_CONFIG = {"controller_url": BASE, "token": "synthetic-token"}


def series(*values):
    return [{"x": i, "y": y} for i, y in enumerate(values)]


def device(i, name, overview=None, **identification):
    return {
        "identification": {
            "id": f"d{i}",
            "hostname": name,
            "name": name,
            "mac": f"fc:ec:da:00:00:0{i}",
            "firmwareVersion": "2.6.0",
            "model": "AF60-LR",
            "type": "airFiber",
            **identification,
        },
        "location": {"latitude": 48.1, "longitude": 11.5},
        "overview": {"status": "active", **(overview or {})},
    }


def link(a, b, state="active"):
    return {
        "from": {"device": {"identification": {"id": a, "name": "some alias"}}},
        "to": {"device": {"identification": {"id": b, "name": "some alias"}}},
        "state": state,
    }


DEVICES = [
    device(1, "AF-A", {"uptime": 1000, "cpu": 20, "ram": 50, "stationsCount": 1}),
    device(2, "AF-B"),
    device(3, "BB", type="blackBox", model="UNKNOWN", firmwareVersion=None),
    device(4, "Router-1"),
    device(5, "OFF", {"status": "disconnected"}),
]
LINKS = [link("d1", "d2"), link("d5", "d1", "disconnected")]
STATS = {"d2": {"utilization": {"avg": series(0.2, 0.456)}}}


@pytest.fixture
def cfg():
    return ControllerConfig.from_dict(UISP_CONFIG)


@pytest.fixture
def api():
    """Serves synthetic UISP API responses and records the requested paths."""
    data = {
        "devices": copy.deepcopy(DEVICES),
        "links": copy.deepcopy(LINKS),
        "requests": [],
    }

    def fake_scrape(url, token):
        assert token == "synthetic-token"
        path = url[len(BASE) :]
        data["requests"].append(path)
        parts = path.split("/")
        if path == "/devices":
            return data["devices"]
        if path == "/data-links":
            return data["links"]
        if path.endswith("/statistics?interval=hour"):
            return STATS.get(parts[2], "")
        if path.endswith("/interfaces"):
            return ""
        raise AssertionError(url)

    with patch.object(uisp, "scrape", fake_scrape):
        yield data


class TestControllerConfig:
    def test_from_dict(self):
        cfg = ControllerConfig.from_dict({**UISP_CONFIG, "controller_port": 443})
        assert cfg.controller_url == BASE
        assert cfg.token == "synthetic-token"
        assert cfg.fallback_domain == "uisp_respondd_fallback"

    def test_fallback_domain(self):
        cfg = ControllerConfig.from_dict({**UISP_CONFIG, "fallback_domain": "ffmuc"})
        assert cfg.fallback_domain == "ffmuc"


class TestScrape:
    @patch("unified_respondd.backends.uisp.rget")
    def test_token_and_timeout(self, rget):
        rget.return_value.json.return_value = [{"id": 1}]
        assert uisp.scrape(BASE + "/devices", "t") == [{"id": 1}]
        rget.assert_called_once_with(
            BASE + "/devices", headers={"X-Auth-Token": "t"}, timeout=30
        )

    @patch("unified_respondd.backends.uisp.rget", side_effect=Exception("timeout"))
    def test_error_is_logged(self, rget):
        with patch.object(uisp.logger, "error") as error:
            assert uisp.scrape(BASE + "/devices", "t") == ""
        error.assert_called_once()


class TestHelpers:
    @pytest.mark.parametrize(
        "identification,model",
        [
            ({"model": "AF60-LR"}, "AF60-LR"),
            ({"model": "UNKNOWN", "modelName": "airFiber 60"}, "airFiber 60"),
            ({"model": "UNKNOWN", "type": "blackBox"}, "blackBox"),
            ({}, "UNKNOWN"),
        ],
    )
    def test_get_model(self, identification, model):
        assert get_model({"identification": identification}) == model

    @pytest.mark.parametrize(
        "overview,uptime",
        [
            ({"uptime": 1000}, 1000),
            ({"serviceUptime": 2000}, 2000),
            ({"uptime": 2_000_000_000}, 2_000_000),  # milliseconds
            ({"uptime": 200_000_000}, None),  # implausible
            ({"uptime": 0}, None),
            ({}, None),
        ],
    )
    def test_get_uptime(self, overview, uptime):
        assert get_uptime({"overview": overview}) == uptime

    def test_uptime_from_preferred_interface(self):
        interfaces = [
            {"identification": {"name": "eth1"}, "wireless": {"serviceUptime": 1}},
            {"identification": {"name": "main"}, "wireless": {"serviceUptime": 5000}},
        ]
        assert get_uptime_from_interfaces(interfaces) == 5000
        assert get_uptime({"overview": {}}, interfaces=interfaces) == 5000

    def test_loadavg_from_cpu(self):
        assert get_loadavg({"overview": {"cpu": 150}}) == 1.0

    def test_loadavg_from_utilization(self):
        stats = {"utilization": {"avg": series(0.2, 0.4567)}}
        assert get_loadavg({"overview": {}}, stats) == 0.457

    def test_loadavg_without_telemetry(self):
        assert get_loadavg({"overview": {}}, None) is None

    def test_client_total(self):
        assert get_client_total({"overview": {"linkStationsCount": 3}}) == 3
        assert get_client_total({"overview": {}}) is None

    def test_links(self):
        links = [
            link("a", "b"),
            link("c", "a"),
            link("b", "a"),
            link("a", "gone", "disconnected"),
            {"from": {"device": None}, "to": {}},
            None,
        ]
        assert get_links(links) == {"a": ["b", "c"], "b": ["a"], "c": ["a"]}

    @pytest.mark.parametrize("links", ["", None, {"error": "x"}])
    def test_no_links(self, links):
        assert get_links(links) == {}


class TestGetInfos:
    def test_devices(self, cfg, api):
        aps = get_infos(cfg).accesspoints
        assert [ap.name for ap in aps] == ["AF-A", "AF-B", "BB"]

    def test_device_with_overview_telemetry(self, cfg, api):
        ap = get_infos(cfg).accesspoints[0]
        assert ap.mac == "fc:ec:da:00:00:01"
        assert ap.model == "AF60-LR"
        assert ap.firmware == "2.6.0"
        assert ap.firmware_base == "UISP"
        assert (ap.latitude, ap.longitude) == (48.1, 11.5)
        assert ap.uptime == 1000
        assert ap.load_avg == 0.2
        assert (ap.mem_total, ap.mem_used, ap.mem_buffer) == (102400, 51200, 0)
        assert (ap.tx_bytes, ap.rx_bytes) == (None, None)
        assert ap.client_count is None  # the station is the other end of the link
        assert ap.domain_code == "uisp_respondd_fallback"

    def test_device_without_overview_telemetry(self, cfg, api):
        ap = get_infos(cfg).accesspoints[1]
        assert ap.load_avg == 0.46
        assert ap.uptime is None

    def test_clients_of_an_access_point(self, cfg, api):
        api["devices"] = [device(6, "AP", {"stationsCount": 4}, type="airMax")]
        [ap] = get_infos(cfg).accesspoints
        assert (ap.client_count, ap.client_count24, ap.client_count5) == (4, 0, 0)

    def test_blackbox_values_are_not_invented(self, cfg, api):
        ap = get_infos(cfg).accesspoints[2]
        assert ap.model == "blackBox"
        assert ap.firmware == ""
        assert (ap.uptime, ap.load_avg, ap.mem_total) == (None, None, None)
        assert (ap.tx_bytes, ap.client_count) == (None, None)
        assert not [path for path in api["requests"] if "d3" in path]

    @pytest.mark.parametrize(
        "broken",
        [
            {"identification": {"mac": None}},
            {"identification": {"hostname": None, "mac": None}},
            {"identification": None},
            {"overview": None},
            {"overview": {"status": "unauthorized"}},
            {"location": {"latitude": "x", "longitude": 1}},
            None,
        ],
    )
    def test_odd_device_costs_only_itself(self, cfg, api, broken):
        if broken is not None:
            odd = device(7, "ODD")
            for key, value in broken.items():
                odd[key] = {**odd[key], **value} if value else value
            broken = odd
        api["devices"].insert(0, broken)
        aps = get_infos(cfg).accesspoints
        assert [ap.name for ap in aps] == ["AF-A", "AF-B", "BB"]

    def test_device_without_location(self, cfg, api):
        api["devices"][0]["location"] = {"latitude": None, "longitude": None}
        ap = get_infos(cfg).accesspoints[0]
        assert (ap.latitude, ap.longitude) == (0, 0)

    def test_neighbours_by_link(self, cfg, api):
        aps = get_infos(cfg).accesspoints
        assert aps[0].neighbour_macs == ["fc:ec:da:00:00:02"]
        assert aps[1].neighbour_macs == ["fc:ec:da:00:00:01"]
        assert aps[2].neighbour_macs == []

    def test_links_fetched_once(self, cfg, api):
        get_infos(cfg)
        assert api["requests"].count("/data-links") == 1

    def test_link_to_unknown_device(self, cfg, api):
        api["links"] = [link("d1", "GONE")]
        assert get_infos(cfg).accesspoints[0].neighbour_macs == []

    def test_no_devices(self, cfg, api):
        api["devices"] = []
        assert get_infos(cfg).accesspoints == []

    def test_controller_error(self, cfg, api):
        api["devices"] = ""  # scrape returns "" on errors
        assert get_infos(cfg) is None
