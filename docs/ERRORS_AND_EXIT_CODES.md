# 🚨 Errors and exit codes

Fatal command errors are written to **stderr**. Successful or operational reports are written to **stdout**, including JSON/JSONL/CSV output.

| Code | Meaning |
|---:|---|
| 0 | ✅ success or intentional cancellation |
| 1 | ⚠️ warning or handled command failure |
| 2 | ⛔ critical/no-match result, depending on the command |
| 3 | 📡 remote data unavailable for health-style commands |
| 4 | 🚫 invalid qbit-ops usage or configuration |
| 70 | 💥 unexpected internal qbit-ops error |

Exact meanings vary for health-style commands such as `status`, `doctor`, `trackers status`, and `explain`. Use the command's `--help` and structured output when scripting.

## 📤 Structured output

On a successful machine-readable invocation:

- ✅ stdout contains only valid serialized output;
- ✅ stderr stays empty;
- ✅ no Rich or ANSI decoration is emitted.

On a fatal error:

- ⛔ stdout stays empty;
- ⛔ stderr contains a concise, redacted message;
- ⛔ the process exits non-zero.

`doctor` is intentionally different: configuration and connection failures are part of its diagnostic report, so they are returned as structured checks on stdout.

`version` follows the same derogation: an unreachable instance is expected there, so the remote versions are reported as `unavailable`/`null` on stdout, stderr stays empty, and the command still exits `0`.

Tracker credentials and announce URLs are redacted from ordinary errors and reports.

## 🔐 A refused login

Three failures stay distinct. A one-shot command sends one login.

- **Wrong credentials** (qBittorrent answers `Fails.` or `401`): authentication error; correct `QBIT_USER` and `QBIT_PASSWORD`.
- **Banned address** (qBittorrent answers `403` to the login): also an authentication error, with the same exit code, and `doctor` fails its authentication check with the same cause. qBittorrent bans an IP address after repeated refused logins and lifts the ban after the duration set in its Web UI options (one hour by default) or when it restarts. Correct the credentials first, then wait or restart; another attempt does not end the ban. A `403` from a reverse proxy in front of qBittorrent reads the same.
- **Unreachable host** (nothing answers): connection error; check `QBIT_HOST`.
