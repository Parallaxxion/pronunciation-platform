"""Bounded load-test helpers; never collect process environments or credentials."""
import json
import math
import os
from pathlib import Path
import platform
import threading
import time

import psutil


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w', encoding='utf-8') as stream:
        os.chmod(temporary, 0o600)
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    temporary.replace(path)


def percentiles(values):
    values = sorted(values)
    if not values:
        return {'n': 0, 'p50_ms': None, 'p95_ms': None, 'max_ms': None}
    return {'n': len(values), 'p50_ms': round(values[math.ceil(.5*len(values))-1]*1000, 2),
            'p95_ms': round(values[math.ceil(.95*len(values))-1]*1000, 2),
            'max_ms': round(values[-1]*1000, 2)}


def machine():
    return {'os': platform.platform(), 'python': platform.python_version(),
            'cpu_logical': psutil.cpu_count(), 'cpu_physical': psutil.cpu_count(logical=False),
            'memory_gib': round(psutil.virtual_memory().total/2**30, 2)}


class ResourceSampler:
    """RSS sum may double-count shared pages; CPU 100% means one logical core."""
    def __init__(self, pid, min_available_gib=2, max_rss_gib=5):
        self.pid = pid
        self.min_available = min_available_gib
        self.max_rss = max_rss_gib
        self.samples = []
        self.stop = threading.Event()
        self.limit_reason = None
        self.known = {}
        self.thread = threading.Thread(target=self.run, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def run(self):
        while not self.stop.is_set():
            try:
                parent = psutil.Process(self.pid)
                processes = [parent, *parent.children(recursive=True)]
                rss, cpu = 0, 0
                for process in processes:
                    try:
                        cached = self.known.setdefault(process.pid, process)
                        rss += cached.memory_info().rss
                        cpu += cached.cpu_percent()
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
                available = psutil.virtual_memory().available / 2**30
                self.samples.append({'monotonic': time.monotonic(), 'process_rss_gib': rss/2**30,
                    'process_cpu_percent': cpu, 'system_cpu_percent': psutil.cpu_percent(),
                    'available_gib': available})
                if available < self.min_available:
                    self.limit_reason = 'system_available_memory_below_guard'
                if rss/2**30 > self.max_rss:
                    self.limit_reason = 'tested_process_rss_above_guard'
            except psutil.NoSuchProcess:
                break
            self.stop.wait(.25)

    def summary(self, since=0):
        rows = [x for x in self.samples if x['monotonic'] >= since]
        return {'samples': len(rows), 'process_rss_peak_gib': round(max((x['process_rss_gib'] for x in rows), default=0), 3),
                'process_cpu_peak_percent': round(max((x['process_cpu_percent'] for x in rows), default=0), 1),
                'process_cpu_mean_percent': round(sum(x['process_cpu_percent'] for x in rows)/max(1,len(rows)), 1),
                'available_memory_min_gib': round(min((x['available_gib'] for x in rows), default=0), 3),
                'limit_reason': self.limit_reason}

    def __exit__(self, *args):
        self.stop.set()
        self.thread.join(timeout=2)
