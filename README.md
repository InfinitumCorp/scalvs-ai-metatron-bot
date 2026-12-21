# Scalvs.ai Metatron Bot

Motion bot for Scalvs.ai featuring a clean 3D Metatron’s Cube icon.

## Icon Concept

- Minimal white-on-black sacred geometry
- Outer cube frame with corner spheres
- Central star tetrahedron (Merkaba)
- Uncluttered, modern bot avatar style (inspired by Grok bots)
- Pure monochrome for maximum clarity at small sizes

## Iterations

1. Full detailed 3D lattice with cyan glow
2. Simplified structure with reduced internal lines
3. Pure black & white version (final clean icon direction)

## Bot

Grok Bot: **Scalvs.ai Metatron Bot**
- Handles icon generation, refinements, motion concepts, and related design tasks
- Precise, uncluttered style matching modern bot avatars

Repo initialized for asset and concept tracking.

## Product tools

The bot tools are a Python package, `scalvs_metatron`. Geo routing is an
opt-in cyber policy annotation. It is off by default, and while it is off the
policy, annotation, and log output stay on the default path.

Persist the toggle:

```bash
python -m scalvs_metatron settings --geo-routing off
python -m scalvs_metatron settings --geo-routing on
python -m scalvs_metatron settings
```

`INFINITUM_GEO_ENABLED=on` or `off` overrides the saved toggle for one process.
`--geo-routing` and `--no-geo-routing` on `annotate` and `policy` do the same
without writing the settings file. A process flag wins over the environment.
Any other non-empty value is an error, and `settings --geo-routing` then saves
nothing.
A settings file over 1 MiB is refused unread, and a save that would grow the
file past that limit is an error that leaves it unchanged.
Saving the toggle only replaces a regular file: a settings path that is a
directory, FIFO or device such as `/dev/null` is an error and is left alone.
On a filesystem that cannot lock files (NFS without a lock daemon, some FUSE
mounts) the toggle is still read, but saving it is an error that names the
locking failure.

Environment variables (an empty value counts as unset):

| Variable | Effect | Default |
| --- | --- | --- |
| `INFINITUM_GEO_ENABLED` | `on` or `off` overrides the saved toggle (`1`/`0`, `true`/`false` and `yes`/`no` also work) | saved toggle |
| `SCALVS_METATRON_CONFIG` | Settings file; `--config` wins | `$XDG_CONFIG_HOME/scalvs-metatron/settings.json`, else `~/.config/scalvs-metatron/settings.json` |
| `SCALVS_METATRON_ROOT` | Source root that holds `data/geo.lock.json` and `data/geo/` | the checkout the package runs from |
| `SCALVS_GEO_DATA_DIR` | Dataset directory; `--dest` on `fetch`, `status`, `annotate` and `policy` wins | see below |
| `SCALVS_GEO_LOCKFILE` | Lockfile with the trusted hashes; `--lock` on `fetch`, `status`, `annotate` and `policy` wins | see below |

A container user with no passwd entry and no `HOME` has no home directory.
The `XDG_*` variables, the `SCALVS_*` variables and the path options still work
there; a command that needs a default under the home directory exits 1 and says
which of them to set.

An empty path argument (`--config ""`, `--lock ""`, `--dest ""`) is a usage
error with exit 2. It never falls back to the default.
A blank `--ip` or `--domain` (for example from an unset shell variable) is also
a usage error with exit 2, even while geo routing is off, so it never reads as
a lookup that matched nothing. Blank `ip` or `domain` fields inside `--input`
records are unchanged.

`settings --json` (alone or with `--geo-routing on|off`) prints the toggle as
one JSON object on one line: `saved`, `effective`, `source` and `config`, the
same keys as `geo_routing` in `status --json`. If the settings file cannot be
used, stdout stays empty and the error goes to stderr with exit 1.

Datasets are pinned in `data/geo.lock.json` and are not committed. Fetch them
after you turn geo routing on, then check them:

```bash
python -m scalvs_metatron fetch
python -m scalvs_metatron status
```

`python scripts/fetch_geo_data.py` does the same as `fetch`. `status` exits 1
until both datasets are present and match the lockfile. Each dataset is
reported as `ok`, `missing`, `checksum mismatch`, `unreadable`, `too large`
(over the 64 MiB load limit, not hashed) or `not a regular file`.
A settings file, lockfile or dataset in a directory you may not search is
reported as unreadable, never treated as absent.

`--lock FILE` and `--dest DIR` on `status`, `annotate` and `policy` use the
files that `fetch` wrote with the same options:

```bash
python -m scalvs_metatron fetch --dest /srv/geo
python -m scalvs_metatron status --dest /srv/geo
python -m scalvs_metatron policy --geo-routing --dest /srv/geo --ip 192.0.2.1
```

While geo routing is off, `annotate` and `policy` read neither path.

`status --json` prints the same report as one JSON object on one line, with
`geo_routing` (`saved`, `effective`, `source`, `config`), `lockfile`,
`data_dir`, `datasets` (each with `name`, `tag` and `state`) and `ready`. The
exit code is the same as the text form. If the settings file or lockfile
cannot be used, stdout stays empty and the error goes to stderr with exit 1.

A checkout stores datasets in `data/geo/`. An installed package uses the pins
bundled with it and stores datasets in `$XDG_DATA_HOME/scalvs-metatron/geo`
(default `~/.local/share/scalvs-metatron/geo`). `SCALVS_GEO_DATA_DIR` and
`SCALVS_GEO_LOCKFILE` override both. When you change the pins, update
`data/geo.lock.json` and `scalvs_metatron/geo.lock.json` together. A
lockfile over 1 MiB is refused unread, and a dataset file over 64 MiB (the same
cap `fetch` applies to downloads) is refused before it is read into memory.

The script checks the official `.sha256sum` assets, then the downloaded bytes,
and stops without keeping a bad file if either hash differs. A verified download
is flushed to disk before it takes the dataset's name. A closed output
pipe (`fetch | head -1`) only drops the progress lines; both datasets are still
fetched. A server that only trickles data is given up on: each download attempt
may take at most 30 minutes (2 minutes for a `.sha256sum`), counting
redirects and response headers. A rate
limit or server error is retried twice; a `Retry-After` of up to 2 minutes is
waited out, and a longer one stops `fetch` at once. If a dataset path in the destination is a FIFO
or device (or a link to one), `fetch` stops with an error and leaves it alone. A fetch that is killed outright can leave a hidden `.partial` staging
file; a later fetch into the same directory removes it once it is a day old.
See `THIRD_PARTY_NOTICES` for attribution.

If a result cannot be written (for example, to a file on a full disk), the
command stops with an error and exit 1; a batch stops at that record. A
`settings --geo-routing` change is saved before its report is written, so it
stays saved. `fetch` instead warns, drops the remaining progress lines and
still fetches both datasets.

Errors and warnings only ever go to stderr. If it is closed (`2>&-`) they are
dropped, never mixed into the results on stdout; the exit code is unchanged.

Annotate or evaluate many records at once with JSON Lines, one object per line
with optional `ip` and `domain` keys. The datasets load once. A bad line is
reported on stderr with its line number, the other lines still run, and the
exit code is 1. `ip` and `domain` must be strings, and `domain` must be a bare
hostname: a URL, `host:port`, or a name with stray punctuation (quotes,
brackets, a trailing comma, `*.`, a NUL byte, typographic quotes or dashes, an
invisible text-direction mark), an empty label (`a..com`, `.`), or a name with no
IDNA form is an error, not an empty match. Internationalized
names are accepted. A line longer
than 1 MiB is a bad line too, and is never held in memory whole. Each result is
written as soon as its line is read, so another process can keep the pipe open
and send records one at a time.

```bash
python -m scalvs_metatron annotate --input records.jsonl
cat records.jsonl | python -m scalvs_metatron policy --input -
```

Run the tests:

```bash
python -m unittest discover -s tests -v
```

The same command works in an unpacked source distribution. It carries the
tests, fixtures, scripts and pins, never the downloaded datasets.

## Ontology

A Databricks Unity-style ontology layer (object/link/metric registry, lineage,
governed actions with audit log, query engine, REST/MCP-style agent surface and
`ontology` CLI) lives in `scalvs_metatron/ontology*.py`. See
[docs/ONTOLOGY.md](docs/ONTOLOGY.md).

Run the tests with `python -m unittest discover -s tests`. Install
`pip install -e .[test]` to also run the pytest-based persistence tests.
