---
title: "The qBittorrent versions qbit-ops is tested on"
description: "The exact qBittorrent and Web API versions qbit-ops is tested against in containers, and what its doctor command says about yours."
---

# qBittorrent compatibility

qbit-ops is container-integration tested against these exact versions:

| qBittorrent | Web API | Architecture |
|---|---:|---|
| 4.6.7 | 2.9.3 | amd64 |
| 5.0.0 | 2.11.2 | amd64 |
| 5.1.4 | 2.11.4 | amd64 |
| 5.2.3 | 2.15.1 | amd64 |
| 5.2.4 | 2.15.1 | amd64 |
| 5.3.0 | 2.16.2 | amd64 |
| 5.3.1 | 2.16.2 | amd64 |
| 5.3.2 | 2.16.2 | amd64 |

This does **not** mean that every version in between is supported. Compatibility claims must always cite exact tested versions -- never a version range.

## 🩺 What `doctor` reports

```bash
qbit-ops doctor
```

`doctor` compares the observed application and Web API versions with the packaged evidence:

- ✅ exact application + Web API match: exact version tested;
- ⚠️ exact application with a different Web API: warning;
- ❔ untested version between known entries: no incompatibility inferred;
- ⚠️ newer or older than the tested evidence: warning;
- 🚫 missing required Web API capability: reported separately.

An untested version is not automatically incompatible.

## 🗑️ Wasted data

The per-torrent figure (`total_wasted` in the torrent list) is listed on
5.2.3, 5.2.4, 5.3.0, 5.3.1 and 5.3.2, and absent from 4.6.7, 5.0.0 and 5.1.4.
Where it is absent, qbit-ops shows it as unavailable, never `0`, and no
`--wasted-min` bound matches. The session total
(`total_wasted_session`) is served by all eight.

## 🐢 Speed limits

`qbit_core.features.transfer` reads and writes the global and alternative
speed limits and the alternative mode. On all seven versions above, the
`dl_limit`, `up_limit`, `alt_dl_limit` and `alt_up_limit` preferences
are exchanged in bytes/s, not KiB/s as the Web API reference states, and
values are stored in whole KiB. Checked by
`tests/integration/test_matrix_transfer.py`.

From Web API 2.16.0 (qBittorrent 5.3.x), `transfer/getSpeedLimits` and
`transfer/setSpeedLimits` read and write the same four values. Observed
on 5.3.1: they use the same unit (bytes/s) and the same whole-KiB
rounding as the preferences (`5000` is stored as `4096`), so they do not
avoid the unit difference with the Web API reference; they only change
all four limits in one call. qbit-ops still uses the preferences.

## 🔁 Re-run the matrix

```bash
make test-docker QBIT_MATRIX_ID=qbit-5.2.3
make test-docker
```

The tests use disposable Docker containers and isolated configuration. The Docker network is dedicated, but public egress is not technically blocked.

The executable source of truth is:

```text
src/qbit_core/data/qbittorrent-matrix.toml
```
