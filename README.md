# Homelab Release Check (v0.1.0)

A small, offline release-evidence verifier for custom applications in homelabs.
It checks a staged upgrade against a pinned release plan, a verified backup
copy and an independently recovered rehearsal tree. It does **not** operate
Proxmox, apply upgrades, create snapshots, or claim to replace restore tests.

The motivation is a real single-host workflow: review a specific application
change, preserve its prior files and consistent SQLite backups, rehearse
recovery separately, confirm the tested candidate is still the exact candidate
to be installed. The first release is intentionally narrow and hypervisor-agnostic.

## What it checks

- Exact SHA-256 file inventories of baseline, candidate, backup and rehearsal.
- Exact approved list of modified, added or removed source paths.
- Old source files included at `backup/source/`.
- Byte-identical recovery rehearsal including additional backup data.
- Read-only SQLite `quick_check` for explicitly declared consolidated DBs;
  unexpected WAL/SHM/journal sidecars fail the gate.
- Freshness, trusted plan hash and independent non-nested roots.
- Extra, missing, changed, symlink, hard-linked or special files block the check.

No packages, API keys, root privileges or network needed; Python 3.10+.
The hash and timestamps are evidence, not cryptographic authorship or a trusted
timestamp. Keep the plan hash in a separately trusted review record.

## Run a demonstration

```sh
python3 demo.py
python3 -m unittest discover -s tests -v
```

The demo uses temporary synthetic data, shows a passing check and intentionally
corrupts its own rehearsal so a second check blocks. It does not touch any host.

## Use on an offline staging machine

Prepare static, separate directories: `live-source/` (copy of installed
sources), `candidate/` (reviewed replacement tree), `backup/` (consistent
backup, including exact old files under `source/`), and `rehearsal/`
(independently restored contents of backup). This tool does not copy an
active database; use SQLite's backup API or a quiesced backup, then verify it
before staging.

Freeze all input trees during the check. Limit them to precisely the files
you intend to preserve; do not point at untrusted, shared, or actively written
trees. The tool opens files read-only, writes only the requested new plan
during sealing, and never starts/stops services.

```sh
python3 release_check.py seal \
  --baseline live-source --candidate candidate --backup backup \
  --allow-change app.py --sqlite data.sqlite --output plan.json
# Review the plan and store the emitted plan_sha256 independently.
python3 release_check.py check \
  --baseline live-source --candidate candidate --backup backup \
  --rehearsal rehearsal --plan plan.json --plan-sha256 YOUR_TRUSTED_SHA256
```

Repeat `--allow-change` and `--sqlite` for each path. Use `--no-sqlite` only
when there are no relevant SQLite databases. Exit code 0 = sealed or evidence
passed; 2 = blocked. A check rejects a plan more than 24 hours old by default.
Run it again immediately before an actual maintenance action.

## Important boundaries

A PASS does not prove that the application boots, database schema is correct,
all persistent data or configuration was included, a real VM was restored,
the underlying storage is healthy, or that a deployment is safe. It verifies
only the declared static content and basic SQLite integrity. A copied backup
can satisfy byte-level checks; it's the operator's responsibility to actually
perform the independent recovery rehearsal. File permissions, ownership, empty
directories, ACLs, extended attributes and application behavior are not checked.
SQLite quick_check does not prove completeness or most application invariants.
The tool is not a security sandbox for hostile trees and is not meant to check
live filesystem trees running other jobs. Keep real evidence manifests private
because file paths and digests can be sensitive.

## Existing tools and scope

- [Proxmox VE vzdump](https://github.com/proxmox/pve-docs/blob/master/vzdump.adoc):
  VM/container backup and restore, rather than a staged application release contract.
- [Proxmox Backup Server verification](https://pbs.proxmox.com/docs/maintenance.html):
  datastore integrity and regular backups.
- [PVE-Backup-Proofing](https://github.com/Breadth-Security/PVE-Backup-Proofing):
  automated guest restore, boot and checks.
- [pve-updater](https://github.com/H0tChicken/pve-updater):
  checks/applies host and guest updates, includes rollback in some flows.

Homelab Release Check is a complementary offline evidence check for custom application
deployments. Existing tools may have overlapping features; no uniqueness claim.
For an actual Proxmox rollout still use verified native backups, a documented
restore test, independent disk/load checks and application smoke tests.

## Project status

Initial standalone prototype, validated on synthetic local fixtures and on a real Proxmox Linux host using a separate test directory and a real compressed archive. No guest or production application was changed.
No production deployment, external adopter or endorsement is claimed. The release includes the original standalone implementation and
synthetic tests, not private deployment scripts or credentials.

## License

MIT. See [LICENSE](LICENSE).
