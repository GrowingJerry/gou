from concurrent.futures import ThreadPoolExecutor
from math import ceil
from statistics import mean
from threading import Event, Lock
from time import monotonic, sleep

from apps.api_test.runner import check_target, probe


def measure(scenario):
    check_target(scenario.project_id, scenario.endpoint, "GET")
    start = monotonic()

    def worker(i):
        sleep(scenario.ramp_up_seconds * i / scenario.users)
        samples = []
        while monotonic() - start < scenario.duration_seconds and len(samples) < 25:
            samples.append(probe(scenario.endpoint))
            sleep(0.1)
        return samples

    with ThreadPoolExecutor(max_workers=scenario.users) as pool:
        samples = [
            s for block in pool.map(worker, range(scenario.users)) for s in block
        ]
    elapsed = monotonic() - start
    return _metrics(samples, elapsed)


def _metrics(samples, elapsed):
    times = sorted(s["ms"] for s in samples)
    n = len(times)
    if not n:
        raise ValueError("未采集到有效样本")
    passed = sum(s["passed"] for s in samples)
    return dict(
        status="passed" if passed == n else "failed",
        throughput=round(n / elapsed, 2),
        avg_latency=round(mean(times), 2),
        p95_latency=times[ceil(n * 0.95) - 1],
        error_rate=round(100 * (n - passed) / n, 2),
        duration_seconds=round(elapsed),
        metrics={
            "total": n,
            "passed": passed,
            "failed": n - passed,
            "duration_ms": round(elapsed * 1000),
        },
    )


def measure_reads(scenario, reads, limit, *, headers, row_ids):
    start = monotonic()
    stop, lock = Event(), Lock()
    issued = 0

    def worker(i):
        nonlocal issued
        stop.wait(scenario.ramp_up_seconds * i / scenario.users)
        samples = []
        for _ in range(25):
            with lock:
                if stop.is_set() or issued >= limit or monotonic() - start >= scenario.duration_seconds:
                    break
                read = reads[issued % len(reads)]
                issued += 1
            try:
                check_target(scenario.project_id, read['url'], 'GET')
                if read['grant_url'] != read['url']:
                    check_target(scenario.project_id, read['grant_url'], 'GET')
                sample = probe(read['url'], 'GET', read['expected'], read['query'], {**read['headers'], **headers})
            except Exception:
                stop.set()
                raise
            samples.append({**sample, 'row_id': row_ids[read['row'] - 1]})
            if sample['outcome'] != 'passed':
                stop.set()
            stop.wait(0.1)
        return samples

    if scenario.users == 1:
        samples = worker(0)
    else:
        with ThreadPoolExecutor(max_workers=scenario.users) as pool:
            samples = [sample for batch in pool.map(worker, range(scenario.users)) for sample in batch]
    result = _metrics(samples, monotonic() - start)
    counts = {}
    for sample in samples:
        key = sample['row_id']
        counts[key] = counts.get(key, 0) + 1
    result['metrics']['samples_by_row'] = counts
    return result
