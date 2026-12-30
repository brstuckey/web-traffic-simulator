# Web Traffic Simulator
# Copyright (C) 2026 Brian R. Stuckey
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
"""Network section: interface detection + web/egress configuration.

Two independent features share one config file:

* **web** — which networks may reach the control panel (TCP/8080). Enforced
  by a port-8080-scoped nftables ruleset applied through a root-owned
  helper (``netfirewall``). Only port 8080 is ever touched; everything else
  falls through to the existing ruleset.
* **egress** — which NIC crawler traffic leaves from. Enforced by a root
  forward proxy that binds its upstream sockets with ``SO_BINDTODEVICE``.
  ``""`` means "direct" (no proxy, normal routing).

The config lives at ``/var/lib/trafficsim/network.json`` (written by the
app, read by the root helper and the root proxy). Writes are atomic.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import psutil

CONFIG_DIR = Path("/var/lib/trafficsim")
CONFIG_PATH = CONFIG_DIR / "network.json"
NETFIREWALL = "/usr/libexec/trafficsim/netfirewall"
PORT = 8080

# Friendly labels for known interfaces; anything else falls back to its name.
LABELS = {
    "enX0": "LAN (management)",
    "enX1": "Second NIC",
    "tailscale0": "Tailscale",
}

# Interfaces that can carry the control panel / egress (loopback is always
# allowed for the panel and is never offered as a choice).
SKIP_IFACES = {"lo"}


@dataclass
class NetworkState:
    web: list[str]  # interface names allowed to reach the panel
    egress: str     # egress NIC name, "" = direct


def _prefix_to_cidr(netmask: str) -> str:
    bits = sum(bin(int(o)).count("1") for o in netmask.split("."))
    return str(bits)


def detect_interfaces() -> list[dict]:
    """Return usable non-loopback interfaces: name, ip, cidr, label."""
    out: list[dict] = []
    addrs = psutil.net_if_addrs()
    for name in sorted(addrs):
        if name in SKIP_IFACES:
            continue
        for a in addrs[name]:
            if a.family == socket.AF_INET and a.address and not a.address.startswith("127."):
                out.append({
                    "name": name,
                    "ip": a.address,
                    "cidr": f"{a.address}/{_prefix_to_cidr(a.netmask or '255.255.255.0')}",
                    "label": LABELS.get(name, name),
                })
                break
    return out


def _default_state() -> NetworkState:
    # Sensible defaults: the panel is reachable from the LAN + the second
    # NIC (whatever the admin is likely using), egress is direct.
    ifaces = [i["name"] for i in detect_interfaces()]
    web = [n for n in ifaces if n in ("enX0", "enX1")] or ifaces
    return NetworkState(web=web, egress="")


def load_state() -> NetworkState:
    try:
        data = json.loads(CONFIG_PATH.read_text())
        return NetworkState(web=list(data.get("web", [])), egress=str(data.get("egress", "")))
    except Exception:
        return _default_state()


def save_state(state: NetworkState) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    data = {"web": state.web, "egress": state.egress}
    fd, tmp = tempfile.mkstemp(dir=str(CONFIG_DIR), prefix=".network.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.replace(tmp, CONFIG_PATH)  # atomic on the same filesystem
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def apply_web_firewall(admin_ip: str) -> tuple[bool, str]:
    """Invoke the root helper to (re)apply the port-8080 ruleset.

    ``admin_ip`` is always allowed so the caller can't lock themselves out.
    Returns (ok, message).
    """
    if not Path(NETFIREWALL).exists():
        return False, f"netfirewall helper not found at {NETFIREWALL}"
    cmd = ["sudo", "-n", NETFIREWALL, "--admin-ip", admin_ip]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return False, "netfirewall timed out"
    if proc.returncode == 0:
        return True, proc.stdout.strip() or "applied"
    return False, (proc.stderr.strip() or f"netfirewall exited {proc.returncode}")


def clear_web_firewall() -> tuple[bool, str]:
    """Remove the port-8080 ruleset (revert to default accept)."""
    if not Path(NETFIREWALL).exists():
        return False, f"netfirewall helper not found at {NETFIREWALL}"
    try:
        proc = subprocess.run(["sudo", "-n", NETFIREWALL, "--clear"],
                              capture_output=True, text=True, timeout=15)
    except subprocess.TimeoutExpired:
        return False, "netfirewall timed out"
    if proc.returncode == 0:
        return True, proc.stdout.strip() or "cleared"
    return False, (proc.stderr.strip() or f"netfirewall exited {proc.returncode}")


def egress_is_proxied() -> bool:
    """True when crawler traffic should be routed through the egress proxy."""
    return bool(load_state().egress)