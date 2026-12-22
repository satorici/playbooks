# Odoo Apps on PGX

`odoo.yml` runs PySpector locally on PGX against an Odoo Apps 19.0 or 20.0
module. The source is pinned by ZIP SHA-256 in the private run state. Runtime
proofs use the official Odoo image for the module's series. The PGX host needs
`~/pyspector-online` and its `.venv`, Docker, and `satori-v2`.

## One module

Put an authorized store ZIP at
`~/pyspector-online-runs/odoo-marketplace-archives/<series>/<technical_name>.zip`.
Then run on PGX:

```sh
PYSPECTOR_ODOO_ARCHIVE_DIR=$HOME/pyspector-online-runs/odoo-marketplace-archives \
  satori-v2 local satori://software/odoo.yml \
  -d APP_URL=https://apps.odoo.com/apps/modules/20.0/example_module --output
```

The single-module mode starts a fresh pass after a completed one and resumes
an interrupted pass. It records the PySpector build and source ZIP digest in
private run state. Keep the ZIP to rerun the same source.

## Batches

Keep the catalog URL list outside Git. `odoo_catalog.py` checks each staged
ZIP and writes a stable `ready-urls.txt` with at most 100 URLs. It attempts
only direct download links that the store exposes. Browser-gated downloads
remain in `pending.jsonl` until their authorized ZIPs are staged.

After downloading a free module in a browser, `odoo_package.py` stages either
the original ZIP or the addon folder expanded by Safari. It validates the
archive with PySpector before placing it under `<archive-dir>/<series>/`. Use
`--url URL --source PATH` for a ZIP at a different path. An expanded folder
must retain the module's technical name.

```sh
python3 software/odoo_package.py \
  --catalog /private/catalog/free-19-20.txt \
  --download-dir "$HOME/Downloads" \
  --archive-dir "$HOME/pyspector-online-runs/odoo-marketplace-archives" \
  --pyspector-src /path/to/PySpector/src
```

```sh
python3 software/odoo_catalog.py \
  --catalog /private/catalog/free-19-20.txt \
  --archive-dir "$HOME/pyspector-online-runs/odoo-marketplace-archives" \
  --pyspector-src "$HOME/pyspector-online-runs/snap-<build>/src" --no-download

PYSPECTOR_ODOO_APPS_FILE=$HOME/pyspector-online-runs/odoo-marketplace-archives/ready-urls.txt \
PYSPECTOR_ODOO_ARCHIVE_DIR=$HOME/pyspector-online-runs/odoo-marketplace-archives \
  satori-v2 local satori://software/odoo.yml --output
```

When preparing ZIPs on a Mac, copy the ZIPs and catalog to PGX, then run the
script again with `--no-download` on PGX. The ready manifest contains absolute
paths for the host running the playbook. After a batch finishes, run the script
with `--ack-ready --state-dir <printed PYSPECTOR_STATE_DIR>` to advance past
completed source revisions. Failed or interrupted targets stay eligible.

The playbook uses one PySpector process and one persistent corpus at a time.
Its state is resumable, and private benchmark cases are imported after a
finished pass. Satori finding sync is opt-in with
`PYSPECTOR_ODOO_SATORI_SYNC=1` until a verified artifact issue has been tested
end to end.
