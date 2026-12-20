from __future__ import annotations

from pathlib import Path

import yaml

from seedemu.compiler import Docker
from seedemu.core import Binding, Emulator, Filter, OptionMode, OptionRegistry
from seedemu.layers import Base, Ebgp, Ibgp, Ospf, Routing
from seedemu.services import WebService


def _render(emulator: Emulator, output: Path) -> Path:
    emulator.render()
    emulator.compile(Docker(), str(output), override=True)
    return output


def _start_script(output: Path, node_dir: str) -> str:
    dockerfile = (output / node_dir / "Dockerfile").read_text()
    for line in dockerfile.splitlines():
        if line.startswith("COPY ") and line.endswith(" /start.sh"):
            digest = line.split()[1]
            return (output / node_dir / digest).read_text()
    raise AssertionError(f"no /start.sh COPY found in {node_dir}/Dockerfile")


def _sysctls(service: dict) -> dict:
    entries = service.get("sysctls") or []
    assert isinstance(entries, list)
    result = {}
    for entry in entries:
        key, value = str(entry).split("=", 1)
        result[key] = value
    return result


def _build_topology(host_factory: bool = False) -> Emulator:
    emu = Emulator()
    base = Base()
    routing = Routing()
    ospf = Ospf()
    ibgp = Ibgp()
    ebgp = Ebgp()
    web = WebService() if host_factory else None

    base.createInternetExchange(100)
    for asn in (150, 151):
        current_as = base.createAutonomousSystem(asn)
        current_as.createNetwork("net0")
        current_as.createRouter("router0").joinNetwork("net0").joinNetwork("ix100")
        current_as.createHost("web").joinNetwork("net0")
        if host_factory:
            web.install(f"web{asn}")
            emu.addBinding(Binding(f"web{asn}", filter=Filter(asn=asn, nodeName="web")))
        ebgp.addRsPeer(100, asn)

    emu.addLayer(base)
    emu.addLayer(routing)
    emu.addLayer(ospf)
    emu.addLayer(ibgp)
    emu.addLayer(ebgp)
    if host_factory:
        emu.addLayer(web)
    return emu


def test_regular_nodes_use_least_privilege_and_compose_sysctls(tmp_path: Path):
    output = _render(_build_topology(), tmp_path)
    raw = (output / "docker-compose.yml").read_text()
    compose = yaml.safe_load(raw)

    assert "privileged" not in raw
    assert "cap_add: ALL" not in raw
    expected_caps = [
        "NET_ADMIN",
        "NET_RAW",
        "NET_BIND_SERVICE",
        "CHOWN",
        "DAC_OVERRIDE",
        "FOWNER",
        "SETUID",
        "SETGID",
        "KILL",
    ]
    regular_services = [
        service for service in compose["services"].values()
        if "cap_add" in service
    ]
    assert regular_services
    for service in regular_services:
        assert service.get("privileged") is None
        assert service.get("cap_drop") == ["ALL"]
        assert service["cap_add"] == expected_caps
        assert "ALL" not in service["cap_add"]
        assert not ({"SYS_ADMIN", "SYS_PTRACE", "SYS_MODULE", "BPF"} & set(service["cap_add"]))

    for node_dir in ("hnode_150_web", "brdnode_150_router0", "rs_ix_ix100"):
        service = compose["services"][node_dir]
        sysctls = _sysctls(service)
        assert sysctls["net.ipv4.ip_forward"] == "1"
        assert sysctls["net.ipv4.conf.all.rp_filter"] == "0"
        assert sysctls["net.ipv4.conf.default.rp_filter"] == "0"
        assert not any(k.startswith("net.ipv4.conf.net0.") for k in sysctls)
        assert all(not key.upper().startswith("SYSCTL_") for key in service.get("environment", []))

        start = _start_script(output, node_dir)
        assert "_sysctl_ensure_path()" in start
        assert "_sysctl_ensure_key()" in start
        assert 'cat "$1" 2>/dev/null' in start
        assert "/proc/sys may be read-only" in start
        assert "echo 0 > /proc/sys" not in start
        assert "sysctl -w net." not in start

    router_dockerfile = (output / "brdnode_150_router0" / "Dockerfile").read_text()
    assert "RUN chmod 755 /etc/bird && chmod 644 /etc/bird/bird.conf" in router_dockerfile


def test_buildtime_and_custom_interface_sysctls_are_idempotent(tmp_path: Path):
    emu = _build_topology()
    host = emu.getLayer("Base").getAutonomousSystem(150).getHost("web")
    host.setOption(
        OptionRegistry().sysctl_netipv4_conf_rp_filter(
            {"all": True, "default": False, "net0": True},
            mode=OptionMode.BUILD_TIME,
        )
    )
    host.setOption(
        OptionRegistry().sysctl_netipv4_udp_rmem_min(
            5000,
            mode=OptionMode.BUILD_TIME,
        )
    )

    output = _render(emu, tmp_path)
    compose = yaml.safe_load((output / "docker-compose.yml").read_text())
    service = compose["services"]["hnode_150_web"]
    sysctls = _sysctls(service)

    # Global keys are still delivered by compose; interface keys stay in start.sh.
    assert sysctls["net.ipv4.conf.all.rp_filter"] == "1"
    assert sysctls["net.ipv4.conf.default.rp_filter"] == "0"
    assert "net.ipv4.conf.net0.rp_filter" not in sysctls
    assert "net.ipv4.udp_rmem_min" not in sysctls

    start = _start_script(output, "hnode_150_web")
    assert "_sysctl_ensure_path /proc/sys/net/ipv4/conf/all/rp_filter 1" in start
    assert "_sysctl_ensure_path /proc/sys/net/ipv4/conf/default/rp_filter 0" in start
    assert "_sysctl_ensure_path /proc/sys/net/ipv4/conf/net0/rp_filter 1" in start
    assert "_sysctl_ensure_key net.ipv4.udp_rmem_min 5000" in start
    assert "echo 0 > /proc/sys" not in start
    assert "sysctl -w net." not in start


def test_bound_host_receives_default_compose_sysctls(tmp_path: Path):
    output = _render(_build_topology(host_factory=True), tmp_path)
    compose = yaml.safe_load((output / "docker-compose.yml").read_text())

    for node_dir in ("hnode_150_web", "hnode_151_web"):
        service = compose["services"][node_dir]
        sysctls = _sysctls(service)
        assert sysctls["net.ipv4.ip_forward"] == "1"
        assert sysctls["net.ipv4.conf.all.rp_filter"] == "0"
        assert sysctls["net.ipv4.conf.default.rp_filter"] == "0"
