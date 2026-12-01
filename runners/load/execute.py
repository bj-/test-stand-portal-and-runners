"""Environment-only entry point for the two bounded load images (stdlib only)."""
import csv
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import time
import xml.etree.ElementTree as ET

from settings import validate_exporters, validate_options, validate_origin, validate_run_id

HERE = Path(__file__).resolve().parent
ACTIVE = None


class Cancelled(Exception):
    pass


def interrupted(signum, frame):
    raise Cancelled(f"cancelled by signal {signum}")


def stop_child(child):
    if child.poll() is None:
        # In Docker the engine (including Java children) owns a separate group.
        if os.name == "posix":
            os.killpg(child.pid, signal.SIGTERM)
        else:
            child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if os.name == "posix":
                os.killpg(child.pid, signal.SIGKILL)
            else:
                child.kill()
            child.wait(timeout=5)


def run_child(command, env, output, timeout):
    global ACTIVE
    with (output / "engine.log").open("w", encoding="utf-8") as log:
        ACTIVE = subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT,
                                  start_new_session=(os.name == "posix"))
        try:
            return ACTIVE.wait(timeout=timeout)
        finally:
            stop_child(ACTIVE)
            ACTIVE = None


def jmeter_plan(output, export_enabled):
    tree = ET.parse(HERE / "health.jmx")
    listener = tree.find(".//BackendListener")
    listener.set("enabled", "true" if export_enabled else "false")
    path = output / "health.jmx"
    tree.write(path, encoding="utf-8", xml_declaration=True)
    return path


def child_configuration(engine, options, target, run_id, output, otlp, influx):
    # Only required environment is forwarded; inherited K6_*, JAVA_TOOL_OPTIONS,
    # proxy settings and JMETER_* must not override this fixed scenario.
    env = {key: os.environ[key] for key in ("PATH", "HOME", "JAVA_HOME", "LANG", "SystemRoot")
           if key in os.environ}
    env.update({"RUN_TARGET": target, "RUN_ID": run_id, "RUN_OUTPUT": str(output),
                "RUN_OPTIONS": json.dumps(options, allow_nan=False)})
    if engine == "k6":
        command = ["k6", "run", "--address", "127.0.0.1:6565", "--no-usage-report"]
        if otlp:
            # k6 1.0.0 uses EXPORTER_TYPE=http, meaning OTLP HTTP/protobuf.
            env.update({"K6_OTEL_EXPORTER_TYPE": "http", "K6_OTEL_HTTP_EXPORTER_ENDPOINT": otlp,
                        "K6_OTEL_HTTP_EXPORTER_INSECURE": "true",
                        "K6_OTEL_HTTP_EXPORTER_URL_PATH": "/v1/metrics",
                        "K6_OTEL_SERVICE_NAME": f"stand-{run_id}",
                        "K6_OTEL_METRIC_PREFIX": "k6_", "K6_OTEL_EXPORT_INTERVAL": "1s"})
            command += ["--out", "experimental-opentelemetry"]
        return command + [str(HERE / "health.js")], env
    origin = validate_origin(target)
    properties = {
        "vus": options["vus"], "duration": options["duration_seconds"],
        "target_scheme": origin.scheme, "target_host": origin.hostname,
        "target_port": origin.port or (443 if origin.scheme == "https" else 80),
        "application": f"stand-{run_id}", "influx_url": influx,
        "jmeter.save.saveservice.output_format": "csv",
        "jmeter.save.saveservice.print_field_names": "true",
        "jmeter.save.saveservice.timestamp_format": "ms",
        "jmeter.save.saveservice.response_data": "false",
        "jmeter.save.saveservice.response_data.on_error": "false",
        "jmeter.save.saveservice.samplerData": "false",
        "jmeter.save.saveservice.assertion_results_failure_message": "false",
        "jmeter.save.saveservice.time": "true", "jmeter.save.saveservice.successful": "true",
        "jmeter.save.saveservice.label": "true", "jmeter.save.saveservice.response_code": "true",
    }
    prop_file = output / "run.properties"
    prop_file.write_text("".join(f"{key}={value}\n" for key, value in properties.items()), encoding="utf-8")
    # Keep the JVM budget below the Compose memory cap.
    env["HEAP"] = "-Xms128m -Xmx256m -XX:MaxMetaspaceSize=128m"
    plan = jmeter_plan(output, bool(influx))
    return ["/opt/jmeter/bin/jmeter", "-n", "-t", str(plan), "-q", str(prop_file),
            "-l", str(output / "results.jtl"), "-j", str(output / "jmeter.log"),
            "-e", "-o", str(output / "html")], env


def k6_metrics(path):
    metrics = json.loads(path.read_text(encoding="utf-8"))["metrics"]
    return {"requests": metrics["http_reqs"]["values"]["count"],
            "error_rate": metrics["health_errors"]["values"]["rate"],
            "p95_ms": metrics["http_req_duration"]["values"]["p(95)"]}


def jmeter_metrics(path):
    with path.open(newline="", encoding="utf-8") as source:
        samples = list(csv.DictReader(source))
    if not samples:
        raise ValueError("JMeter produced no samples")
    elapsed = []
    failures = 0
    for sample in samples:
        if sample["label"] != "GET /health" or sample["success"] not in ("true", "false"):
            raise ValueError("unexpected JMeter sample")
        value = float(sample["elapsed"])
        if not math.isfinite(value) or value < 0:
            raise ValueError("invalid JMeter elapsed time")
        elapsed.append(value)
        failures += sample["success"] != "true" or sample["responseCode"] != "200"
    elapsed.sort()
    return {"requests": len(samples), "error_rate": failures / len(samples),
            "p95_ms": elapsed[math.ceil(len(samples) * .95) - 1]}


def evaluate(metrics, options, duration):
    for key in ("requests", "error_rate", "p95_ms"):
        if type(metrics[key]) not in (int, float) or not math.isfinite(metrics[key]):
            raise ValueError("engine emitted invalid metrics")
    if metrics["requests"] <= 0 or not 0 <= metrics["error_rate"] <= 1 or metrics["p95_ms"] < 0:
        raise ValueError("engine emitted invalid or empty metrics")
    return [
        {"name": "health error rate", "passed": metrics["error_rate"] <= options["max_error_rate"],
         "duration": duration, "message": f'{metrics["error_rate"]:.6g} <= {options["max_error_rate"]}'},
        {"name": "health p95 latency", "passed": metrics["p95_ms"] <= options["max_p95_ms"],
         "duration": duration, "message": f'{metrics["p95_ms"]:.6g} ms <= {options["max_p95_ms"]} ms'},
    ]


def write_result(output, checks, metrics):
    temp = output / "checks.json.tmp"
    temp.write_text(json.dumps({"checks": checks, "metrics": metrics}, ensure_ascii=False,
                               indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temp.replace(output / "checks.json")


def main():
    started = time.monotonic()
    output = Path(os.environ.get("RUN_OUTPUT", "/results")).resolve()
    metrics = {}
    try:
        output.mkdir(parents=True, exist_ok=True)
        for name in ("summary.json", "results.jtl", "html", "engine.log", "checks.json"):
            if (output / name).exists():
                raise ValueError(f"output directory already contains {name}; use a new run directory")
        options = validate_options(json.loads(os.environ.get("RUN_OPTIONS", "{}")))
        engine = os.environ["LOAD_ENGINE"]
        if options["engine"] != engine:
            raise ValueError("options.engine must match installed image LOAD_ENGINE")
        target = os.environ["RUN_TARGET"]
        validate_origin(target)
        run_id = validate_run_id(os.environ["RUN_ID"])
        otlp, influx = os.environ.get("RUN_OTLP_ENDPOINT", ""), os.environ.get("RUN_INFLUX_URL", "")
        validate_exporters(otlp, influx)
        command, env = child_configuration(engine, options, target, run_id, output, otlp, influx)
        code = run_child(command, env, output, options["duration_seconds"] + 45)
        if code != 0:
            raise RuntimeError(f"{engine} exited {code}; see engine.log")
        metrics = k6_metrics(output / "summary.json") if engine == "k6" else jmeter_metrics(output / "results.jtl")
        if engine == "jmeter" and not (output / "html" / "index.html").is_file():
            raise RuntimeError("JMeter HTML report missing")
        checks = evaluate(metrics, options, time.monotonic() - started)
        result = 0 if all(check["passed"] for check in checks) else 1
    except (Exception, KeyboardInterrupt) as error:
        checks = [{"name": "load infrastructure", "passed": False,
                   "duration": time.monotonic() - started,
                   "message": f"{type(error).__name__}: {error}"}]
        result = 2
    try:
        write_result(output, checks, metrics)
    except OSError as error:
        print(f"cannot write checks.json: {error}", flush=True)
        return 2
    return result


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    raise SystemExit(main())
