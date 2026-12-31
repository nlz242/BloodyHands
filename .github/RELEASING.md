# Publishing a release of BloodyHands

Releases are on [GitHub](https://github.com/nlz242/BloodyHands/releases). Publish one only when the owner asked for it.

**The name** says which FreeHand version the release matches. `v.0.2.2.plus` is FreeHand v0.2.2 plus some later commits.
The notes give the exact FreeHand commit, which is the `commit` in [`blood/ported.toml`](../blood/ported.toml).

> [!CAUTION]
> **Do not push a release tag, and do not create the release from your own computer.** FreeHand's `release.yml` starts
> on every pushed tag that begins with `v`: it checks that the tag matches the version and then publishes to PyPI. A
> release made inside GitHub Actions with the workflow's own token starts no other workflow, so ours are made that way.

## Steps

1. **Make the release commit.** On a new branch from `blood`, set `RELEASE` in `blood/app/state.blood` to the name. The
   About page and the diagnostics show it. Commit and push. This commit is never merged: on `blood`, `RELEASE` stays
   empty, so that later builds do not pass for the release.
2. **Build and test it.** Run `gh workflow run bloodyhands.yml --ref BRANCH` and note the id of the run. If a test
   fails, find out why. Re-run the failed jobs only for a failure that has nothing to do with the code.
3. **Publish those builds.** In a second commit on the same branch, add `.github/release/notes.md` and the workflow
   below as `.github/workflows/publish-once.yml`, with the values at its top filled in. Push it once the run of step 2
   has passed. It refuses to publish if that run failed or tested another commit.
4. **Check the release:** three files, a tag on the release commit, notes that name the right FreeHand commit, and a
   download that matches `SHA256SUMS`.
5. **Clean up.** Delete the branch, so that the one-off workflow is gone. The tag keeps the release commit.

Keep the names of the downloads. The README links to the latest release and names `bloodyhands-windows-x86_64.zip`.

Replacing a release under the same name breaks the checksums of whoever has it, so prefer a new name. If the owner asks
for a replacement, add `gh release delete "$TAG" --yes --cleanup-tag` and `sleep 5` just before `gh release create`.

## The notes

Follow [the notes of v.0.2.2.plus](https://github.com/nlz242/BloodyHands/releases/tag/v.0.2.2.plus): the FreeHand commit
it matches, with a link; what is left out; the warnings (no sandbox, Blood is pre-alpha, its encryption is unaudited);
what each download needs; and the run that tested the builds.

## The one-off workflow

This is the workflow that published v.0.2.2.plus, without the lines that replaced an earlier build and waited for the
tests.

```yaml
name: Publish a release
on:
  push:
    branches: [BRANCH]
permissions:
  contents: write
  actions: read
jobs:
  publish:
    runs-on: ubuntu-24.04
    env:
      GH_TOKEN: ${{ github.token }}
      GH_REPO: ${{ github.repository }}
      TAG: NAME
      COMMIT: FULL_SHA_OF_THE_RELEASE_COMMIT
      RUN: "ID_OF_THE_RUN_THAT_TESTED_IT"
    steps:
      - uses: actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09 # v5
      - name: Package and publish
        run: |
          set -euo pipefail
          test "$(gh api "repos/$GH_REPO/actions/runs/$RUN" --jq '.head_sha + " " + .conclusion')" = "$COMMIT success"
          mkdir win linux dist
          gh run download "$RUN" -n bloodyhands-windows -D win
          gh run download "$RUN" -n bloodyhands-linux -D linux
          file win/bloodyhands.exe | grep 'PE32+ executable (GUI)'
          file linux/bloodyhands | grep 'ELF 64-bit'
          chmod +x linux/bloodyhands
          cp LICENSE THIRD_PARTY_NOTICES.md win/
          cp LICENSE THIRD_PARTY_NOTICES.md linux/
          (cd win && zip -q ../dist/bloodyhands-windows-x86_64.zip bloodyhands.exe LICENSE THIRD_PARTY_NOTICES.md)
          tar -C linux -czf dist/bloodyhands-linux-x86_64.tar.gz bloodyhands LICENSE THIRD_PARTY_NOTICES.md
          (cd dist && sha256sum bloodyhands-* > SHA256SUMS && cat SHA256SUMS)
          gh release create "$TAG" --target "$COMMIT" --title "BloodyHands $TAG" \
            --notes-file .github/release/notes.md dist/*
```
