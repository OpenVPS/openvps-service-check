#!/usr/bin/env python3
"""openvps-service-check: check services in dependency order and say what broke.

Reads a small JSON file that lists services, how to check each one (a TCP port,
an HTTP endpoint, a shell command or a systemd unit) and what depends on what.
It checks the dependencies first, skips anything whose dependency is down, and
reports which services are affected by a failure.

Exit code 1 when a required service is down, so it can gate a deploy.
"""

import argparse
import json
import socket
import subprocess
import sys
import urllib.error
import urllib.request

UP = "up"
DOWN = "down"
SKIP = "skip"


class ConfigError(Exception):
    pass


def load_config(path):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except OSError as exc:
        raise ConfigError("cannot read %s: %s" % (path, exc.strerror))
    except ValueError as exc:
        raise ConfigError("%s is not valid JSON: %s" % (path, exc))
    services = data.get("services")
    if not isinstance(services, list) or not services:
        raise ConfigError("%s needs a non-empty 'services' list" % path)
    known = set()
    cleaned = []
    for index, item in enumerate(services):
        if not isinstance(item, dict) or "name" not in item:
            raise ConfigError("service %d has no name" % (index + 1))
        name = str(item["name"]).strip()
        if not name:
            raise ConfigError("service %d has an empty name" % (index + 1))
        if name in known:
            raise ConfigError("service %s is listed twice" % name)
        known.add(name)
        check = item.get("check")
        if not isinstance(check, dict) or "type" not in check:
            raise ConfigError("service %s has no check.type" % name)
        cleaned.append({
            "name": name,
            "check": check,
            "depends_on": [str(dep) for dep in item.get("depends_on", [])],
            "required": bool(item.get("required", True)),
            "description": str(item.get("description", "")),
        })
    for item in cleaned:
        for dep in item["depends_on"]:
            if dep not in known:
                raise ConfigError("%s depends on unknown service %s"
                                  % (item["name"], dep))
    return cleaned


def order_services(services):
    """Return services sorted so that dependencies come first."""
    by_name = {item["name"]: item for item in services}
    ordered = []
    state = {}

    def visit(name, trail):
        if state.get(name) == "done":
            return
        if state.get(name) == "visiting":
            cycle = " -> ".join(trail + [name])
            raise ConfigError("dependency cycle: %s" % cycle)
        state[name] = "visiting"
        for dep in by_name[name]["depends_on"]:
            visit(dep, trail + [name])
        state[name] = "done"
        ordered.append(by_name[name])

    for item in services:
        visit(item["name"], [])
    return ordered


def check_port(check, timeout):
    host = check.get("host", "127.0.0.1")
    port = int(check.get("port", 0))
    if not port:
        return False, "no port given"
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, "port %s:%d is open" % (host, port)
    except socket.timeout:
        return False, "port %s:%d timed out" % (host, port)
    except OSError as exc:
        return False, "port %s:%d failed: %s" % (host, port, exc.strerror or exc)


def check_http(check, timeout):
    url = check.get("url", "")
    if not url:
        return False, "no url given"
    expect = check.get("expect_status")
    request = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.getcode()
    except urllib.error.HTTPError as exc:
        status = exc.code
    except Exception as exc:  # network errors of every kind
        return False, "%s failed: %s" % (url, exc)
    if expect is not None:
        ok = status == int(expect)
    else:
        ok = status < 400
    return ok, "%s returned %d" % (url, status)


def check_command(check, timeout):
    command = check.get("command", "")
    if not command:
        return False, "no command given"
    try:
        result = subprocess.run(command, shell=True, timeout=timeout,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    except subprocess.TimeoutExpired:
        return False, "command timed out after %ss" % timeout
    except OSError as exc:
        return False, "command failed to start: %s" % exc
    output = (result.stdout or b"").decode("utf-8", "replace").strip()
    detail = "command exited %d" % result.returncode
    if output:
        detail += ": " + output.splitlines()[0][:120]
    return result.returncode == 0, detail


def check_unit(check, timeout):
    unit = check.get("unit", "")
    if not unit:
        return False, "no unit given"
    return check_command({"command": "systemctl is-active %s" % unit}, timeout)


CHECKERS = {
    "port": check_port,
    "http": check_http,
    "command": check_command,
    "unit": check_unit,
}


def run_checks(services, timeout):
    results = {}
    for item in order_services(services):
        down_deps = [dep for dep in item["depends_on"]
                     if results[dep]["state"] in (DOWN, SKIP)]
        if down_deps:
            results[item["name"]] = {
                "name": item["name"],
                "state": SKIP,
                "detail": "depends on %s" % ", ".join(down_deps),
                "required": item["required"],
                "description": item["description"],
                "depends_on": item["depends_on"],
            }
            continue
        kind = item["check"].get("type")
        checker = CHECKERS.get(kind)
        if checker is None:
            ok, detail = False, "unknown check type %s" % kind
        else:
            ok, detail = checker(item["check"], timeout)
        results[item["name"]] = {
            "name": item["name"],
            "state": UP if ok else DOWN,
            "detail": detail,
            "required": item["required"],
            "description": item["description"],
            "depends_on": item["depends_on"],
        }
    return results


def affected_map(services, results):
    """For every down service, list the services that depend on it, directly or not."""
    affected = {}
    for item in services:
        if results[item["name"]]["state"] != DOWN:
            continue
        blocked = []
        frontier = [item["name"]]
        while frontier:
            current = frontier.pop()
            for other in services:
                if current in other["depends_on"] and other["name"] not in blocked:
                    blocked.append(other["name"])
                    frontier.append(other["name"])
        affected[item["name"]] = blocked
    return affected


def render_text(services, results, timeout):
    affected = affected_map(services, results)
    out = ["openvps-service-check", ""]
    order = [item["name"] for item in order_services(services)]
    for name in order:
        row = results[name]
        label = {"up": "UP  ", "down": "DOWN", "skip": "SKIP"}[row["state"]]
        optional = "" if row["required"] else " (optional)"
        out.append("%-20s %s  %s%s" % (name, label, row["detail"], optional))
        for dependent in affected.get(name, []):
            out.append("%-20s       affects %s" % ("", dependent))
    down = [results[name] for name in order if results[name]["state"] == DOWN]
    skipped = [results[name] for name in order if results[name]["state"] == SKIP]
    failed = [row for row in down if row["required"]]
    out.append("")
    out.append("summary: %d up, %d down, %d skipped, timeout %ss"
               % (len(order) - len(down) - len(skipped), len(down), len(skipped), timeout))
    if failed:
        out.append("FAILED: " + ", ".join(row["name"] for row in failed))
    elif down:
        out.append("OK: only optional services are down")
    else:
        out.append("OK: every service answered")
    return "\n".join(out)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="openvps-service-check",
        description="Check services in dependency order and report failures.",
    )
    parser.add_argument("--config", default="services.json",
                        help="services file (default: services.json)")
    parser.add_argument("--timeout", type=float, default=3.0,
                        help="seconds to wait for each check (default 3)")
    parser.add_argument("--json", action="store_true", help="JSON output")
    opts = parser.parse_args(argv)

    try:
        services = load_config(opts.config)
        order_services(services)
    except ConfigError as exc:
        sys.stderr.write("openvps-service-check: %s\n" % exc)
        return 2

    results = run_checks(services, opts.timeout)
    affected = affected_map(services, results)
    order = [item["name"] for item in order_services(services)]
    failed = [results[name] for name in order
              if results[name]["state"] == DOWN and results[name]["required"]]
    optional_down = [results[name] for name in order
                     if results[name]["state"] == DOWN and not results[name]["required"]]

    if opts.json:
        print(json.dumps({
            "config": opts.config,
            "ok": not failed,
            "failed": [row["name"] for row in failed],
            "optional_down": [row["name"] for row in optional_down],
            "order": order,
            "services": [dict(results[name], affects=affected.get(name, []))
                         for name in order],
        }, indent=2))
    else:
        print(render_text(services, results, opts.timeout))

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
