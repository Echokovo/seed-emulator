from __future__ import annotations

from hashlib import sha256
from ipaddress import IPv4Network
from os import environ

# Short prefix of the current run, injected by the orchestrator. It is rendered
# into docker network names and used to derive the link subnets of this run, so
# that two runs of the same topology do not collide on network names or on the
# docker IPAM pool.
SEED_PREFIX_ENV = 'SEED_PREFIX'

# Identifier of the current run, injected by the orchestrator. It is rendered
# verbatim into container names ("${RUN_ID}-..."), so one rendered artifact can
# be replayed under a different run id without rendering again.
RUN_ID_ENV = 'RUN_ID'

# Default for-service network prefix of the emulator. Used to tell "the user did
# not pick a prefix" from "the user picked one", see deriveServiceNetPrefix().
DEFAULT_SERVICE_NET_PREFIX = '192.168.66.0/24'

# Second octets available to a run isolated block. Octet 0 stays reserved for
# the default loopback range of the routing layer (10.0.0.0/16), octet 255 stays
# free for user assigned prefixes.
_OCTET_FIRST = 1
_OCTET_COUNT = 254


def getSeedPrefix() -> str:
    """!
    @brief Get the run prefix injected by the orchestrator.

    @returns the prefix, or an empty string if the run is not isolated.
    """
    return environ.get(SEED_PREFIX_ENV, '').strip()


def getRunId() -> str:
    """!
    @brief Get the run id injected by the orchestrator.

    @returns the run id, or an empty string if it was not injected.
    """
    return environ.get(RUN_ID_ENV, '').strip()


def runIsolationEnabled() -> bool:
    """!
    @brief Test if this run carries a prefix, i.e. if addresses should be
    derived per run instead of using the upstream fixed layout.

    @returns True if a run prefix was injected.
    """
    return getSeedPrefix() != ''


def _digest(seed: str = None) -> bytes:
    return sha256((getSeedPrefix() if seed is None else seed).encode('utf-8')).digest()


def _rotatedOctet(value: int, salt: int) -> int:
    """!
    @brief Map a per-run identifier (ASN, IX id) to the second octet of a block.

    Any 254 consecutive values are a bijection onto 1..254, so all identifiers
    of one run keep distinct octets while another run prefix shifts the whole
    map.

    @param value identifier.
    @param salt per run offset.

    @returns second octet.
    """
    return (value + salt) % _OCTET_COUNT + _OCTET_FIRST


def deriveAsSubnetBlock(asn: int, subnetTemplate: str = '10.{}.0.0/16') -> IPv4Network:
    """!
    @brief Derive the address block of an AS for this run.

    The upstream layout puts AS n on "10.{n}.0.0/{mask}". A run prefix rotates
    the second octet, so the same topology rendered under another prefix lands
    on another block. The template must be a /16: the third octet is the subnet
    index used by createNetwork(prefix = "auto").

    @param asn ASN of the AS.
    @param subnetTemplate subnet template configured for this AS.

    @returns address block of this AS.
    """
    template = IPv4Network(subnetTemplate.format(asn))
    if template.prefixlen != 16:
        return template

    first = int(template.network_address) >> 24
    second = _rotatedOctet(asn, _digest()[0])

    return IPv4Network('{}.{}.0.0/16'.format(first, second))


def subnetPoolShift(count: int) -> int:
    """!
    @brief Get the rotation applied to the /24 subnets inside a block.

    Rotating the subnet index keeps the number of usable subnets per AS, and
    makes an overlap between two runs need both a second octet and an index
    collision instead of only a second octet collision.

    @param count number of subnets in the block.

    @returns rotation, in [0, count).
    """
    return _digest()[1] % count if count > 0 else 0


def deriveIxPrefix(ixId: int) -> IPv4Network:
    """!
    @brief Derive the peering LAN prefix of an internet exchange for this run.

    @param ixId id of the IX.

    @returns peering LAN prefix.
    """
    second = _rotatedOctet(ixId, _digest()[0])

    return IPv4Network('10.{}.0.0/24'.format(second))


def deriveServiceNetPrefix() -> IPv4Network:
    """!
    @brief Derive the for-service network prefix for this run.

    @returns for-service network prefix.
    """
    second = _rotatedOctet(int(DEFAULT_SERVICE_NET_PREFIX.split('.')[2]), _digest()[2])

    return IPv4Network('192.168.{}.0/24'.format(second))
