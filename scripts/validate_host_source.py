"""Run the deterministic Cursor companion against explicit clean source commits.

The driver exports both commits into a fresh external run directory. It never edits
input checkouts, contacts an installed App or launches the vendor's executable.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import xml.etree.ElementTree as ET

FIXTURE = "CursorSourceIntegrationTests.swift"
TEST_PRODUCT = "ComputerMCPMacOSTests"
CASES = {
    "package", "declarations", "dual-authority", "cli", "mcp", "skills",
    "worktree", "container", "boundaries", "continuation", "cancellation",
    "scoped-revocation", "host-removal", "cleanup",
}
VENDOR_CASES = {
    "dual-authority", "cold-warm-ownership", "seatbelt-boundaries", "ordinary-cancel",
    "native-result-races", "pending-answer-cancel", "forced-stop-isolation", "startup-cancellation",
    "lost-start-reply", "pending-start-closure", "cleanup",
}
SELECTORS = {
    "source": "CursorSourceIntegrationTests/sourceConsumer",
    "vendor-stop": "CursorSourceIntegrationTests/registeredVendorStop",
}
INPUTS = (
    "computer-mcp-plugin.toml", "tests/Fixtures/" + FIXTURE + ".txt",
    "tests/Fixtures/vendor.py", "tests/Fixtures/vendor_start_transport.py",
    "scripts/validate_host_source.py",
    "bin/cursor-mcp-adapter", "bin/plugin_runtime.py", "cli-tree.json",
    "bin/cursor_vendor_execution.py", "cursor-vendor-execution.json",
    "scripts/build_package.py", "scripts/validate_host.py",
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def revision(value):
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise argparse.ArgumentTypeError("Use a full lowercase 40-character commit SHA")
    return value


def absolute(value):
    path = Path(value)
    if not path.is_absolute():
        raise argparse.ArgumentTypeError("Use an absolute path")
    return path.resolve()


def git(root, *arguments):
    return subprocess.check_output(
        ["git", "-C", str(root), *arguments], text=True,
        stderr=subprocess.PIPE, timeout=15).strip()


def verify_source(root, sha):
    revision(sha)
    if not root.is_dir() or git(root, "rev-parse", "--show-toplevel") != str(root):
        raise ValueError("Source must be an existing repository root")
    if git(root, "rev-parse", "HEAD") != sha:
        raise ValueError("Source HEAD differs from its supplied commit")
    if git(root, "status", "--porcelain=v1", "--untracked-files=all"):
        raise ValueError("Source checkout must be clean, including untracked files")


def contains(parent, child):
    return child == parent or parent in child.parents


def location_contains(parent, child):
    if contains(parent, child):
        return True
    try:
        parent_info = parent.stat()
    except FileNotFoundError:
        return False
    # A fresh output can have missing components beneath an existing ancestor.
    for path in (child, *child.parents):
        try:
            path_info = path.stat()
        except FileNotFoundError:
            continue
        if os.path.samestat(parent_info, path_info):
            return True
    return False


def validate_locations(host, plugin, output):
    if location_contains(host, plugin) or location_contains(plugin, host):
        raise ValueError("Host and plugin must be separate, non-nested source checkouts")
    if not output.is_absolute():
        raise ValueError("Output must be an absolute path")
    if output.is_symlink():
        raise ValueError("Output must be a new external directory")
    output = output.resolve()
    if any(location_contains(root, output) or location_contains(output, root) for root in (host, plugin)):
        raise ValueError("Output must be outside both source checkouts and their ancestors")
    if output.exists():
        raise ValueError("Output must be a new external directory")
    return output


def run_process(command, cwd, environment, log, timeout, *, exit_codes=(0,)):
    """Bound execution/output and reap the driver-owned command group on every exit."""
    with log.open("wb") as stream:
        process = subprocess.Popen(
            command, cwd=cwd, env=environment, stdout=stream,
            stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.monotonic() + timeout
        failure = None
        try:
            while process.poll() is None:
                if time.monotonic() >= deadline:
                    raise TimeoutError("Command exceeded its deadline")
                if log.stat().st_size > 32 * 1024 * 1024:
                    raise RuntimeError("Command exceeded its 32 MiB output bound")
                time.sleep(0.05)
            if process.returncode not in exit_codes:
                raise RuntimeError(f"Command exited {process.returncode}; inspect {log}")
        except BaseException as error:
            failure = error
        finally:
            try:
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError:
                    pass
                else:
                    os.killpg(process.pid, signal.SIGKILL)
                    if failure is None:
                        failure = RuntimeError("Command left descendants; its group was terminated")
            finally:
                process.wait(timeout=5)
        if failure:
            raise failure
        if log.stat().st_size > 32 * 1024 * 1024:
            raise RuntimeError("Command exceeded its 32 MiB output bound")
        return process.returncode


def extract_source(archive, destination):
    """Export only bounded regular files and directories into a fresh directory."""
    if archive.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("Source archive exceeds 128 MiB")
    destination.mkdir()
    total = 0
    with tarfile.open(archive, "r:") as source:
        for index, entry in enumerate(source):
            target = destination / entry.name
            if (index >= 20000 or entry.name.startswith("/")
                    or ".." in Path(entry.name).parts or not contains(destination, target)
                    or not (entry.isdir() or entry.isfile())):
                raise ValueError("Unsafe or oversized source archive")
            total += entry.size
            if total > 128 * 1024 * 1024:
                raise ValueError("Expanded source exceeds 128 MiB")
            if entry.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.extractfile(entry) as incoming, target.open("xb") as outgoing:
                    shutil.copyfileobj(incoming, outgoing)
                target.chmod(0o755 if entry.mode & 0o111 else 0o644)


def export_source(root, sha, destination, environment, output):
    archive = output / (destination.name + ".tar")
    try:
        run_process(
            ["git", "-C", str(root), "archive", "--format=tar", "--output", str(archive), sha],
            output, environment, output / (destination.name + "-export.log"), 30)
        extract_source(archive, destination)
    finally:
        archive.unlink(missing_ok=True)


def validate_evidence(observed, run_id, expected_cases=CASES):
    if not isinstance(observed, dict):
        raise ValueError("Consumer case evidence must be an object")
    cases = observed.get("cases")
    if (observed.get("kind") != "deterministic" or observed.get("run_id") != run_id
            or type(observed.get("tests_executed")) is not int or observed["tests_executed"] < 1
            or not isinstance(cases, list) or len(cases) != len(expected_cases)
            or any(not isinstance(case, str) for case in cases) or set(cases) != expected_cases):
        raise ValueError("Consumer case evidence is incomplete, duplicated or stale")


def validate_acquisitions(rows):
    if not isinstance(rows, list) or len(rows) != 2 or any(not isinstance(row, dict) for row in rows):
        raise ValueError("Host did not record the cold and warm Cursor acquisitions")

    def root(row, phase):
        pid = row.get(f"{phase}_pid")
        identity = row.get(f"{phase}_identity")
        if (type(pid) is not int or pid <= 0 or not isinstance(identity, str)
                or not re.fullmatch(r"[1-9][0-9]{0,19}", identity)):
            raise ValueError("Cursor acquisition is missing a durable process identity")
        return pid, identity

    cold, warm = rows
    adapter = root(cold, "adapter")
    if root(warm, "adapter") != adapter or warm.get("adapter_child") != cold.get("adapter_child"):
        raise ValueError("Warm Cursor acquisition did not reuse the cold adapter")
    roots = [adapter]
    ids = [cold.get("adapter_child")]
    for row in rows:
        proofs = row.get("authorization_ids")
        if not isinstance(proofs, list) or len(proofs) != 2:
            raise ValueError("Cursor acquisition is missing caller or provider authority")
        ids.extend([row.get("execution"), *proofs])
        for phase in ("probe", "workload"):
            roots.append(root(row, phase))
            ids.append(row.get(f"{phase}_child"))
    if (len(set(roots)) != len(roots)
            or any(not isinstance(value, str) or not re.fullmatch(
                r"[0-9A-F]{8}-(?:[0-9A-F]{4}-){3}[0-9A-F]{12}", value) for value in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Cursor acquisitions reused a launch, child, execution, or authorization")


def validate_native_stops(stops, acquisitions):
    expected = ("slow", "permission-on-cancel", "error-on-cancel", "ignore-cancel", "complete-on-cancel")
    if not isinstance(stops, list) or len(stops) != len(expected):
        raise ValueError("Cursor did not record all addressed stops")
    requests = []
    turns = []
    for index, (stop, prompt) in enumerate(zip(stops, expected)):
        owner = acquisitions[0 if index < 4 else 1]
        if (not isinstance(stop, dict) or stop.get("prompt") != prompt
                or stop.get("peer_pid") != owner["workload_pid"]
                or stop.get("peer_identity") != owner["workload_identity"]
                or type(stop.get("acp_id")) is not int or stop["acp_id"] <= 0):
            raise ValueError("Cursor stop was not correlated with its acquired workload and ACP turn")
        turns.append((stop["peer_pid"], stop["peer_identity"], stop["acp_id"]))
        requests.extend(stop.get(field) for field in ("stop_request_id", "prompt_request_id"))
        downstream_id = stop.get("downstream_request_id")
        if index == 4 and (not isinstance(downstream_id, str) or not downstream_id):
            raise ValueError("Cursor sibling stop is missing its retained downstream request ID")
    if (len(set(turns)) != len(turns)
            or any(not isinstance(value, str) or not value for value in requests)
            or len(set(requests)) != len(requests)):
        raise ValueError("Cursor stop evidence reused an MCP request or ACP turn")


def validate_startup_cancellation(evidence):
    if not isinstance(evidence, dict):
        raise ValueError("Host did not record startup cancellation")
    control = evidence.get("control")
    cancelled = evidence.get("cancelled")
    if not isinstance(control, dict) or not isinstance(cancelled, dict):
        raise ValueError("Host did not record both startup trials")
    phase_ids = [trial.get(key) for trial in (control, cancelled)
                 for key in ("acquisition", "execution", "probe", "workload")]
    if (any(not isinstance(value, str) or not re.fullmatch(
                r"[0-9A-F]{8}-(?:[0-9A-F]{4}-){3}[0-9A-F]{12}", value)
            for value in phase_ids) or len(set(phase_ids)) != len(phase_ids)):
        raise ValueError("Startup phase identities are missing or shared")
    pids = [evidence.get("adapter_pid"), evidence.get("sibling_pid"),
            control.get("probe_pid"), control.get("workload_pid"), cancelled.get("probe_pid")]
    if (any(type(pid) is not int or pid <= 0 for pid in pids) or len(set(pids)) != len(pids)
            or any(trial.get("probe_state") != "retired" for trial in (control, cancelled))
            or control.get("result") != "opened" or control.get("workload_starts") != 1
            or cancelled.get("result") != "cancelled" or cancelled.get("workload_starts") != 0
            or cancelled.get("workload_state") != "never_dispatched"):
        raise ValueError("Startup cancellation did not prove exact workload sealing")


def validate_start_recovery(lost, closure):
    phases = (("before_dispatch", "never_dispatched", 0), ("after_dispatch", "retired", 1))
    if not isinstance(closure, dict):
        raise ValueError("Host did not record pending connection closure")
    for record in (lost, *(closure.get(key) for key, _, _ in phases)):
        if not isinstance(record, dict):
            raise ValueError("Host did not record startup recovery")
        identities = [record.get(key) for key in ("acquisition", "execution", "probe", "workload")]
        if (any(not isinstance(value, str) or not re.fullmatch(
                    r"[0-9A-F]{8}-(?:[0-9A-F]{4}-){3}[0-9A-F]{12}", value)
                for value in identities) or len(set(identities)) != len(identities)
                or not all(isinstance(record.get(key), str) and record[key]
                           for key in ("request_id", "downstream_request_id"))):
            raise ValueError("Startup recovery identities are incomplete")
    pids = [lost.get("workload_pid"), lost.get("sibling_pid")]
    if (any(type(pid) is not int or pid <= 0 for pid in pids) or pids[0] == pids[1]
            or lost.get("retired_at_lookup") is not False
            or lost.get("retired_after_cleanup") is not True
            or type(lost.get("workload_starts")) is not int or lost["workload_starts"] != 1
            or lost.get("workload_state") != "retired" or lost.get("result") != "timeout"):
        raise ValueError("Lost start reply did not reconcile exactly one retired workload")
    for key, workload_state, workload_starts in phases:
        record = closure[key]
        if (type(record.get("workload_starts")) is not int or record["workload_starts"] != workload_starts
                or record.get("probe_state") != "retired" or record.get("workload_state") != workload_state
                or record.get("result") != "outcome_unknown" or record.get("cleanup") != "confirmed"):
            raise ValueError(f"Private channel closure did not confirm cleanup {key}")


def swift_test_results(report, suites, exit_code):
    if report.stat().st_size > 65536:
        raise ValueError("Swift test report exceeds its bound")
    try:
        root = ET.parse(report).getroot()
    except ET.ParseError as error:
        raise ValueError("Invalid Swift test report") from error
    expected = {SELECTORS[suite].split("/")[1] + "()": suite for suite in suites}
    results = {}
    for row in root.findall(".//testcase"):
        suite = expected.get(row.get("name"))
        if (suite is None or suite in results
                or row.get("classname") != f"{TEST_PRODUCT}.CursorSourceIntegrationTests"
                or row.find("skipped") is not None):
            raise ValueError("Swift test report did not match the selected cases")
        results[suite] = row.find("failure") is None and row.find("error") is None
    if results.keys() != set(suites) or exit_code != int(not all(results.values())):
        raise ValueError("Swift test report did not account for the runner result")
    return results


def verify_suite(suite, evidence, result):
    if evidence.stat().st_size > 65536:
        raise ValueError("Case evidence exceeds its bound")
    observed = json.loads(evidence.read_text())
    validate_evidence(observed, result["run_id"], VENDOR_CASES if suite == "vendor-stop" else CASES)
    if observed["tests_executed"] != 1:
        raise ValueError("Case evidence count differs from the Swift test report")
    if suite == "vendor-stop":
        acquisitions = observed.get("acquisitions")
        validate_acquisitions(acquisitions)
        native_stops = observed.get("native_stops")
        validate_native_stops(native_stops, acquisitions)
        startup = observed.get("startup_cancellation")
        validate_startup_cancellation(startup)
        lost = observed.get("lost_start_reply")
        closure = observed.get("pending_start_closure")
        validate_start_recovery(lost, closure)
        result.update(
            acquisitions=acquisitions, native_stops=native_stops, startup_cancellation=startup,
            lost_start_reply=lost, pending_start_closure=closure)
    result["cases"] = sorted(observed["cases"])
    result["tests_executed"] = observed["tests_executed"]


def verify_packaged_identity(host, plugin, scratch, archive, environment, output):
    bin_path = subprocess.check_output(
        ["/usr/bin/swift", "build", "--build-system", "swiftbuild", "--scratch-path", str(scratch),
         "--show-bin-path"], cwd=host, env=environment, stderr=subprocess.PIPE,
        text=True, timeout=15).strip()
    worker = (Path(bin_path) / "computer-mcp").resolve(strict=True)
    if not worker.is_relative_to(scratch):
        raise ValueError("Archive worker is outside the run's Host build")
    host_version = json.loads((host / "Version.json").read_text())["version"]
    run_process(
        [sys.executable, "-B", str(plugin / "scripts/validate_host.py"),
         "--host", str(worker), "--expected-host-version", host_version,
         "--archive", str(archive), "--output", str(output / "archive")],
        plugin, environment, output / "archive-validation.log", 120)


def run(args):
    output = validate_locations(args.host_source, args.plugin_source, args.output)
    verify_source(args.host_source, args.host_sha)
    verify_source(args.plugin_source, args.plugin_sha)
    suites = tuple(SELECTORS) if args.suite == "both" else (args.suite,)
    before = {name: digest(args.plugin_source / name) for name in INPUTS}
    output.mkdir(parents=True)
    host = output / "host-source"
    plugin = output / "plugin-source"
    scratch = output / "build"
    packages = output / "package"
    report = output / "swift-test.xml"
    log = output / "swift-test.log"
    results = {}
    suite_outputs = {suite: output / suite if len(suites) > 1 else output for suite in suites}
    common_result = {
        "host_sha": args.host_sha, "plugin_sha": args.plugin_sha, "inputs_sha256": before,
        "kind": "deterministic", "native_verified": False, "python": sys.executable,
        "python_sha256": digest(Path(sys.executable)), "status": "failed", "cleanup": "pending",
    }
    environment = dict(os.environ)
    # Bind the fixture and native archive worker to this run's staged sources and build.
    for key in list(environment):
        if key.startswith("COMPUTER_MCP_CURSOR_") or key == "COMPUTER_MCP_TEST_GATEWAY_EXECUTABLE":
            del environment[key]
    environment.update({
        "COMPUTER_MCP_CURSOR_PLUGIN": str(plugin),
        "COMPUTER_MCP_CURSOR_PYTHON": sys.executable,
    })
    for suite, directory in suite_outputs.items():
        if directory != output:
            directory.mkdir()
        run_id = os.urandom(16).hex()
        results[suite] = dict(common_result, suite=suite, run_id=run_id)
        prefix = "COMPUTER_MCP_CURSOR_" + suite.upper().replace("-", "_")
        environment[prefix + "_CASES"] = str(directory / "cases.json")
        environment[prefix + "_RUN_ID"] = run_id
    failures = []
    try:
        export_source(args.host_source, args.host_sha, host, environment, output)
        export_source(args.plugin_source, args.plugin_sha, plugin, environment, output)
        for name, expected in before.items():
            if digest(plugin / name) != expected:
                raise ValueError("Exported plugin differs from its source commit")
        target = host / "Tests" / TEST_PRODUCT / FIXTURE
        if not target.parent.is_dir():
            raise ValueError("Host does not provide the required macOS test target")
        with target.open("xb") as destination:
            destination.write((plugin / INPUTS[1]).read_bytes())
        if "vendor-stop" in suites:
            run_process(
                [sys.executable, "-B", str(plugin / "scripts/build_package.py"), str(packages)],
                plugin, environment, output / "package-build.log", 30)
            archive = packages / "cursor.zip"
            archive_sha256 = digest(archive)
            results["vendor-stop"]["archive_sha256"] = archive_sha256
            environment["COMPUTER_MCP_CURSOR_ARCHIVE"] = str(archive)
            environment["COMPUTER_MCP_CURSOR_ARCHIVE_SHA256"] = archive_sha256
        command = [
            "/usr/bin/swift", "test", "--build-system", "swiftbuild", "--test-product", TEST_PRODUCT,
            "--disable-index-store",
            "--force-resolved-versions", "--scratch-path", str(scratch), "--disable-xctest",
            "--xunit-output", str(report),
            "--parallel" if len(suites) > 1 else "--no-parallel",
        ]
        for suite in suites:
            command.extend(["--filter", SELECTORS[suite]])
        exit_code = run_process(command, host, environment, log, args.timeout, exit_codes=(0, 1))
        if exit_code and not report.is_file():
            raise RuntimeError(f"Swift build or test runner failed; inspect {log}")
        swift_results = swift_test_results(report, suites, exit_code)
        for suite, result in results.items():
            try:
                if not swift_results[suite]:
                    raise ValueError(f"Swift test failed; inspect {log}")
                directory = suite_outputs[suite]
                verify_suite(suite, directory / "cases.json", result)
                if suite == "vendor-stop":
                    verify_packaged_identity(host, plugin, scratch, archive, environment, directory)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                result["error"] = str(error)
                failures.append(f"{suite}: {error}")
            else:
                result["status"] = "passed"
    finally:
        # Logs/case evidence survive; all exported sources and build output are owned here.
        try:
            for path in (host, plugin, scratch, packages):
                if path.is_symlink():
                    raise RuntimeError("Run-owned cleanup target was replaced by a symlink")
                if path.exists():
                    shutil.rmtree(path)
            for result in results.values():
                result["cleanup"] = ("confirmed" if result.get("tests_executed") == 1
                                     else "exports-removed; fixture-process-cleanup-unverified")
            verify_source(args.host_source, args.host_sha)
            verify_source(args.plugin_source, args.plugin_sha)
            if {name: digest(args.plugin_source / name) for name in INPUTS} != before:
                raise ValueError("Source input changed during verification")
        except BaseException:
            for result in results.values():
                result["status"] = "failed"
            raise
        finally:
            for suite, result in results.items():
                receipt = suite_outputs[suite] / "receipt.json"
                receipt.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    if failures:
        raise ValueError("; ".join(failures))
    for suite, directory in suite_outputs.items():
        print(json.dumps({"suite": suite, "receipt": str(directory / "receipt.json"), "status": "passed"}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-source", required=True, type=absolute)
    parser.add_argument("--host-sha", required=True, type=revision)
    parser.add_argument("--plugin-source", required=True, type=absolute)
    parser.add_argument("--plugin-sha", required=True, type=revision)
    parser.add_argument("--output", required=True, type=Path,
                        help="fresh absolute directory outside both source checkouts and their ancestors")
    parser.add_argument("--suite", choices=(*SELECTORS, "both"), default="source")
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args(argv)
    if not 1 <= args.timeout <= 1800:
        parser.error("--timeout must be between 1 and 1800 seconds")
    try:
        run(args)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Source verification failed: {error}\n")


if __name__ == "__main__":
    main()
