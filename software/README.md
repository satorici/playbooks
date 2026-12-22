# Odoo Apps on PGX

`odoo.yml` handles one Odoo Apps 19.0 or 20.0 module per local Satori
execution. It downloads the named ZIP to a temporary file, then gives that
file and its URL to PySpector. PySpector scans the target addon, installs it
on the official Odoo runtime to prove exploits and fixes, and keeps its source
digest and build in private run state.

```sh
satori local satori://software/odoo.yml \
  -d APP_URL=https://apps.odoo.com/loempia/download/example_module/20.0/example_module.zip \
  --output
```

A private URL list can drive repeated invocations of this command, one app
per execution. No ZIPs or catalog files belong in this repository. Issue
synchronization remains disabled until the verified report path for this
playbook is tested end to end.

The existing PySpector `online --repos repos.txt` entry still accepts addon
repositories.
