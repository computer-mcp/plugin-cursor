# Contributing

Read the [architecture](docs/Architecture/README.md) and [interface contract](docs/Reference/Interface.md). Keep vendor-specific behavior in this repository and preserve the host manifest/CLITree/MCP boundaries.

Run the same package and plugin suite as CI on Python 3.13 or 3.14.
On macOS, set `COMPUTER_MCP_TEST_HOST` to the provisioned fixture for the pinned
Host revision before running this command.

```sh
python3 scripts/test_plugin.py /new/output/directory
```

The suite runs the archive's adapter with deterministic ACP and Host channel
peers. It checks CLI binding, MCP metadata, permission choices, native result
translation, cancellation, and cleanup reporting. On macOS, the provisioned
Host also installs the same ZIP and checks a public one-shot ACP call. For
portable package and plugin coverage, run
`python3 scripts/test_plugin.py --plugin-only /new/output/directory`.
CI also runs
`python3 tests/check_runtime_rejection.py` on Python 3.11 and 3.12 to verify that
the packaged entrypoint refuses unsupported interpreters before vendor execution.
When changing the native interface, inspect the matching real executable with
`scripts/validate_native.py --executable PATH`.

Do not commit caches, local credentials or generated runtime state. Publishing a repository or release is a separate explicit action.

Contributions are licensed under this repository's [LICENSE](LICENSE),
FSL-1.1-ALv2.

The [exact-pair interop gate](docs/Reference/Installation.md#deterministic-source-consumer)
checks actual Host installation, authorization, sandbox enforcement, and process
ownership. CI requires it when plugin implementation or the interop contract
changes. Release dry runs and publication require it for the release commit.
