# Contributing

Bug reports, fixes and focused improvements are welcome.

## Development

Requirements:

- Go 1.26.12 or newer
- Node.js, npm and ShellCheck for `scripts/check.sh`

Use `go test ./...` while working. Before opening a pull request, run:

```bash
gofmt -w cmd test
scripts/check.sh
```

### Checks

`scripts/check.sh --full` is for dependency updates, changes to publishing or token handling, and releases. It additionally needs:

- `qemu-arm` and `qemu-aarch64` for the Raspberry Pi test runs
- ffmpeg, Python 3 and `livekit-server` in the version BotParty uses (or its path in `LIVEKIT_SERVER`)
- Linux with unprivileged user namespaces, because the stream test runs in its own network

Keep the Go build cache between runs. The script uses the release build flags for every step, so packages are compiled once per platform. `JOBS` limits the CPU use and defaults to half of the CPUs.

Keep pull requests small enough to review in one pass. Add tests for behavior changes and update the README when configuration or operator-facing behavior changes.

## Commits

Use short, direct commit messages. Explain the reason for a change in the pull request rather than repeating the diff.

By contributing, you agree that your contribution is licensed under the MIT License included in this repository.
