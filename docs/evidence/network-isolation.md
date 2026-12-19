# Network Isolation Evidence

## Implementation

`nexus/core/net_guard.py` is the single outbound policy. It enforces:

- non-loopback HTTP requests are refused while `offline=True`;
- name resolution is avoided for an offline host decision;
- socket `connect`, `create_connection`, `sendto` and `sendmsg` are guarded by
  `install_socket_guard()`;
- loopback remains available for local model servers;
- subprocess shell execution is refused when the platform cannot provide a
  network-isolated execution environment.

## Automated checks

```bash
python -m pytest tests/test_net_guard.py tests/test_shell_setting.py -q
```

The tests invoke the real policy and socket guard; they are not mocks of the
decision table.

## Connected-host probe

The important adversarial case is a connected host with `offline=True`. A
non-loopback socket must raise `NetworkBlocked` before egress. See
`tests/test_net_guard.py` for the socket-level spy.

On Linux with namespace permission, the additional kernel check is:

```bash
unshare -n python -m nexus verify
```

If user/network namespaces are unavailable, that command cannot be used as
evidence of kernel isolation. The socket guard tests still run, but a skipped
namespace test must be reported as skipped.

The recorded Runtime 2.0.0 run did have namespace permission:

```text
unshare -n ... pytest tests/test_net_guard.py tests/test_shell_setting.py
28 passed, 1 skipped in 5.79s
```

Raw output: `network-namespace-test.txt`.
