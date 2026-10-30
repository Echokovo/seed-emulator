# Per-run isolation (SEEDV v1 renderer)

This fork (`Echokovo/seed-emulator`) carries a small set of changes on top of
`seed-labs/seed-emulator` so that several runs of the same emulation can share
one docker daemon: container names, docker network names, link subnets and
published host ports are taken from variables injected at start time instead of
being frozen into the rendered files.

> **Answers**: how a deployment machine obtains this renderer, which variables it
> reads, what differs from upstream, and how a run script has to use it.
> **Does not answer**: the design constraints behind the change set, the port
> allocation scheme, or the task structure that consumes the rendered artifacts.

## Deployment

- Clone this fork into the consuming repository as `<repo>/seed-emulator/` and
  check out the pinned commit. The clone is the only renderer in use there; do
  not vendor upstream sources next to it.
- The session image build and the read-only mount of the emulator source both
  refer to that clone, so bumping the pin is a deployment change, not a task
  change.
- The clone is mounted read-only at `/seed-emulator` inside the session
  container. Render into a writable directory: `pip install -e .` and
  `setup.py build` write into the source tree and fail on a read-only mount.

## Injected variables

| Variable | Read at | Effect |
| --- | --- | --- |
| `RUN_ID` | render time | selects the default container naming scheme; the rendered name keeps `${RUN_ID}` as a reference |
| `SEED_PREFIX` | render time | derives the docker network name prefix and the link subnets of this run |
| `SEED_HOST_PORT_BASE` / `SEED_HOST_PORT_*` | start time | substituted by docker compose into the published host ports |

`RUN_ID` and `SEED_PREFIX` are consumed while rendering: a different prefix
needs a new render, a different run id does not. `SEED_HOST_PORT_*` is consumed
by docker compose while starting, so ports can be changed on one rendered
artifact.

## Diff from upstream

The change set is limited to defaults and parameterization; the emulation
semantics are unchanged. With neither `RUN_ID` nor `SEED_PREFIX` set, the
rendered output equals upstream `61acdf4c` except for the internet map default.

| Change | Location | Effect |
| --- | --- | --- |
| `internetMapEnabled` defaults to `False` | `seedemu/compiler/Docker.py` | no `seedemu_internet_map` container, hence no `/var/run/docker.sock` bind mount and no hard coded `8080:8080/tcp` in the output |
| container names carry `${RUN_ID}` | `seedemu/compiler/Docker.py` | default scheme `${RUN_ID}-as{asn}{role}-{displayName}-{primaryIp}`; `{runId}` and literal `${VAR}` references in a custom scheme survive name sanitization |
| docker network names carry `${SEED_PREFIX}` | `seedemu/compiler/Docker.py` | rendered as `name: ${SEED_PREFIX}-net_150_net0`; the compose network key stays the stable `net_150_net0` |
| link subnets are derived per run | `seedemu/core/AutonomousSystem.py`, `seedemu/core/InternetExchange.py`, `seedemu/core/Emulator.py` | instead of `10.{asn}.{id}.0/24` the AS block and the subnet index are rotated by offsets derived from `SEED_PREFIX`; the for-service network moves off `192.168.66.0/24` |
| host ports may be compose variable references | `seedemu/core/Node.py` | `addPortForwarding('${SEED_HOST_PORT_BASE}', 80)` is rendered verbatim |
| overlapping pools are reported | `seedemu/compiler/Docker.py` | the compiler logs a warning when two rendered networks share address space, instead of letting docker refuse the pool later |

`seedemu/core/RunIsolation.py` holds the derivation helpers and the variable
names.

## What a run script has to do

- Export `RUN_ID`, `SEED_PREFIX` and `SEED_HOST_PORT_BASE` before rendering, and
  keep them exported while starting the emulation.
- Compute port offsets in the shell, because compose performs no arithmetic:
  `SEED_HOST_PORT_1=$((SEED_HOST_PORT_BASE + 1))` and reference
  `${SEED_HOST_PORT_1}` from the topology script. Neither `$((...))` nor
  `${BASE}+1` is interpolated by compose.
- Publish only what the run needs: nothing is published unless the topology
  script asks for it. A published port is reachable from the host and from the
  session container via the host bridge gateway; bindings restricted to
  `127.0.0.1` are not reachable from the session container.

## Subnet derivation

`SEED_PREFIX` is hashed into two offsets:

- the second octet of the AS block: `10.{(asn + a) % 254 + 1}.0.0/16`, which is
  a bijection for the ASNs of one run, so ASes of one run never overlap; octet 0
  stays reserved for the default loopback range `10.0.0.0/16`,
- the subnet index inside the block: the `/24` subnets of the AS are rotated by
  `b`, so `net0` of a given AS lands on a different `/24` for a different prefix.

The IX peering LAN uses the same rotation on `10.{ixId}.0.0/24`. Two prefixes
collide only when both offsets agree, i.e. with probability around
`1 / (254 * 256)` per pair of runs.

Because subnets are frozen at render time, a new `SEED_PREFIX` requires a new
render. Only `RUN_ID` and the `SEED_HOST_PORT_*` values can be swapped on an
existing rendered artifact.

## Limits

- A missing `RUN_ID` or `SEED_PREFIX` is not caught while rendering. A rendered
  container name starting with `-` is rejected by docker at `up`, so a missing
  `RUN_ID` fails loudly. A rendered network name starting with `-` is accepted
  by docker, so `SEED_PREFIX` has to be present from render to `down`; when it
  was missing at render time the run simply is not isolated (upstream subnets,
  project scoped network names).
- `SEED_PREFIX` is not sanitized. It has to be a short, name-safe string; Linux
  limits interface names to 15 characters, which is why the prefix is a short
  orchestrator-chosen token and not the run id.
- `selfManagedNetwork` (`dummyNetworksPool`, default `10.128.0.0/9`) is not
  derived per run; as upstream documents, the pool must not overlap the real
  networks of the emulation.
- `etherViewEnabled` and an explicitly re-enabled internet map keep their fixed
  container names (`seedemu_internet_map`, `seedemu_ethexplorer_web`, ...), so
  they are not usable from two runs of one daemon.
- An explicit `subnetTemplate` with a prefix length other than `/16` in
  `AutonomousSystem` keeps the upstream allocation and is not isolated.
