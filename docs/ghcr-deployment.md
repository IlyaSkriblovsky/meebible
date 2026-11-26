# CI and deployment from GHCR

The `Backend` GitHub Actions workflow runs on pull requests, pushes to `master`,
and manual dispatches. It runs the locked Python 3.12.12 unit/API tests and the
external test tools' own checks, then builds a `linux/amd64` image and runs the
external **quick** HTTP suite against it with disposable SQLite data. Full-content,
proxy, and failure-injection checks remain separate (see [backend tests](backend-tests.md)).
Container reports and logs are uploaded even on failure.

After successful checks on `master`, CI publishes the exact tested image to
`ghcr.io/ilyaskriblovsky/meebible`, tagged `sha-<full-commit-sha>` and `master`.
PRs and manual runs on other branches do not publish. No production deployment
runs automatically. Actions are pinned to commit SHAs; dependencies use `uv.lock`.

Publishing uses the built-in `GITHUB_TOKEN` with `packages: write`; no separate
registry secret is needed. GitHub Actions must be enabled and repository or
organization policy must allow package writes. If an existing package is used,
grant this repository Actions access to it. See GitHub's
[publishing guide](https://docs.github.com/en/actions/tutorials/publish-packages/publish-docker-images).

## Prepare the server without a checkout

The server needs Docker Engine, Compose v2, the standalone
[`compose.production.yml`](../compose.production.yml), a private `.env.release`,
and the persistent user-data directory. The image includes code, Bible content,
templates, and static files. Keep the existing external reverse proxy.

After CI passes, download `compose.production.yml` from the same commit as the
image (replace `FULL_COMMIT_SHA`):

```sh
mkdir -p ~/meebible-deploy
cd ~/meebible-deploy
curl --fail --location --output compose.production.yml \
  https://raw.githubusercontent.com/IlyaSkriblovsky/meebible/FULL_COMMIT_SHA/compose.production.yml
```

Create `.env.release` with these values, using the **digest from the workflow
summary** to select the exact published image:

```dotenv
MEEBIBLE_IMAGE=ghcr.io/ilyaskriblovsky/meebible@sha256:REPLACE_WITH_PUBLISHED_DIGEST
MEEBIBLE_PORT=10001
MEEBIBLE_DATA_PATH=/absolute/path/to/existing/meebible/data
```

```sh
chmod 0600 .env.release
```

For the current production installation, use the existing data directory's
absolute path. Do not create an empty replacement or delete the old checkout
while it still contains that directory. Files and the directory must remain
writable by UID/GID 10001. For a genuinely new installation only, prepare an
empty directory with `sudo install -d -o 10001 -g 10001 -m 0700 /srv/meebible/data`.

GHCR packages are private by default. Either make this package public in GitHub
package settings for anonymous pulls, or log in on the server using a classic
PAT with `read:packages` (and access to this package):

```sh
docker login ghcr.io --username YOUR_GITHUB_USERNAME
```

Enter the token at the password prompt. See GitHub's
[Container registry authentication](https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry).

## First switch from the existing Compose project

1. Record the old image, Compose project name, port, data path, and proxy settings.
   Keep a consistent backup of both user databases using the
   [backup procedure](python-release.md#consistent-user-data-backup-and-transfer).
   The backup utility can be copied separately from `tools/release/user_data.py`;
   it needs Python 3.11+ but no repository checkout.
2. Validate and pull the candidate before stopping the old service:

   ```sh
   docker compose -p meebible-prod -f compose.production.yml --env-file .env.release config --quiet
   docker compose -p meebible-prod -f compose.production.yml --env-file .env.release pull
   ```

3. Stop the old backend using its original directory and Compose project name.
   Do not run the old and new backends against the same data directory together.
   Start the new service from the deployment directory:

   ```sh
   docker compose -p meebible-prod -f compose.production.yml --env-file .env.release up -d --no-build --pull never --wait
   curl --fail http://127.0.0.1:10001/meta
   docker compose -p meebible-prod -f compose.production.yml --env-file .env.release logs --tail 50 backend
   ```

   Use the configured port if different. The proxy continues to use that port.
   If startup fails, stop the new project before restarting the old project.

To remove the old checkout completely, move its data directory to a permanent
location while all writers are stopped, preserve ownership, and update
`MEEBIBLE_DATA_PATH` before recreating the container. Keep backups separately.

## Subsequent updates and rollback

Save the previous image digest and take a consistent database backup. Update
`MEEBIBLE_IMAGE` in `.env.release` to the new workflow summary's digest, download
the matching Compose file if it changed, and repeat `config`, `pull`, and `up`
above. Use the same project name each time. A SHA tag is convenient for locating
a build; a digest also protects against a tag being overwritten by a rerun.

To roll back application code, restore the previous digest (and its Compose
file if needed), pull it, and run `up` again. Keep the latest user data; do not
restore an older database just to roll back the image. See the
[recovery guide](python-release.md#updates-and-failed-releases) for failed releases.
