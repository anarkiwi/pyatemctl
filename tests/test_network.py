"""Physical port selection and USB provisioning tests."""

import json
from unittest.mock import MagicMock, Mock

import pytest

from pyatemctl import cli, network, firmware

MAC = "02:00:00:00:00:01"
HOST = "192.0.2.1"
ADDRESS = "198.51.100.4/24"
PORT = {
    "name": "Ethernet",
    "physicallyPresent": 1,
    "macAddress": MAC.upper().replace(":", "-"),
    "id": "0",
    "type": "DHCP",
}
CONFIG = {"address": "198.51.100.4", "netmask": "255.255.255.0", "gateway": "0.0.0.0", "dnsServers": []}


@pytest.fixture(name="api")
def fake_api(monkeypatch):
    """Keep reads independent of the command payload."""
    monkeypatch.setattr(network.usb, "peer", lambda _: HOST)
    monkeypatch.setattr(firmware, "inventory", Mock())
    idle = Mock()
    monkeypatch.setattr(firmware, "require_idle", idle)
    request = Mock(return_value={"interfaces": [{"name": "NcmEthernet"}, PORT]})
    monkeypatch.setattr(firmware, "admin_request", request)
    request.idle = idle
    return request


def test_provision(api):
    """Serialize numeric IDs and flat settings, then verify nested readback."""
    api.side_effect = [api.return_value, {}, {"interfaces": [dict(PORT, type="Static", manualConfig=CONFIG)]}]
    assert cli.main(["network", "configure", "--mac", MAC, "--static", ADDRESS, "--apply"]) == 0
    assert api.call_args_list[1].args == (
        HOST,
        "network/interfaces",
        {"interfaces": [{"id": 0, "type": "Static", **CONFIG}]},
    )
    api.idle.assert_called_once_with(HOST)


def test_hostname(api, monkeypatch, capsys):
    """Use the resolved host for Ethernet administration."""
    monkeypatch.setattr(cli.socket, "gethostbyname", lambda name: HOST if name == "switch.example" else None)
    assert cli.main(["network", "status", "--host", "switch.example"]) == 0
    assert json.loads(capsys.readouterr().out) == PORT
    api.assert_called_once_with(HOST, "network/interfaces")


def test_preflight(api):
    """A plan or an already configured port needs no write."""
    assert network.configure(MAC, address=ADDRESS)["requested"]["manualConfig"] == CONFIG
    assert network.configure(MAC, apply=True) == PORT
    assert all(len(c.args) == 2 for c in api.call_args_list)


def test_require_confirmation(api):
    """Reject stale state and ambiguous ports."""
    with pytest.raises(RuntimeError, match="not confirmed"):
        network.configure(MAC, address=ADDRESS, apply=True)
    api.return_value = {"interfaces": [PORT, PORT]}
    with pytest.raises(RuntimeError, match="one physical"):
        network.ethernet(HOST)


@pytest.mark.parametrize(
    "mac,address",
    [("other", ADDRESS), (MAC, "192.0.2.3/24"), (MAC, "198.51.100.0/24"), (MAC, "224.0.0.1/24")],
)
def test_reject_unsafe_settings(api, mac, address):
    """Fail before sending a PUT to an unexpected port or overlapping network."""
    with pytest.raises(ValueError):
        network.configure(mac, address=address, apply=True)
    api.assert_called_once_with(HOST, "network/interfaces")


def test_json_request(monkeypatch):
    """Use the admin API JSON content type for network writes."""
    conn = MagicMock()
    monkeypatch.setattr(firmware, "HTTPConnection", Mock(return_value=conn))
    response = conn.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.read.return_value = b'{"success":true}'
    firmware.admin_request(HOST, network.ENDPOINT, {"interfaces": []})
    method, path, data, headers = conn.request.call_args.args
    assert (method, path) == ("PUT", "/admin/api/v1/network/interfaces")
    assert json.loads(data) == {"interfaces": []} and headers["Content-Type"] == "application/json"
