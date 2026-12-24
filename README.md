# Cloudflare Images Migrator

Move images referenced by a website to [Cloudflare Images](https://developers.cloudflare.com/images/) and update the references in place or in a separate copy. Preview a directory or ZIP offline, review the plan, then upload each distinct local image once.

A public migration changes just the URL. The rest of the document stays byte-for-byte intact.

```diff
-<img src="./photos/harbor.jpg" alt="Fishing boats at sunrise" loading="lazy">
+<img src="https://imagedelivery.net/<account-hash>/<image-id>/public" alt="Fishing boats at sunrise" loading="lazy">
```

**Private photos?** [Use signed delivery](https://github.com/mariolqn/Cloudflare-Images-Migrator#private-photos) to write stable application routes and generate short-lived links when a viewer opens the page.

## Quick start

Use Python 3.11 or later. If you are upgrading from 1.x, read the [migration notes](https://github.com/mariolqn/Cloudflare-Images-Migrator/blob/v2.0.0/CHANGELOG.md) before running existing scripts.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install "cloudflare-images-migrator==2.0.0"

cf-images-migrate ../site --verbose
```

You can also download the wheel from the [GitHub release](https://github.com/mariolqn/Cloudflare-Images-Migrator/releases/tag/v2.0.0) and install it with `python -m pip install ./cloudflare_images_migrator-2.0.0-py3-none-any.whl`.

On Windows, activate the environment with `.venv\Scripts\Activate.ps1`. Both `cloudflare-images-migrator` and `cf-images-migrate` run the same command.

**Preview is the default.** It resolves paths, validates local images and reports skips without credentials, network requests or persistent output. Add `--strict` to stop on reported skips.

For a public migration, set `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN` in your environment. Use an [API token](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/) scoped to the target account with **Images Write** permission. The CLI checks the account's [named variants](https://developers.cloudflare.com/images/optimization/hosted-images/create-variants/) before uploading.

```sh
# Keep the original project intact and inspect the result before deploying.
cf-images-migrate ../site --apply --output-dir ../site-migrated

# Alternatively, edit the original documents and keep a backup.
cf-images-migrate ../site --apply

# An archive always produces a separate directory, here ../site_migrated.
cf-images-migrate ../site.zip --apply
```

Cloudflare storage and delivery charges may apply. The migrator never deletes your original images or changes account settings.

## Private photos

Cloudflare distinguishes the **API token** used for uploads from the **Images signing key** used by your backend. Keep both in server-side secrets. Only the backend needs the signing key.

1. Check **every** variant in the account. An [always-public variant](https://developers.cloudflare.com/images/optimization/hosted-images/serve-private-images/) can expose a private image by ID. Private mode stops before upload if it finds one.
2. Choose an authenticated route in your application. The example below uses `/media`.
3. Save the manifest outside the website. Your application uses it to look up the unsigned delivery URL for an authorized viewer.

```sh
cf-images-migrate ../site --apply --private --private-prefix /media \
  --manifest ../photos.cf-images.json --output-dir ../private-site
```

The migrator requests `requireSignedURLs=true` with a Cloudflare-generated ID and verifies the returned visibility. It rewrites each reference to `/media/<image-id>/<variant>`. **You must implement this route.** A static hosting service alone cannot authorize viewers or refresh expired links.

For example, after loading the manifest on the server, call this helper from the route. Supply your application's access check as `can_view`.

```python
import os

from cloudflare_images_migrator import sign_url


def photo_redirect(manifest, viewer, image_id, variant, can_view):
    image = manifest["images"].get(image_id)
    if not manifest["private"] or not image or not can_view(viewer, image_id):
        raise PermissionError
    if image["url"].rsplit("/", 1)[-1] != variant:
        raise PermissionError
    return sign_url(image["url"], os.environ["CLOUDFLARE_IMAGES_SIGNING_KEY"], ttl=300)
```

Return the URL in a redirect with `Cache-Control: private, no-store`. Deny access on `PermissionError`. Anyone holding the signed URL can use it until expiry. Avoid logging it or signing user-supplied URLs. For a manual check, `cf-images-migrate --sign-url "$DELIVERY_URL" --ttl 60` prints a bearer link to your terminal.

To upload without editing any references, use `--private --manifest-only --manifest ../photos.cf-images.json --apply` with a source path.

> **Protect the originals too.** The source tree and output copies still contain the original files. Exclude them from public deployment. Private uploads leave any already-public copies, remote origins and existing Cloudflare URLs unchanged.

## Choose what to migrate

| Input | Recognized references |
| --- | --- |
| HTML, XHTML, XML | Image sources, `srcset`, video posters, SVG image links, inline styles and style blocks |
| CSS, Sass, SCSS, Less | Quoted and unquoted `url(...)` values |
| Markdown | Inline images, labeled image definitions and embedded HTML images |
| JavaScript, TypeScript, JSX, TSX, JSON, YAML | Static quoted image paths, including ordinary JSX image sources |

The scanner edits exact spans in UTF-8 files. It preserves line endings, repeated references and relative-path context. It uses lightweight syntax rules, so review the diff in projects with generated code, templates or bundler-specific imports. It does not execute JavaScript or resolve framework aliases.

```sh
# Resolve /photos/a.jpg against ../site/public/photos/a.jpg.
cf-images-migrate ../site --web-root public --file-types html,css,tsx --exclude-dirs fixtures

# Preview an external origin. Repeat --allow-host for each trusted host.
cf-images-migrate ../site --allow-host static.example.org --verbose

# From a checkout, load the example settings. CLI options take precedence.
cf-images-migrate ../site --config-file config.yaml.example
```

- **Local paths** resolve relative to the referring file. A leading slash starts at the project root or `--web-root`. Local cache-busting queries are dropped. Hidden directories, common build trees and symlinks are excluded. Escaping paths and linked image files are rejected.
- **Remote URLs** are disabled by default. With `--allow-host`, Cloudflare fetches the original URL directly. Only exact HTTPS hostnames without credentials, ports, queries or fragments are eligible. Remote bytes bypass local validation and metadata removal. Import only trusted public origins. Remote URLs are deduplicated within one run because their contents can change.
- **Local images** support JPEG, PNG, WebP and GIF. The default preserves original bytes when possible. Detected EXIF, XMP, comments and similar metadata trigger re-encoding for static JPEG, PNG and WebP. Orientation is applied before stripping metadata. GIFs and animations with detected metadata are rejected. Review sensitive material separately, including filenames, visible content and color profiles.
- **Optional processing** includes `--allow-svg` for a restricted subset of static local artwork and `--optimization-level balanced` for smaller uploads. JPEG and WebP re-encoding can be lossy. The tool never flattens animations or overwrites the local image.
- **Limits** are 10 MB per image, 1 MB per SVG, 12,000 pixels per dimension, 40 MP per frame, 100 MP total and 1,000 frames. Text files are limited to 8 MB. ZIPs must use stored or deflated entries with at most 20,000 members and 512 MB compressed and expanded. See [Cloudflare's limits](https://developers.cloudflare.com/images/get-started/limits/).

Run `cf-images-migrate --help` for the complete option list or start with [config.yaml.example](https://github.com/mariolqn/Cloudflare-Images-Migrator/blob/v2.0.0/config.yaml.example). Configuration files cannot enable uploads or contain credentials.

## Performance and recovery

The CLI groups local images by the SHA-256 digest of the upload bytes. It uses one HTTP connection pool, four workers and a shared budget of three requests per second after an initial burst. Tune `--workers` and `--rate` separately. Other applications may share your [Cloudflare API quota](https://developers.cloudflare.com/fundamentals/api/reference/limits/).

The SQLite cache lives in `$XDG_CACHE_HOME/cloudflare-images-migrator/v2.sqlite3` or under `~/.cache`. Entries are scoped by account and visibility. Each hit is checked against Cloudflare for the requested variant and access setting. A missing image is re-uploaded. No full account listing is needed.

| Goal | Option |
| --- | --- |
| Inspect cache counts without uploading | `cf-images-migrate --show-stats` |
| Choose a cache or keep state in memory | `--cache PATH` or `--no-cache` |
| Collect image IDs, source aliases and unsigned URLs | `--manifest PATH` |
| Export IDs, unsigned URLs, visibility and reference counts | `--export-csv PATH` |
| Adjust retry count and network timeout | `--retries 3 --timeout 30` |

Use new paths outside the project for reports and output directories. Treat manifests as private. They contain project-relative paths. Remote sources are represented by URL digests.

If an upload fails, the CLI exits before editing documents. Successful uploads can remain in Cloudflare. Re-run with the same cache to reuse confirmed local uploads. Check the dashboard after an ambiguous POST failure, since the CLI avoids automatically replaying an upload that may have succeeded.

In-place runs save changed documents in a sibling `.cf-images-backup-*` directory, stage replacements, check for concurrent edits and replace each file atomically. A write failure triggers rollback. Restore a completed migration by copying the backup tree over the project. `--no-backup` discards recovery copies after success. Keep the project idle while migrating and use version control for crash recovery.

## Upgrading from 1.x

- Add `--apply` to automation that should write changes. Move tokens out of command lines, YAML and automatically loaded `.env` files.
- Start with the new configuration example. The old security tiers, compliance reports and unscoped tracking database are retired. A first run can upload images previously tracked by 1.x.
- Check the selected variant and explicitly allow any remote origins. The account hash comes from Cloudflare's returned delivery URL.

## Development

```sh
git clone https://github.com/mariolqn/Cloudflare-Images-Migrator.git
cd Cloudflare-Images-Migrator
python -m pip install -e '.[dev]'
ruff check .
ruff format --check .
python -m unittest discover -v
python -m build
```

The tests use temporary projects and an in-memory HTTP transport. They require no account or network access.

[MIT license](https://github.com/mariolqn/Cloudflare-Images-Migrator/blob/main/LICENSE) · Independent project by Mario Lemos Quirino Neto
