# Selkies Coder module (vendored)

A copy of the Selkies project's Coder module, used by `../../main.tf` (`module "selkies"`).

- **Upstream:** <https://github.com/selkies-project/selkies/tree/main/addons/coder>
- **Copied from commit:** `82b8669c2eda020b2bf0e52e6a7dea2ba49c5784` (2026-12-06; last change to
  `addons/coder` was `0160450`, 2026-12-04)
- **License:** MPL-2.0 (file-level copyleft: our modified files stay under MPL-2.0; see upstream `LICENSE`)

## Why it's copied

Upstream's `coder_app` has no `open_in` setting, so the Selkies app always opened in a popup window.
Copying it lets us open it in a browser tab, and also pins the module (the template used to track upstream
`main`, so every template push could pick up unreviewed changes).

## Local changes

All marked `OFO change` in `main.tf`:

1. New `open_in` variable (default `slim-window`, upstream's behavior), passed to `coder_app.selkies`.
   The template sets `open_in = "tab"`.

`run.sh.tftpl` and `README.md` are unchanged.

## Updating from upstream

```bash
cd ~/repos/ofo-argo/nrp-admin/coder/templates/focal/modules/selkies

# 1. See what changed upstream since our copy (OLD = commit above).
OLD=82b8669c2eda020b2bf0e52e6a7dea2ba49c5784
NEW=$(gh api repos/selkies-project/selkies/commits/main --jq .sha)
gh api "repos/selkies-project/selkies/compare/$OLD...$NEW" \
  --jq '.files[] | select(.filename | startswith("addons/coder/")) | .filename + "\n" + (.patch // "")'

# 2. Fetch the new upstream files.
for f in main.tf run.sh.tftpl README.md; do
  curl -fsSL "https://raw.githubusercontent.com/selkies-project/selkies/$NEW/addons/coder/$f" -o "$f"
done

# 3. Re-apply the "Local changes" above to main.tf (git diff shows what was lost), then
#    update the commit in this file.
git diff main.tf
```

Then push the template and test a Selkies workspace. If upstream adds its own `open_in` (or similar)
setting, drop our change and use theirs; if this copy then matches upstream exactly, consider switching
`../../main.tf` back to `source = "git::https://github.com/selkies-project/selkies.git//addons/coder?ref=<commit>"`
and deleting this folder.
