# Hermes Advanced Plugins

This is a collection of separately installed plugins. Start with the affected `advanced-*` directory and its manifest. [README.md](README.md) describes the suite. Advanced Drive and Advanced GitHub have their own repositories.

## Keep changes local

- Do not assume another plugin is installed. If a change crosses plugin boundaries, check the behavior with the peer absent and with it present.
- Keep plugin metadata, settings and tests with their plugin. Do not bump unrelated versions or patch Hermes core.
- `tools/catalog_entries.py` handles catalog entries. Preserve hand-written descriptions and check that permissions and file access still match the implementation.

## Verify the affected plugin

- Follow `.github/workflows/focused-tests.yml` for the checkout layout, test selection and working directory. Do not assume a single root pytest run exercises every plugin.
- For a changed Desktop module, use `node --check --input-type=module < path/to/module.js` with the actual file. Syntax checks do not verify Desktop interactions.
- Run `python3 -m unittest discover -s tools/tests` for catalog tooling. Check the affected plugin's matrix entry in `.github/workflows/catalog-validate.yml` as well.

Catalog bump prepares an upstream PR. Do not run it as a validation step or change a catalog pin as part of a routine fix.
