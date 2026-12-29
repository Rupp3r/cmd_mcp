# CMD MCP

Linux filesystem diagnostics, offline ext2/3/4 checks and conservative repair, and Ubuntu/Debian APT cleanup via an authenticated Streamable HTTP MCP. No arbitrary shell, command arguments, SSH, sudo password or Docker socket. The MCP container does not have root host access; an independently installed local root service exposes only fixed, typed operations on a Unix socket.

## Installation

1. Download `host_helper.py` from the release (or extract it from the image). Review the file, then on the Linux host run `sudo python3 host_helper.py --install`. It installs smartmontools if absent, copies itself to `/usr/local/libexec/cmd-mcp-host.py` and enables `cmd-mcp-maintenance.service`. Never update it during a repair or APT purge.
2. Generate a distinct 64-hex-character token (e.g. `openssl rand -hex 32`). Create an OpenAI tunnel and scoped runtime API key (Tunnels Read + Use). Configure `CMD_MCP_TOKEN`, `CMD_TUNNEL_ID`, and `OPENAI_TUNNEL_RUNTIME_KEY` privately in Compose or Portainer. See `compose.example.yaml`, adjusting network if needed. No secrets in Git.
3. Deploy the stack. The tunnel shares the MCP container's network namespace and connects to loopback. No published ports. The tunnel injects the authentication header. In ChatGPT add a custom MCP plugin via the private tunnel, using No authentication for the remote side. Keep the plugin private.
4. Test with `list_disks`, `storage_journal` and `smart_health`. The image is built for linux/amd64. If it is private, authenticate to GHCR or change the **package** visibility yourself.

## Tools

- `list_disks`: device/partition size, type, UUID, model and host mountpoints.
- `smart_health`: fixed smartctl read for a whole disk; does not launch a self-test. A drive can wake. Nonzero SMART status bits are diagnostic findings.
- `list_journal_boots`, `storage_journal`: current/previous boot system log excerpts focused on filesystem, errors and mounts.
- `filesystem_preview`, `check_ext_filesystem`: verify unmounted ext2/3/4, match exact UUID, read-only e2fsck -f -n.
- `repair_ext_filesystem`: confirmed e2fsck -f -p. Does not use -y. A mounted or busy partition is refused; automatic safe fixes only. A matching UUID and boolean confirm=true are required. The actual owner must approve the exact repair. Back up first and ensure the filesystem stays offline; a failed disk should be imaged/backed up before attempting filesystem repair. No mount, unmount, format, repartition, reboot or arbitrary command tool. If the root or boot partition is mounted, arrange offline maintenance rather than trying to repair it live.
- `filesystem_job_status`: poll the last asynchronous check/repair. Never restart the helper or reboot while a check/repair is running.
- `package_cleanup_plan`: read-only APT simulation of autoremove --purge, including installed kernels, exact package list and safeguards.
- `package_cleanup_apply`: requires an unchanged approved plan ID and confirm=true. Re-simulates exact package purge before launching. Blocks protected packages, running kernel and removal of the last available fallback. APT itself checks package locks. Never run other package operations simultaneously. Review all package changes first. No upgrades or arbitrary package selection.
- `package_cleanup_status`: poll last APT operation. Do not repeat an uncertain start.

All actions are local to the host helper. The HTTP server is bound to loopback, authentication is required. The Unix socket is root-owned mode 0600 in a root-owned 0700 directory. Only explicitly named operations and typed fields are accepted. The container runs with no additional capabilities, read-only filesystem, no host PID or device mounts, and a read-only mount of the socket directory (socket requests still work). Root-level maintenance inherently carries risk; only deploy code you trust, protect the token, and do not share the plugin or socket. The helper is deliberately not a generic root command endpoint. Logs and disk data are private; only the requested tool result is exposed. Host root service uses the actual system journal and block-device namespace. Prior boot logging requires retained journal history. Job state is in memory; no automatic retry after disconnection. Real hardware and actual repair/purge must be tested on a disposable disk/package environment before trusting production.

To uninstall the helper after ensuring there is no active job: stop and disable cmd-mcp-maintenance.service, remove its unit and /usr/local/libexec/cmd-mcp-host.py, then systemctl daemon-reload. Remove the MCP stack. No changes to disk or packages are performed by normal service startup.
