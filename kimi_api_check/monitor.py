"""Linux /proc host resource monitor (runs on knl-pc during verification/stress tests)."""

from __future__ import annotations

import os
import platform
import threading
import time
from typing import Any, Dict, List, Optional, Tuple


def _read_cpu_times() -> Optional[Tuple[int, int]]:
    try:
        with open("/proc/stat", "r", encoding="utf-8") as f:
            line = f.readline()
        parts = line.split()
        if not parts or parts[0] != "cpu":
            return None
        vals = [int(x) for x in parts[1:]]
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        return idle, total
    except Exception:
        return None


def _read_mem_info() -> Tuple[float, float, float]:
    """Return (total_mb, used_mb, used_pct)."""
    try:
        info: Dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                toks = v.strip().split()
                if toks:
                    info[k.strip()] = int(toks[0])
        total_kb = info.get("MemTotal", 0)
        avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
        if total_kb <= 0:
            return 0.0, 0.0, 0.0
        used_kb = max(0, total_kb - avail_kb)
        return round(total_kb / 1024.0, 1), round(used_kb / 1024.0, 1), round(used_kb * 100.0 / total_kb, 2)
    except Exception:
        return 0.0, 0.0, 0.0


def _read_loadavg() -> Tuple[float, float, float]:
    try:
        return tuple(round(x, 2) for x in os.getloadavg())  # type: ignore[return-value]
    except Exception:
        return 0.0, 0.0, 0.0


def _read_net_bytes() -> Tuple[int, int]:
    """Sum non-loopback rx_bytes and tx_bytes from /proc/net/dev."""
    rx_total = 0
    tx_total = 0
    try:
        with open("/proc/net/dev", "r", encoding="utf-8") as f:
            for line in f.readlines()[2:]:
                if ":" not in line:
                    continue
                iface, rest = line.split(":", 1)
                iface = iface.strip()
                if iface == "lo":
                    continue
                cols = rest.split()
                if len(cols) >= 9:
                    rx_total += int(cols[0])
                    tx_total += int(cols[8])
    except Exception:
        pass
    return rx_total, tx_total


def _read_open_fds() -> int:
    try:
        return len(os.listdir("/proc/self/fd"))
    except Exception:
        return 0


class HostMonitor:
    """Background thread sampling host CPU, Memory, Load, Net RX/TX, and FDs."""

    def __init__(self, interval_s: float = 1.0, node_label: str = "knl-pc") -> None:
        self.interval_s = max(0.2, interval_s)
        self.node_label = node_label
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._samples: List[Dict[str, Any]] = []
        self._started_at: float = 0.0
        self._stopped_at: float = 0.0
        self._cpu_cores = os.cpu_count() or 1

    def start(self) -> None:
        self._started_at = time.time()
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="host-monitor", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        prev_cpu = _read_cpu_times()
        prev_net = _read_net_bytes()
        prev_t = time.monotonic()

        # Take an initial snapshot immediately
        mem_total, mem_used, mem_pct = _read_mem_info()
        l1, l5, l15 = _read_loadavg()
        self._samples.append(
            {
                "t_rel_s": 0.0,
                "cpu_pct": 0.0,
                "mem_used_mb": mem_used,
                "mem_total_mb": mem_total,
                "mem_pct": mem_pct,
                "load_1m": l1,
                "load_5m": l5,
                "net_rx_kbps": 0.0,
                "net_tx_kbps": 0.0,
                "open_fds": _read_open_fds(),
            }
        )

        while not self._stop.wait(self.interval_s):
            now_t = time.monotonic()
            dt = max(0.05, now_t - prev_t)
            cur_cpu = _read_cpu_times()
            cur_net = _read_net_bytes()

            cpu_pct = 0.0
            if prev_cpu and cur_cpu:
                d_idle = cur_cpu[0] - prev_cpu[0]
                d_total = cur_cpu[1] - prev_cpu[1]
                if d_total > 0:
                    cpu_pct = round(max(0.0, min(100.0, (1.0 - d_idle / d_total) * 100.0)), 2)

            rx_kbps = round(max(0, cur_net[0] - prev_net[0]) / 1024.0 / dt, 2)
            tx_kbps = round(max(0, cur_net[1] - prev_net[1]) / 1024.0 / dt, 2)
            mem_total, mem_used, mem_pct = _read_mem_info()
            l1, l5, _ = _read_loadavg()

            self._samples.append(
                {
                    "t_rel_s": round(time.time() - self._started_at, 1),
                    "cpu_pct": cpu_pct,
                    "mem_used_mb": mem_used,
                    "mem_total_mb": mem_total,
                    "mem_pct": mem_pct,
                    "load_1m": l1,
                    "load_5m": l5,
                    "net_rx_kbps": rx_kbps,
                    "net_tx_kbps": tx_kbps,
                    "open_fds": _read_open_fds(),
                }
            )
            prev_cpu = cur_cpu
            prev_net = cur_net
            prev_t = now_t

    def stop(self) -> Dict[str, Any]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
        self._stopped_at = time.time()
        return self.summary()

    def summary(self) -> Dict[str, Any]:
        samples = list(self._samples)
        if not samples:
            return {
                "node": self.node_label,
                "os": f"{platform.system()} {platform.machine()}",
                "cpu_cores": self._cpu_cores,
                "duration_s": 0.0,
                "sample_count": 0,
                "client_bottleneck_detected": False,
                "bottleneck_reasons": [],
                "stats": {},
                "samples": [],
            }

        # Ignore initial 0.0 cpu placeholder if multiple samples exist
        cpu_vals = [s["cpu_pct"] for s in (samples[1:] if len(samples) > 1 else samples)]
        mem_vals = [s["mem_pct"] for s in samples]
        load_vals = [s["load_1m"] for s in samples]
        rx_vals = [s["net_rx_kbps"] for s in samples]
        tx_vals = [s["net_tx_kbps"] for s in samples]
        fd_vals = [s["open_fds"] for s in samples]

        def _agg(vals: List[float]) -> Dict[str, float]:
            return {
                "min": round(min(vals), 2),
                "avg": round(sum(vals) / len(vals), 2),
                "max": round(max(vals), 2),
            }

        stats = {
            "cpu_pct": _agg(cpu_vals),
            "mem_pct": _agg(mem_vals),
            "mem_total_mb": samples[-1]["mem_total_mb"],
            "load_1m": _agg(load_vals),
            "net_rx_kbps": _agg(rx_vals),
            "net_tx_kbps": _agg(tx_vals),
            "open_fds": _agg([float(x) for x in fd_vals]),
        }

        reasons: List[str] = []
        if stats["cpu_pct"]["avg"] > 85.0:
            reasons.append(f"压测机 CPU 均值偏高 ({stats['cpu_pct']['avg']}%)")
        if stats["mem_pct"]["max"] > 95.0:
            reasons.append(f"压测机内存峰值偏高 ({stats['mem_pct']['max']}%)")
        if stats["load_1m"]["max"] > self._cpu_cores * 2.0:
            reasons.append(f"压测机 Load1m 超过 2x 核数 ({stats['load_1m']['max']} / {self._cpu_cores} cores)")

        # Downsample time series to <= 60 points for compact report storage
        if len(samples) > 60:
            step = max(1, len(samples) // 60)
            compact = samples[::step]
            if compact[-1] is not samples[-1]:
                compact.append(samples[-1])
        else:
            compact = samples

        return {
            "node": self.node_label,
            "os": f"{platform.system()} {platform.machine()}",
            "cpu_cores": self._cpu_cores,
            "duration_s": round(max(0.0, (self._stopped_at or time.time()) - self._started_at), 2),
            "sample_count": len(samples),
            "client_bottleneck_detected": len(reasons) > 0,
            "bottleneck_reasons": reasons,
            "stats": stats,
            "samples": compact,
        }
