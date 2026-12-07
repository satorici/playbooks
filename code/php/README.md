# PHP

Security analysis playbooks for PHP projects.

## Playbooks

| Playbook | Tool | Description |
|----------|------|-------------|
| [psalm.yml](psalm.yml) | Psalm | Taint-focused PHP security analysis in static-only mode with a validated `psalm-online/v1` report |

## Usage

```bash
satori run ./ --playbook satori://code/php/psalm.yml --report --output
```
