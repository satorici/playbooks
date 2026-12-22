# Odoo Apps on PGX

`odoo.yml` invokes the private PGX runner, which calls PySpector on Odoo Apps
19.0 or 20.0 modules. The runner and temporary ZIP preparation tools live
outside this playbook repository. The source ZIPs and catalog stay private.

For one module, stage its ZIP at
`~/pyspector-online-runs/odoo-marketplace-archives/<series>/<technical_name>.zip`:

```sh
PYSPECTOR_ODOO_ARCHIVE_DIR=$HOME/pyspector-online-runs/odoo-marketplace-archives \
  satori-v2 local satori://software/odoo.yml \
  -d APP_URL=https://apps.odoo.com/apps/modules/20.0/example_module --output
```

For a batch, set `PYSPECTOR_ODOO_APPS_FILE` to a ZIP-ready list of at most 100
Odoo Apps URLs, one per line, and set `PYSPECTOR_ODOO_ARCHIVE_DIR` to its
staged ZIP directory. Invoke the same playbook without `APP_URL`:

```sh
PYSPECTOR_ODOO_APPS_FILE=$HOME/pyspector-online-runs/odoo-marketplace-archives/ready-urls.txt \
PYSPECTOR_ODOO_ARCHIVE_DIR=$HOME/pyspector-online-runs/odoo-marketplace-archives \
  satori-v2 local satori://software/odoo.yml --output
```

The runner keeps a frozen PySpector build and source revision in private run
state. Satori issue sync remains opt-in with `PYSPECTOR_ODOO_SATORI_SYNC=1`
after the artifact issue path is validated live.
