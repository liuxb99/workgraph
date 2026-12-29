"""Per-node self-heartbeat agent.

Each node runs its own agent; it measures its OWN hardware (no central
filling) and POSTs /nodes/{id}/heartbeat with source='self' and a measured
hw dict. UL7 is the only writer of the ledger; this agent only reports.

Usage:  python node_agent.py --node UL7 --server http://100.78.110.79:7701 [--interval 60]
Windows: hailortcli scan (Hailo-10H), nvidia-smi, powershell CPU/RAM.
Linux:   lspci, nvidia-smi, /proc/meminfo.
macOS:   system_profiler SPDisplays, sysctl hw.memsize.
"""
import argparse, json, os, platform, re, subprocess, sys, time, urllib.request


def run(cmd, timeout=15):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def detect_hw(node):
    hw = {"platform": platform.platform(), "hostname": platform.node()}
    if platform.system() == "Windows":
        out = run(["hailortcli", "scan"])
        m = re.search(r"Device:\s*(\S+)", out)
        if m:
            hw["hailo"] = {"device": m.group(1), "kind": "Hailo-10H (USB)"}
        out = run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"])
        if out.strip():
            hw["gpu"] = out.strip().splitlines()[0]
        out = run(["powershell", "-NoProfile", "-Command",
                   "Get-CimInstance Win32_ComputerSystem | Select-Object -ExpandProperty TotalPhysicalMemory"])
        if out.strip().isdigit():
            hw["ram_bytes"] = int(out.strip())
    elif platform.system() == "Linux":
        out = run(["lspci"])
        for line in out.splitlines():
            if "Hailo" in line or "10ec" in line.lower():
                hw["pci_hailo"] = line.strip()
        out = run(["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"])
        if out.strip():
            hw["gpu"] = out.strip().splitlines()[0]
        try:
            with open("/proc/meminfo") as f:
                m = re.search(r"MemTotal:\s*(\d+)", f.read())
            if m:
                hw["ram_kb"] = int(m.group(1))
        except Exception:
            pass
    elif platform.system() == "Darwin":
        out = run(["system_profiler", "SPDisplaysDataType"], timeout=30)
        hw["displays"] = out[:2000]
        out = run(["sysctl", "-n", "hw.memsize"])
        if out.strip().isdigit():
            hw["ram_bytes"] = int(out.strip())
    return hw


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--node", required=True)
    ap.add_argument("--server", default="http://100.78.110.79:7701")
    ap.add_argument("--interval", type=int, default=60)
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    while True:
        hw = detect_hw(a.node)
        body = json.dumps({"source": "self", "hw": hw}).encode()
        req = urllib.request.Request(a.server + f"/nodes/{a.node}/heartbeat", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            print(a.node, urllib.request.urlopen(req, timeout=10).read().decode(), "hw=", json.dumps(hw, ensure_ascii=False)[:300])
        except Exception as e:
            print(a.node, "heartbeat failed:", e)
        if a.once:
            break
        time.sleep(a.interval)


if __name__ == "__main__":
    main()
