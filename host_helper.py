"""Fixed-command, host-scoped Linux disk diagnostics. No shell or arbitrary command API."""
import collections
import glob
import json
import os
import re
import stat
import subprocess
import threading
import time
import uuid
from pathlib import Path

MOUNTINFO = Path("/proc/1/mountinfo")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C", "HOME": "/tmp", "SYSTEMD_COLORS": "0"}
DEVICE_RE = re.compile(r"/dev/(?:sd[a-z]+|hd[a-z]+|vd[a-z]+|xvd[a-z]+|nvme[0-9]+(?:n[0-9]+)?|mmcblk[0-9]+)(?:p?[0-9]+)?")
JOURNAL_PATTERN = r"fsck|e2fsck|EXT[234]-fs|I/O error|Buffer I/O|blk_update_request|critical medium|medium error|uncorrectable|ata[0-9]+.*(error|failed|reset|link down|exception|timeout)|nvme.*(error|timeout|reset)|failed to mount|read-only file system|filesystem corruption|journal abort|remount.*read.only"
LOCK = threading.Lock()
JOB = None

def run(args, timeout=30):
    """Fixed argv; never use shell. Preserve nonzero statuses as diagnostic data."""
    try:
        p = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, errors="replace", timeout=timeout, env=ENV)
        return {"exit_code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}
    except subprocess.TimeoutExpired:
        return {"exit_code": None, "stdout": "", "stderr": "Command timed out"}
    except OSError as e:
        return {"exit_code": None, "stdout": "", "stderr": str(e)}

def decode_mount(s):
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)

def mounts():
    """Read the host's mount namespace, not the container's mount table."""
    entries = []
    for line in MOUNTINFO.read_text().splitlines():
        left, right = line.split(" - ", 1)
        fields, tail = left.split(), right.split()
        entries.append({"major_minor": fields[2], "mountpoint": decode_mount(fields[4]),
                        "read_only": "ro" in fields[5].split(","),
                        "fstype": tail[0], "source": decode_mount(tail[1])})
    if not entries or not any(e["mountpoint"] == "/" for e in entries):
        raise RuntimeError("Host mount information unavailable; refusing filesystem checks or repairs.")
    return entries

def device_info(device, partition=False):
    if not isinstance(device, str) or not DEVICE_RE.fullmatch(device):
        raise ValueError("Use a supported /dev disk or partition, not a path or command.")
    name = device.removeprefix("/dev/")
    try:
        st = os.lstat(device)
        if not (stat.S_ISBLK(st.st_mode) or (not partition and stat.S_ISCHR(st.st_mode) and re.fullmatch(r"nvme[0-9]+", name))):
            raise ValueError("Not a block device or NVMe controller.")
        mm = f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}"
        sys_path = Path("/sys/class/block") / name
        if stat.S_ISBLK(st.st_mode):
            if (sys_path / "dev").read_text().strip() != mm:
                raise ValueError("Device identifier differs from host sysfs. Verify disk identity.")
            is_partition = (sys_path / "partition").is_file()
            if is_partition != partition:
                raise ValueError("Select a partition for filesystem checks, or an entire disk for SMART.")
        return {"device": device, "major_minor": mm}
    except FileNotFoundError as e:
        raise ValueError("Device unavailable or missing from host sysfs.") from e

def disk_inventory():
    r = run(["lsblk", "--json", "--bytes", "--output",
             "NAME,KNAME,PATH,MAJ:MIN,SIZE,TYPE,FSTYPE,UUID,MODEL,TRAN,RO"])
    if r["exit_code"] != 0:
        return {"error": r["stderr"], "exit_code": r["exit_code"]}
    data = json.loads(r["stdout"])
    try:
        host_mounts = mounts()
        mount_error = None
    except (OSError, ValueError, RuntimeError) as e:
        host_mounts, mount_error = [], str(e)
    def enrich(nodes):
        for d in nodes:
            d["host_mounts"] = [m for m in host_mounts if m["major_minor"] == d.get("maj:min")]
            try:
                device_info(d["path"], partition=d["type"] == "part")
                d["available_for_diagnostics"] = True
            except (ValueError, KeyError, TypeError, OSError):
                d["mapped_for_diagnostics"] = False
            enrich(d.get("children", []))
    enrich(data["blockdevices"])
    return {"disks": data["blockdevices"], "host_mountinfo_error": mount_error,
            "note": "SMART uses a whole disk; filesystem checks use a verified offline partition."}

def smart_health(device):
    info = device_info(device)
    r = run(["smartctl", "--all", "--json", info["device"]], timeout=35)
    code = r["exit_code"]
    flags = ["command line error", "device open/identify failed", "SMART command failed",
             "SMART reports failing health", "prefail attribute at threshold",
             "attribute previously at threshold", "ATA error log contains records",
             "ATA self-test log contains errors"]
    try:
        payload = json.loads(r["stdout"])
    except (ValueError, TypeError):
        payload = {"raw_output": r["stdout"][-20000:]}
    return {"device": device, "exit_code": code,
            "smart_status_flags": [f for i, f in enumerate(flags) if code is not None and code & (1 << i)],
            "report": payload, "stderr": r["stderr"][-4000:],
            "note": "SMART is a read operation but may wake a sleeping drive. Nonzero SMART bits can be evidence of hardware faults."}

def journal_args():
    return ["journalctl", "--system", "--no-pager"]

def journal_boots():
    args = journal_args()
    r = run(args + ["--list-boots"])
    if r["exit_code"] != 0:
        raise RuntimeError("Unable to read host journal: " + r["stderr"][-3000:])
    current = BOOT_ID.read_text().strip().replace("-", "")
    boots = []
    for line in r["stdout"].splitlines():
        m = re.match(r"^\s*(-?\d+)\s+([0-9a-f]{32})\s+(.+)$", line)
        if m:
            boots.append({"index": int(m[1]), "boot_id": m[2], "time_range": m[3]})
    return {"current_boot_id": current, "boots": boots}

def storage_journal(boot="previous", lines=100):
    if boot not in ("current", "previous"):
        raise ValueError("boot must be current or previous")
    if type(lines) is not int or not 1 <= lines <= 300:
        raise ValueError("lines must be between 1 and 300")
    data = journal_boots()
    current_index = next((i for i, b in enumerate(data["boots"]) if b["boot_id"] == data["current_boot_id"]), None)
    if current_index is None or (boot == "previous" and current_index == 0):
        return {"error": "Requested boot is not retained in the host journal.", **data}
    selected = data["boots"][current_index - (boot == "previous")]
    r = run(journal_args() + ["--boot=" + selected["boot_id"], "--output=short-iso",
             "--case-sensitive=no", "--grep=" + JOURNAL_PATTERN, "--lines=" + str(lines)])
    return {"boot": selected, "exit_code": r["exit_code"], "storage_messages": r["stdout"][-45000:],
            "stderr": r["stderr"][-3000:], "note": "Filtered kernel and service messages relating to disks, mounts and fsck; empty output does not prove a disk is healthy."}

def filesystem_target(device):
    info = device_info(device, partition=True)
    # Fail closed if host mount table cannot be read.
    host_entries = mounts()
    if any(m["major_minor"] == info["major_minor"] for m in host_entries):
        raise ValueError("Partition is mounted on the host. Unmount it safely first; never repair a mounted filesystem.")
    # An exclusive read-only probe also rejects busy devices (including other mount namespaces).
    try:
        fd = os.open(device, os.O_RDONLY | os.O_EXCL | os.O_NONBLOCK | os.O_NOFOLLOW)
        os.close(fd)
    except OSError as e:
        raise ValueError(f"Unable to exclusively open partition; it may be mounted or busy: {e.strerror}") from e
    r = run(["blkid", "-p", "-o", "export", device])
    if r["exit_code"] != 0:
        raise ValueError("Cannot identify the partition's filesystem. No check or repair started.")
    attrs = dict(line.split("=", 1) for line in r["stdout"].splitlines() if "=" in line)
    if attrs.get("TYPE") not in {"ext2", "ext3", "ext4"} or not attrs.get("UUID"):
        raise ValueError("Only verified ext2/ext3/ext4 partitions with a filesystem UUID are supported.")
    return {**info, "filesystem": attrs["TYPE"], "uuid": attrs["UUID"], "label": attrs.get("LABEL", "")}

def filesystem_preview(device):
    target = filesystem_target(device)
    return {**target, "check": ["e2fsck", "-f", "-n", device],
            "repair": ["e2fsck", "-f", "-p", device],
            "warning": "Repair writes filesystem metadata and irreversible data loss is possible. Verify backups, disk health and device identity; keep this partition offline throughout. Obtain explicit owner approval before repair."}

def fsck_exit(code):
    flags = [(1, "errors corrected"), (2, "reboot required"), (4, "errors remain"),
             (8, "operational error"), (16, "usage error"), (32, "cancelled"), (128, "shared library error")]
    if code == 0:
        return ["no errors"]
    if code < 0:
        return ["terminated by signal"]
    return [label for bit, label in flags if code & bit]

def drain_job(proc, job):
    # No automatic kill/timeout during repair; never interrupt ongoing e2fsck on client timeout.
    output = collections.deque(maxlen=400)
    try:
        while True:
            line = proc.stdout.readline(4096)
            if not line:
                break
            output.append(line)
            with LOCK:
                job["output"] = "".join(output)[-40000:]
        code = proc.wait()
        with LOCK:
            job.update(status="finished", exit_code=code, result=fsck_exit(code), finished_at=time.time())
    except Exception as e:
        with LOCK:
            job.update(status="unknown", error=str(e), finished_at=time.time())

def start_filesystem_job(device, expected_uuid, repair=False, confirm=False):
    global JOB
    if repair and confirm is not True:
        raise ValueError("Repair requires explicit owner approval and confirm=true. No filesystem changes made.")
    with LOCK:
        if (JOB and JOB["status"] in ("running", "unknown")) or (APT_JOB and APT_JOB["status"] in ("running", "unknown")):
            raise ValueError("An existing filesystem job is active or its outcome is unknown. Check filesystem_job_status first.")
        target = filesystem_target(device)
        if target["uuid"].lower() != expected_uuid.lower():
            raise ValueError("Filesystem UUID differs from the approved target. No operation started.")
        args = ["e2fsck", "-f", "-p" if repair else "-n", device]
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace", env=ENV)
        JOB = {"job_id": uuid.uuid4().hex, "status": "running", "operation": "repair" if repair else "read-only check",
               "target": target, "started_at": time.time(), "output": ""}
        threading.Thread(target=drain_job, args=(proc, JOB), daemon=True).start()
        return dict(JOB)

def job_status():
    with LOCK:
        return dict(JOB) if JOB else {"status": "no job", "note": "Job state is in-memory; never restart the host helper while checking or repairing."}

# Local-only host package maintenance. API callers can never supply command lines.
import hashlib
import shutil
import socket
import socketserver
import struct
import sys
import tempfile
import argparse

SOCKET = Path("/var/lib/cmd-mcp-maintenance/maintenance.sock")
APT_ENV = {**ENV, "DEBIAN_FRONTEND": "noninteractive"}
APT_JOB = None
APT_NAME = re.compile(r"[a-z0-9][a-z0-9+.-]*(?::[a-z0-9]+)?")
PROTECTED = re.compile(r"^(?:linux-(?:generic|virtual|lowlatency|image-generic|headers-generic|image-virtual|headers-virtual)(?:$|-)|grub(?:$|-)|shim(?:$|-)|systemd(?:$|-)|ubuntu-minimal(?:$|-)|ubuntu-standard(?:$|-)|openssh-server(?:$|:)|docker(?:$|-|:)|containerd(?:$|-|:)|apt(?:$|:)|dpkg(?:$|:)|e2fsprogs(?:$|:)|util-linux(?:$|:)|smartmontools(?:$|:))")
def installed_kernel_images():
    result = run(["dpkg-query", "-W", "-f=${db:Status-Status}\\t${binary:Package}\\n", "linux-image-*"])
    if result["exit_code"] not in (0, 1):
        raise RuntimeError("Unable to read installed kernel packages.")
    return [line.split("\t", 1)[1] for line in result["stdout"].splitlines()
            if line.startswith("installed\t") and re.match(r"linux-image-(?:unsigned-)?[0-9]", line.split("\t",1)[1])]

def package_cleanup_plan():
    r = run(["apt-get", "--simulate", "--purge", "autoremove"], timeout=45)
    if r["exit_code"] != 0:
        raise RuntimeError("APT simulation failed: " + r["stderr"][-4000:])
    packages = sorted(set(m[1] for line in r["stdout"].splitlines()
                          if (m := re.match(r"^(?:Purg|Remv)\s+(\S+)", line))))
    if any(not APT_NAME.fullmatch(p) for p in packages):
        raise RuntimeError("Unexpected package name in APT simulation.")
    images = installed_kernel_images()
    running = os.uname().release
    removal = {p.split(":")[0] for p in packages}
    blocked = [p for p in packages if PROTECTED.match(p) or running in p]
    installed_releases = {re.sub(r"^linux-image-(?:unsigned-)?", "", p.split(":")[0]) for p in images}
    remaining_releases = {re.sub(r"^linux-image-(?:unsigned-)?", "", p.split(":")[0]) for p in images if p.split(":")[0] not in removal}
    for p in packages:
        if any(release in p for release in remaining_releases) and p not in blocked:
            blocked.append("Would remove a package for a retained kernel: " + p)
    if len(remaining_releases) < min(2, len(installed_releases)):
        blocked.append("Would remove the last available fallback kernel")
    if len(packages) > 200:
        blocked.append("More than 200 packages; review manually")
    if re.search(r"^(?:Inst|Conf)\s", r["stdout"], re.M):
        blocked.append("APT plans installation or configuration beyond removals")
    # Include full simulation and installed kernel state so a changed plan is not silently accepted.
    plan_id = hashlib.sha256(json.dumps([r["stdout"], running, sorted(images)], ensure_ascii=True).encode()).hexdigest()
    return {"plan_id": plan_id, "running_kernel": running, "installed_kernel_images": images,
            "packages_to_purge": packages, "blocked_reasons": blocked,
            "simulation": r["stdout"][-40000:], "note": "APT simulation only; no packages removed. Obtain specific owner approval of this package list before applying."}

def apply_package_cleanup(plan_id, confirm=False):
    global APT_JOB
    if confirm is not True:
        raise ValueError("Explicit owner approval and confirm=true required. No packages removed.")
    with LOCK:
        if (JOB and JOB["status"] in ("running","unknown")) or (APT_JOB and APT_JOB["status"] in ("running","unknown")):
            raise ValueError("Another filesystem or maintenance job is running or its outcome is unknown.")
        plan = package_cleanup_plan()
        if plan["plan_id"] != plan_id:
            raise ValueError("APT plan changed. Generate and approve a new preview.")
        if plan["blocked_reasons"]:
            raise ValueError("Cleanup safety checks blocked this plan: " + "; ".join(plan["blocked_reasons"]))
        if not plan["packages_to_purge"]:
            return {"status": "nothing to purge"}
        # Simulate the exact explicit purge too; refuse additional package removals.
        packages = plan["packages_to_purge"]
        check = run(["apt-get", "--simulate", "purge", *packages], timeout=45)
        exact = sorted(set(m[1] for line in check["stdout"].splitlines()
                           if (m := re.match(r"^(?:Purg|Remv)\s+(\S+)", line))))
        if check["exit_code"] != 0 or exact != packages or re.search(r"^(?:Inst|Conf)\s", check["stdout"], re.M):
            raise ValueError("Exact purge simulation differs from approved plan; nothing removed.")
        args = ["apt-get", "-y", "-o", "DPkg::Lock::Timeout=0", "-o", "Dpkg::Options::=--force-confold", "purge", *packages]
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors="replace", env=APT_ENV)
        APT_JOB = {"job_id": uuid.uuid4().hex, "status": "running", "operation": "APT purge",
                   "packages": packages, "started_at": time.time(), "output": ""}
        threading.Thread(target=drain_apt, args=(proc, APT_JOB), daemon=True).start()
        return dict(APT_JOB)

def drain_apt(proc, job):
    output = collections.deque(maxlen=400)
    try:
        while True:
            line = proc.stdout.readline(4096)
            if not line:
                break
            output.append(line)
            with LOCK:
                job["output"] = "".join(output)[-40000:]
        code = proc.wait()
        with LOCK:
            job.update(status="finished", exit_code=code, result="success" if code == 0 else "APT failed; inspect output; do not retry automatically", finished_at=time.time())
    except Exception as e:
        with LOCK:
            job.update(status="unknown", error=str(e), finished_at=time.time())

def package_cleanup_status():
    with LOCK:
        return dict(APT_JOB) if APT_JOB else {"status": "no job", "note": "State is in-memory; do not restart helper during package changes."}

# Only these named methods and exact argument sets can cross the Unix socket.
def dispatch(method, params):
    routes = {
        "list_disks": (disk_inventory, set(), set()),
        "smart_health": (smart_health, {"device"}, set()),
        "list_journal_boots": (journal_boots, set(), set()),
        "storage_journal": (storage_journal, set(), {"boot","lines"}),
        "filesystem_preview": (filesystem_preview, {"device"}, set()),
        "check_ext_filesystem": (start_filesystem_job, {"device","expected_uuid"}, set()),
        "repair_ext_filesystem": (repair_request, {"device","expected_uuid","confirm"}, set()),
        "filesystem_job_status": (job_status, set(), set()),
        "package_cleanup_plan": (package_cleanup_plan, set(), set()),
        "package_cleanup_apply": (apply_package_cleanup, {"plan_id","confirm"}, set()),
        "package_cleanup_status": (package_cleanup_status, set(), set()),
    }
    if method not in routes or not isinstance(params, dict):
        raise ValueError("Unknown or invalid operation")
    fn, required, optional = routes[method]
    if not required <= params.keys() or params.keys() - required - optional:
        raise ValueError("Invalid parameters")
    for key in ("device","expected_uuid","plan_id","boot"):
        if key in params and (type(params[key]) is not str or len(params[key]) > 128):
            raise ValueError("Invalid parameter: " + key)
    if "confirm" in params and type(params["confirm"]) is not bool:
        raise ValueError("Confirmation must be a boolean")
    return fn(**params)

def repair_request(device, expected_uuid, confirm):
    return start_filesystem_job(device, expected_uuid, repair=True, confirm=confirm)

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(100)
            _, uid, _ = struct.unpack("3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
            if uid != 0:
                raise PermissionError("Socket access denied")
            raw = self.rfile.readline(8193)
            if len(raw) > 8192 or not raw.endswith(b"\n"):
                raise ValueError("Invalid request size")
            request = json.loads(raw)
            if not isinstance(request, dict) or set(request) != {"method","params"} or type(request["method"]) is not str:
                raise ValueError("Invalid request")
            result = {"ok": True, "result": dispatch(request["method"], request["params"])}
        except Exception as e:
            result = {"ok": False, "error": str(e)}
        self.wfile.write(json.dumps(result, ensure_ascii=True).encode() + b"\n")

class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

UNIT = """[Unit]
Description=CMD MCP scoped local Linux maintenance helper
After=local-fs.target
[Service]
Type=simple
ExecStart=/usr/bin/python3 /usr/local/libexec/cmd-mcp-host.py
User=root
Group=root
UMask=0077
StateDirectory=cmd-mcp-maintenance
StateDirectoryMode=0700
Restart=on-failure
RestartSec=3
[Install]
WantedBy=multi-user.target
"""

def install():
    if os.geteuid() != 0:
        raise SystemExit("Run the installer as root (sudo).")
    if SOCKET.exists():
        for method in ("filesystem_job_status", "package_cleanup_status"):
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(5)
                conn.connect(str(SOCKET))
                conn.sendall(json.dumps({"method": method, "params": {}}).encode() + b"\n")
                with conn.makefile("rb") as f:
                    status = json.loads(f.readline())
            if not status.get("ok") or status.get("result", {}).get("status") in ("running", "unknown"):
                raise SystemExit("Host helper has an active or uncertain job. Do not update.")
    # The user runs this installer locally. It does not require or save a password.
    if not shutil.which("smartctl"):
        subprocess.run(["apt-get", "update"], check=True, env=APT_ENV)
        subprocess.run(["apt-get", "install", "-y", "smartmontools"], check=True, env=APT_ENV)
    Path("/usr/local/libexec").mkdir(parents=True, exist_ok=True)
    target = Path("/usr/local/libexec/cmd-mcp-host.py")
    temp = target.with_suffix(".tmp")
    shutil.copyfile(Path(__file__).resolve(), temp)
    temp.chmod(0o755)
    temp.replace(target)
    unit = Path("/etc/systemd/system/cmd-mcp-maintenance.service")
    unit.write_text(UNIT)
    unit.chmod(0o644)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "cmd-mcp-maintenance.service"], check=True)
    subprocess.run(["systemctl", "restart", "cmd-mcp-maintenance.service"], check=True)
    print("CMD MCP host helper installed. Check: systemctl status cmd-mcp-maintenance")

def serve(path):
    if os.geteuid() != 0:
        raise SystemExit("Host helper must run as root.")
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.parent.stat().st_uid != 0:
        raise SystemExit("Socket directory must be owned by root.")
    path.parent.chmod(0o700)
    if path.exists():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise SystemExit("Refusing to overwrite non-socket path")
        path.unlink()
    with Server(str(path), Handler) as server:
        path.chmod(0o600)
        server.serve_forever()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local CMD MCP host maintenance helper")
    parser.add_argument("--install", action="store_true", help="Install/update the local systemd service. Never update during a running repair.")
    parser.add_argument("--socket", type=Path, default=SOCKET, help="Local socket path; intended for isolated tests.")
    args = parser.parse_args()
    if args.install:
        install()
    else:
        serve(args.socket)
