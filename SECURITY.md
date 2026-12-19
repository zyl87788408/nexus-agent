# Security

NEXUS is local-first software, but local execution still needs explicit
security boundaries. This document describes the implemented controls and
their limits.

## Offline network policy

`nexus/core/net_guard.py` is the single intentional egress point. Offline mode:

- blocks non-loopback HTTP;
- blocks non-loopback TCP/UDP socket attempts through the socket guard;
- allows loopback model servers;
- refuses SSH and cloud model connections;
- refuses shell execution where platform isolation is unavailable.

Loopback services are part of the local runtime and must still be protected by
their own configuration.

## Workspace sandbox

`nexus/tools/sandbox.py` resolves symlinks and confines file operations to the
configured workspace. Traversal, sibling-prefix paths, symlink escapes and
credential-like paths are rejected. Deletion and shell operations are
dangerous actions.

## Permissions and confirmation

`nexus/security/policy.py` and `nexus/tools/registry.py` enforce scopes and
confirmation. Dangerous tools require a live human confirmation; unattended
execution defaults to denial. Denials and tool failures are audited.

## Model credentials

Configuration stores the *name* of an environment variable for cloud API
credentials. It does not store the key value. Cloud and remote endpoints are
blocked in offline mode.

## SSH

SSH is optional and must be enabled with the `ssh` extra:

- passwords and private keys are encrypted at rest with Fernet;
- the vault key is written with user-only permissions where supported;
- private keys/passwords are never returned to the UI or browser;
- first-use host keys require explicit fingerprint confirmation and later
  mismatches are rejected;
- remote file paths are confined to `remote_root` and symlinks are not
  followed;
- Agent execution is disabled by default and requires allowed prefixes;
- Agent commands reject shell chaining and redirection and still require the
  dangerous-tool confirmation;
- SSH is rejected in offline mode.

The desktop process and the current OS account remain trusted. The SSH vault
is not a substitute for disk encryption or a compromised-account recovery
system.

## Optional browser console

The browser console is not the default desktop entry. When explicitly started:

- it binds to loopback unless the operator supplies another host;
- API requests require a per-install token;
- the token is sent in a custom header, not a query string;
- CSP, frame denial, no-referrer and no-sniff headers are applied;
- TLS certificate/key options are available for LAN/mobile access;
- dangerous actions require an explicit browser approval.

Do not expose plain HTTP on a public network.

## Reporting

Do not post real API keys, SSH passwords, private keys, workspace data or
personal logs in a public issue. Report security problems through the
repository's private contact/security-advisory channel when available, or
contact the repository owner through GitHub without including secrets.

This project has not commissioned an independent third-party security
certification or audit. The evidence in this repository is internal,
reproducible technical verification.
